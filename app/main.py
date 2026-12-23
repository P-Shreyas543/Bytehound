"""Entry point for the Serial-Monitor desktop app.

Run either way:
    python -m app.main          # from the project root (preferred)
    python app/main.py          # direct file run (e.g. VS Code "Code Runner")

The sys.path bootstrap at the top makes the direct-file form work too,
so editor "run file" buttons don't break.
"""

from __future__ import annotations
import argparse
import cProfile
import logging
import multiprocessing
import os
import pstats
import signal
import sys
import threading
from datetime import datetime
from pathlib import Path
from logging.handlers import RotatingFileHandler

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# GUI modules are imported inside _run_app(), not here. Capture processes are
# started with multiprocessing "spawn", which re-imports this script in every
# child (and a frozen build runs it before freeze_support()); module-level GUI
# imports would load all of Qt Widgets, pyqtgraph and the main window into
# each capture process for nothing.

_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_BACKUP_COUNT = 3
_LOGGING_CONFIGURED = False
_CRASH_DIALOG_OPEN = False


def _user_log_dir() -> Path:
    from app.ui.main_window import APP_NAME
    if sys.platform == "win32":
        base = Path(os.getenv("APPDATA") or Path.home())
        return base / APP_NAME / "logs"
    return Path.home() / f".{APP_NAME.lower()}" / "logs"


def _log_dirs() -> list[Path]:
    """Folders for bytehound.log, best first.

    An installed build never logs into its program folder: updates and the
    uninstaller delete it, and with it the evidence of what went wrong.
    """
    if getattr(sys, "frozen", False):
        return [_user_log_dir()]
    return [_PROJECT_ROOT / "logs", _user_log_dir()]


def _create_file_handler(log_path: Path) -> RotatingFileHandler | None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        return RotatingFileHandler(
            log_path,
            maxBytes=_LOG_MAX_BYTES,
            backupCount=_LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
    except OSError:
        return None


def configure_logging(level: int = logging.INFO, console: bool = False) -> None:
    global _LOGGING_CONFIGURED
    root = logging.getLogger()
    if _LOGGING_CONFIGURED:
        return

    root.setLevel(level)
    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)

    file_handler = None
    for folder in _log_dirs():
        file_handler = _create_file_handler(folder / "bytehound.log")
        if file_handler is not None:
            break
    if file_handler is not None:
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    else:
        if not console:
            fallback = logging.StreamHandler()
            fallback.setLevel(logging.WARNING)
            fallback.setFormatter(formatter)
            root.addHandler(fallback)

    def _handle_uncaught(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return

        # Always log first — the dialog is best-effort, the log file is
        # the durable record. Re-raising in either step would lose info.
        logging.getLogger("bytehound").error(
            "Uncaught exception",
            exc_info=(exc_type, exc, tb),
        )
        # Show a modal crash dialog if a Qt app is running so the user
        # sees what happened and can copy the traceback. Wrapped in a
        # broad try because an excepthook that raises is worse than one
        # that's silent.
        try:
            _show_crash_dialog(exc_type, exc, tb)
        except Exception:
            logging.getLogger("bytehound").exception(
                "Crash dialog itself failed; original exception still logged above."
            )
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _handle_uncaught
    # threading.Thread does not use sys.excepthook: without this, a crash in
    # a background thread never reached the log of a windowed build.
    threading.excepthook = lambda a: _handle_uncaught(a.exc_type, a.exc_value, a.exc_traceback)
    _LOGGING_CONFIGURED = True


def _show_crash_dialog(exc_type, exc, tb) -> None:
    """Report a crash in a modal dialog. No-op if no QApplication.

    Called from sys.excepthook, in whichever thread crashed. Widgets may only
    be used from the GUI thread, so a crash elsewhere is handed over to it.
    """
    if exc_type is SystemExit:
        return
    import traceback

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        return  # Crash happened before/after the app — terminal output only.
    tb_text = "".join(traceback.format_exception(exc_type, exc, tb))
    short = f"{exc_type.__name__}: {exc}"
    if threading.current_thread() is threading.main_thread():
        _exec_crash_dialog(short, tb_text)
    else:
        QTimer.singleShot(0, app, lambda: _exec_crash_dialog(short, tb_text))


def _exec_crash_dialog(short: str, tb_text: str) -> None:
    """Modal dialog with copy-to-clipboard; one at a time."""
    global _CRASH_DIALOG_OPEN
    if _CRASH_DIALOG_OPEN:
        return
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app.ui.main_window import APP_NAME
    _CRASH_DIALOG_OPEN = True

    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle(f"{APP_NAME} — Unexpected Error")
    box.setText("An unexpected error occurred and the operation could not complete.")
    box.setInformativeText(
        f"{short}\n\nThe full traceback has been written to bytehound.log. "
        "Click 'Copy Details' to copy it to your clipboard for a bug report."
    )
    box.setDetailedText(tb_text)
    # ActionRole keeps the dialog open after click so the user can copy
    # AND read the dialog. Close button explicitly dismisses.
    copy_btn = box.addButton("Copy Details", QMessageBox.ButtonRole.ActionRole)
    close_btn = box.addButton(QMessageBox.StandardButton.Close)
    box.setDefaultButton(close_btn)

    try:
        while True:
            box.exec()
            clicked = box.clickedButton()
            if clicked is copy_btn:
                QApplication.clipboard().setText(tb_text)
                # Loop so Copy doesn't dismiss — the user can then click Close.
                continue
            break
    finally:
        _CRASH_DIALOG_OPEN = False


def _run_app() -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    os.environ.setdefault("QT_SCALE_FACTOR_ROUNDING_POLICY", "PassThrough")
    os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false")

    import qdarktheme
    from PySide6.QtCore import QSettings, Qt, qInstallMessageHandler, QtMsgType
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtWidgets import QApplication

    from app.ui.main_window import MainWindow, APP_ORG, APP_NAME, APP_DISPLAY_NAME, _find_logo
    from app.ui.widgets import TitleBarThemeFilter

    def _qt_message_handler(msg_type, context, message):
        # Filter benign Windows GDI display enumeration warnings
        if "Unable to obtain handle for monitor" in message or "monitorData" in message:
            return
        if msg_type == QtMsgType.QtWarningMsg:
            logging.getLogger("qt").debug("%s", message)
        elif msg_type == QtMsgType.QtCriticalMsg:
            logging.getLogger("qt").error("%s", message)
        elif msg_type == QtMsgType.QtFatalMsg:
            logging.getLogger("qt").critical("%s", message)

    qInstallMessageHandler(_qt_message_handler)

    if hasattr(QApplication, "setHighDpiScaleFactorRoundingPolicy"):
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    app.setOrganizationName(APP_ORG)

    icon_path = _find_logo("logo_sq.ico") or _find_logo("logo_sq.png")
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))

    # Allow Ctrl+C to cleanly kill the application from the terminal.
    # Otherwise, PySide6 swallows the KeyboardInterrupt in its C++ event loop.
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    settings = QSettings(APP_ORG, APP_NAME)
    saved_theme = str(settings.value("ui/theme", "dark"))
    qdarktheme.setup_theme(saved_theme, corner_shape="rounded")

    font = QFont("PT Sans", 10)
    font.setStyleHint(QFont.StyleHint.SansSerif)
    app.setFont(font)

    # Parented to the application, so Qt keeps the filter alive as long as the
    # app runs (it used to be stored as an ad-hoc attribute on QApplication).
    titlebar_filter = TitleBarThemeFilter(settings, app)
    app.installEventFilter(titlebar_filter)

    window = MainWindow()
    app.aboutToQuit.connect(window.close)
    window.show()
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bytehound", add_help=True)
    parser.add_argument(
        "--profile",
        action="store_true",
        help="Run under cProfile and dump a .prof file on exit (for diagnosing CPU usage).",
    )
    parser.add_argument(
        "--validate",
        type=str,
        metavar="CONFIG_FILE",
        help="Validate a config file without opening the GUI and exit. Returns 0 if valid, 1 otherwise.",
    )
    parser.add_argument(
        "--selftest-capture",
        action="store_true",
        help="Stream test frames through a capture process over loopback and exit. Returns 0 on success.",
    )
    parser.add_argument(
        "--selftest-finish",
        action="store_true",
        help="Record and finish a short session through the helper process and exit. Returns 0 on success.",
    )
    parser.add_argument(
        "--selftest-merge",
        action="store_true",
        help="Record a short session and merge it as Tools > Merge Session does (child process). Returns 0 on success.",
    )
    args, remaining = parser.parse_known_args(argv)
    # Strip our own flags so Qt sees a clean argv.
    sys.argv = [sys.argv[0], *remaining]

    configure_logging(
        level=logging.INFO,
        console=bool(args.validate or args.profile or args.selftest_capture or args.selftest_finish
                     or args.selftest_merge)
    )

    if args.validate:
        # Structure, loader rules and semantic warnings (Plane.md Part C2).
        from app.decoder.validation import validate
        report = validate(args.validate)
        if not report.ok:
            details = "\n".join(str(i) for i in report.errors)
            print(f"ERROR: Config validation failed for {args.validate}\n{details}", file=sys.stderr)
            return 1
        config = report.config
        assert config is not None  # a report without errors always carries the config
        print(f"OK: Config {args.validate} is valid.")
        print(f"Loaded {len(config.all_signals)} signals across {len(config.frames)} frames.")
        if report.fingerprint:
            print(f"Fingerprint (SHA-256): {report.fingerprint}")
        for w in report.warnings:
            print(str(w))
        return 0

    if args.selftest_capture:
        from app.serial_io.capture_process import selftest
        return selftest()

    if args.selftest_finish:
        from app.serial_logging.selftest import selftest_finish
        return selftest_finish()

    if args.selftest_merge:
        from app.serial_logging.selftest import selftest_merge
        return selftest_merge()

    if not args.profile:
        return _run_app()

    profile_dir = _log_dirs()[0]
    profile_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    prof_path = profile_dir / f"bytehound-{stamp}.prof"

    logging.getLogger("bytehound").info("Profiling enabled — output will be %s", prof_path)

    profiler = cProfile.Profile()
    profiler.enable()
    try:
        rc = _run_app()
    finally:
        profiler.disable()
        profiler.dump_stats(str(prof_path))
        stats = pstats.Stats(profiler).sort_stats("cumulative")
        print(f"\n=== Top 30 by cumulative time ===  (full dump: {prof_path})")
        stats.print_stats(30)
        stats.sort_stats("tottime")
        print("\n=== Top 30 by self (tottime) ===")
        stats.print_stats(30)
    return rc


if __name__ == "__main__":
    # Prevent fork-bomb when the frozen EXE spawns child processes (PyInstaller).
    multiprocessing.freeze_support()
    # Enable crisp rendering on 4K / HiDPI monitors before QApplication starts.
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false")
    sys.exit(main())
