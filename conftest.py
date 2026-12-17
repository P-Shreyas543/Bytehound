"""Project-root conftest: ensure `app` package is importable from tests.

pytest rootdir defaults to this file's directory, so adding it to
``sys.path`` makes `from app.protocol.crc import ...` resolve regardless
of where pytest is invoked from.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
import pytest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# Test level classification (unit / integration / system / acceptance).
# Directory-based for system/acceptance; file-based for integration modules
# that construct MainWindow, spin up worker threads/sockets, or drive disk
# sessions; everything else under tests/ is unit.
INTEGRATION_MODULES = {
    "test_analysis_suite_loading", "test_analysis_suite_ui", "test_boot_smoke",
    "test_capture_process", "test_config_import_ui", "test_connection_dialog",
    "test_finishing_resilience", "test_gui_load", "test_live_plot_correctness",
    "test_live_plot_perf", "test_live_plot_ux", "test_main_window_layout",
    "test_merge_session_gui", "test_polling_worker", "test_popups_and_logging_guarantees",
    "test_reconnect", "test_serial_worker", "test_serial_workers_and_timing",
    "test_session_gui", "test_session_logfile", "test_socket_io",
    "test_warning_badge", "test_worker_session_logging",
}
_LEVEL_DIRS = {"system", "acceptance"}


def pytest_collection_modifyitems(config, items):
    for item in items:
        path = Path(str(item.fspath))
        level = next((p for p in path.parts if p in _LEVEL_DIRS), None)
        if level is None:
            level = "integration" if path.stem in INTEGRATION_MODULES else "unit"
        item.add_marker(getattr(pytest.mark, level))


@pytest.fixture(autouse=True)
def mock_temp_log_recovery():
    """Ensure tests never block on the GUI recovery prompt for orphaned logs."""
    with patch("app.ui.main_window.MainWindow._check_and_recover_temp_logs", return_value=None):
        yield


@pytest.fixture(autouse=True)
def delete_leaked_windows():
    """Delete top-level widgets a test created and left behind.

    Tests close their MainWindow but never delete it, and MainWindow has no
    WA_DeleteOnClose, so each test leaked a full window (plots, timers,
    docks). Widgets that existed before the test (module or session fixtures)
    are left alone. Any modal confirmation box raised during closeEvent is
    answered No so cleanup never hangs.
    """
    import shiboken6
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QMessageBox

    def address(w):
        return shiboken6.getCppPointer(w)[0]

    app = QApplication.instance()
    before = set(map(address, app.topLevelWidgets())) if app else set()
    yield
    app = QApplication.instance()
    if app is None:
        return
    import pyqtgraph as pg

    no_btn = QMessageBox.StandardButton.No
    with patch.object(QMessageBox, "question", return_value=no_btn), \
            patch.object(QMessageBox, "warning", return_value=no_btn), \
            patch.object(QMessageBox, "exec", return_value=no_btn):
        for w in app.topLevelWidgets():
            if shiboken6.isValid(w) and address(w) not in before:
                w.close()
                for view in w.findChildren(pg.GraphicsView):
                    view.close()
                w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# ---------------------------------------------------------------------------
# Settings isolation: tests must never read or write the user's real
# Bytehound settings (Windows registry), and two test runs must not race on
# them (seen: test_window_state_schema_version_discards_stale_blobs failing
# while two suites ran at once). Every QSettings(org, app) — wherever it is
# constructed — is redirected to an .ini file in a per-run temp folder.
# Explicit file-based QSettings(path, format) pass through unchanged.
# ---------------------------------------------------------------------------
import PySide6.QtCore as _QtCore  # noqa: E402

_RealQSettings = _QtCore.QSettings


def _make_isolated_qsettings(folder: Path):
    class IsolatedQSettings(_RealQSettings):
        def __init__(self, *args, **kwargs):
            if len(args) >= 2 and isinstance(args[1], _RealQSettings.Format):
                super().__init__(*args, **kwargs)          # (path, format): a real file
                return
            names = [a for a in args if isinstance(a, str)]
            if not names:
                app = _QtCore.QCoreApplication
                names = [app.organizationName() or "Bytehound", app.applicationName() or "Bytehound"]
            org = names[0]
            app_name = names[1] if len(names) > 1 else ""
            safe = "".join(ch if ch.isalnum() else "_" for ch in f"{org}__{app_name}")
            parent = next((a for a in args if isinstance(a, _QtCore.QObject)), None)
            super().__init__(str(folder / f"{safe}.ini"), _RealQSettings.Format.IniFormat, parent)

    return IsolatedQSettings


@pytest.fixture(autouse=True, scope="session")
def _isolated_config_history(tmp_path_factory):
    """Rollback history (Part C4) goes to a temp folder, never the user's
    app data."""
    old = os.environ.get("BYTEHOUND_CONFIG_HISTORY_DIR")
    os.environ["BYTEHOUND_CONFIG_HISTORY_DIR"] = str(tmp_path_factory.mktemp("config_history"))
    yield
    if old is None:
        os.environ.pop("BYTEHOUND_CONFIG_HISTORY_DIR", None)
    else:
        os.environ["BYTEHOUND_CONFIG_HISTORY_DIR"] = old


@pytest.fixture(autouse=True, scope="session")
def _isolated_qsettings(tmp_path_factory):
    folder = tmp_path_factory.mktemp("qsettings")
    isolated = _make_isolated_qsettings(folder)
    patched = []
    _QtCore.QSettings = isolated
    for mod in list(sys.modules.values()):
        try:
            if getattr(mod, "QSettings", None) is _RealQSettings:
                mod.QSettings = isolated
                patched.append(mod)
        except Exception:
            continue
    yield folder
    _QtCore.QSettings = _RealQSettings
    for mod in patched:
        mod.QSettings = _RealQSettings


_FINAL_EXIT_STATUS = None


def pytest_sessionfinish(session, exitstatus):
    """Remember pytest's verdict for :func:`pytest_unconfigure`."""
    global _FINAL_EXIT_STATUS
    _FINAL_EXIT_STATUS = int(exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """Exit with pytest's own status once every report has been written.

    With a QApplication alive the interpreter's final teardown frees Python
    wrappers of Qt objects after Qt is gone and intermittently dies with an
    access violation (exit 139) after every test passed. Destroying the
    leftover widgets first does not help: flushing their deferred deletes
    aborts too, and so did ``os._exit`` on Windows (DLL detach). Nothing
    useful happens after this hook, so end the process without teardown.
    """
    if _FINAL_EXIT_STATUS is None:
        return
    import os
    if os.environ.get("BYTEHOUND_TEST_NORMAL_EXIT"):
        # Diagnostics (task.md Phase 4): run the normal interpreter teardown
        # to observe the underlying exit failure instead of hiding it.
        return
    try:
        from PySide6.QtCore import QCoreApplication
    except Exception:
        return
    if QCoreApplication.instance() is None:
        return
    sys.stdout.flush()
    sys.stderr.flush()
    if sys.platform == "win32":
        # os._exit() calls ExitProcess, which still runs every DLL's detach
        # routine, and Qt's crashed there (access violation inside os._exit,
        # seen 2026-10-17). TerminateProcess does not notify DLLs.
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel32.TerminateProcess(kernel32.GetCurrentProcess(), _FINAL_EXIT_STATUS)
    os._exit(_FINAL_EXIT_STATUS)
