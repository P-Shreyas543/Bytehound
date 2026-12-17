"""Phase 2 closure tests: GUI responsiveness while segment finishing fails,
and clean application shutdown while non-daemon segment finishers are active.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from openpyxl import load_workbook

from app.serial_logging.session import read_manifest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "app" / "resources" / "config_template"


_FAILING_FINISH_CHILD = r'''
import json
import multiprocessing as mp
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, {root!r})
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _percentile(sorted_vals, q: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def main():
    from PySide6.QtCore import QSettings, Qt, QTimer
    from PySide6.QtWidgets import QApplication
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, {ini!r})

    import app.serial_logging._isolated as iso
    import app.ui.main_window as mw
    from app.decoder.config_loader import load_config
    from app.decoder.frame_decoder import decode_frame
    from app.serial_logging.session import SessionLog, SessionSettings

    mw.MainWindow._check_and_recover_temp_logs = lambda self, *a, **k: None
    mw.MainWindow._popup_warning = lambda self, *a, **k: None
    mw.MainWindow._popup_critical = lambda self, *a, **k: None

    failures = [
        iso.HelperFailed("simulated helper crash (exit -11)"),
        TimeoutError("simulated helper timeout after 600s"),
        PermissionError("simulated permission denied writing xlsx"),
    ]
    fail_lock = threading.Lock()
    fail_idx = [0]

    def failing_run_isolated(fn, *args, leftovers=(), **kwargs):
        for p in leftovers:
            pp = Path(p)
            if pp.name.endswith(".partial"):
                pp.write_bytes(b"incomplete")
        time.sleep(0.08)
        with fail_lock:
            exc = failures[fail_idx[0] % len(failures)]
            fail_idx[0] += 1
        for p in leftovers:
            Path(p).unlink(missing_ok=True)
        raise exc

    iso.run_isolated = failing_run_isolated

    app = QApplication(sys.argv)
    win = mw.MainWindow()
    win.show()

    cfg = load_config(Path({template!r}))
    frames = [
        decode_frame(cfg, fid, bytes((i * 5 + fid) & 0xFF for i in range(f.payload_length)))
        for fid, f in cfg.frames.items()
    ]
    frames = [f for f in frames if f is not None]

    warnings_seen = []
    lateness_ms = []
    expected = [0.0]
    folder = Path({session!r})
    now_wall = [time.time()]
    now_perf = [time.perf_counter()]
    state = {{"session": None, "step": 0, "timer": None}}

    def start_measurement():
        win._load_config_from_path(Path({template!r}), suppress_popups=True)
        relay = win._session_relay()

        def on_warn(msg: str) -> None:
            warnings_seen.append(msg)
            win._log_activity(f"[WARN] {{msg}}")

        sess = SessionLog(
            folder,
            cfg,
            SessionSettings(segment_seconds=60.0),
            config_source=Path({template!r}),
            on_warning=relay.wrap(on_warn),
            on_error=relay.wrap(lambda m: warnings_seen.append(m)),
            clock=lambda: now_wall[0],
            perf=lambda: now_perf[0],
            disk_free=lambda _: 50 * 1024 ** 3,
        )
        sess.start()
        state["session"] = sess

        expected[0] = time.perf_counter() + 0.010
        timer = QTimer(win)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.setInterval(10)

        def on_tick():
            t = time.perf_counter()
            lateness_ms.append(max(0.0, (t - expected[0]) * 1000.0))
            expected[0] = t + 0.010

        timer.timeout.connect(on_tick)
        timer.start()
        state["timer"] = timer
        QTimer.singleShot(50, step_work)

    def step_work():
        sess = state["session"]
        i = state["step"]
        if i < 3:
            for _ in range(15):
                for df in frames:
                    sess.log_frame(df, now_perf[0])
                now_wall[0] += 0.1
                now_perf[0] += 0.1
            if i < 2:
                now_wall[0] += 61.0
                now_perf[0] += 61.0
                sess.tick()
            else:
                sess.stop()
            state["step"] = i + 1
            QTimer.singleShot(300, step_work)
            return
        if sess.is_finishing():
            QTimer.singleShot(50, step_work)
            return
        state["timer"].stop()
        vals = sorted(lateness_ms)
        report = {{
            "samples": len(vals),
            "p50": _percentile(vals, 0.50),
            "p95": _percentile(vals, 0.95),
            "p99": _percentile(vals, 0.99),
            "max": vals[-1] if vals else 0.0,
            "warnings": len(warnings_seen),
        }}
        Path({report_path!r}).write_text(json.dumps(report), encoding="utf-8")
        win.close()

    # Wait 400 ms for MainWindow's deferred startup config load to settle first.
    QTimer.singleShot(400, start_measurement)
    return app.exec()


if __name__ == "__main__":
    mp.freeze_support()
    sys.exit(main())
'''


def test_gui_remains_responsive_while_finishing_fails(tmp_path):
    """Phase 2 gate: when the segment-finishing helper crashes, times out, or
    hits a permission error, the GUI event loop stays responsive (p99 <= 50 ms,
    max <= 250 ms), errors are surfaced in session.json + Activity Log, CSVs
    are preserved, and no partial/corrupt xlsx is left behind."""
    ini = tmp_path / "settings"
    folder = tmp_path / "fail_sess"
    report_path = tmp_path / "report.json"
    script = tmp_path / "child_fail_finish.py"
    script.write_text(
        _FAILING_FINISH_CHILD.format(
            root=str(ROOT),
            ini=str(ini),
            template=str(TEMPLATE),
            session=str(folder),
            report_path=str(report_path),
        ),
        encoding="utf-8",
    )

    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"child rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["samples"] >= 60, f"too few latency samples: {report}"
    assert report["p99"] <= 50.0, f"GUI p99 latency {report['p99']:.1f} ms exceeded 50 ms: {report}"
    assert report["max"] <= 250.0, f"GUI max latency {report['max']:.1f} ms exceeded 250 ms: {report}"
    assert report["warnings"] >= 3, f"finishing errors were not surfaced to GUI: {report}"

    manifest = read_manifest(folder)
    assert manifest["status"] == "closed"
    assert len(manifest["segments"]) == 3
    for seg in manifest["segments"]:
        assert seg["status"] == "closed_with_errors"
        assert seg.get("errors"), f"segment {seg['index']} missing error details"
        assert (folder / seg["files"]["event_csv"]).exists()
        assert (folder / seg["files"]["event_csv"]).stat().st_size > 0
        assert not (folder / seg["files"]["event_xlsx"]).exists()
    assert not list(folder.glob("*.partial"))


_CLOSE_DURING_FINISHING_CHILD = r'''
import multiprocessing as mp
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, {root!r})
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

def main():
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, {ini!r})

    import app.ui.main_window as mw
    from app.decoder.config_loader import load_config
    from app.decoder.frame_decoder import decode_frame
    from app.serial_logging.session import SessionLog, SessionSettings

    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    mw.MainWindow._check_and_recover_temp_logs = lambda self, *a, **k: None
    mw.MainWindow._popup_warning = lambda self, *a, **k: None
    mw.MainWindow._popup_critical = lambda self, *a, **k: None
    # Simulate user clicking "Continue in background" / closing immediately so
    # non-daemon finishers must keep the process alive until finishing completes.
    QProgressDialog.wasCanceled = lambda self: True

    app = QApplication(sys.argv)
    win = mw.MainWindow()
    win.show()
    win._load_config_from_path(Path({template!r}), suppress_popups=True)
    cfg = load_config(Path({template!r}))
    frames = [
        decode_frame(cfg, fid, bytes((i * 3 + fid) & 0xFF for i in range(f.payload_length)))
        for fid, f in cfg.frames.items()
    ]
    frames = [f for f in frames if f is not None]

    folder = Path({session!r})
    sess = SessionLog(folder, cfg, SessionSettings(segment_seconds=3600.0), config_source=Path({template!r}))
    sess.start()
    t0 = time.perf_counter()
    for cycle in range(600):
        for df in frames:
            sess.log_frame(df, t0 + cycle * 0.01)
    win._session_log = sess
    win._logging = True

    def close_now():
        win.close()

    QTimer.singleShot(50, close_now)
    return app.exec()

if __name__ == "__main__":
    mp.freeze_support()
    sys.exit(main())
'''


def test_app_closed_during_active_finishing_completes_cleanly_no_orphans(tmp_path):
    """Phase 2 gate: closing the application while a real isolated helper is
    compiling a segment lets non-daemon finishers complete, produces a clean
    closed session with readable xlsx/csv, leaves no .partial/.tmp_data, and
    leaves zero orphan helper processes."""
    from tools.exit_check import _children_of

    ini = tmp_path / "settings"
    session_dir = tmp_path / "close_mid_finish"
    script = tmp_path / "child_close_finish.py"
    script.write_text(
        _CLOSE_DURING_FINISHING_CHILD.format(
            root=str(ROOT), ini=str(ini), template=str(TEMPLATE), session=str(session_dir)
        ),
        encoding="utf-8",
    )

    proc = subprocess.Popen(
        [sys.executable, str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out, err = proc.communicate(timeout=90)
    assert proc.returncode == 0, f"child failed rc={proc.returncode}\nstdout={out}\nstderr={err}"

    # Wait briefly for any helper watcher to exit and confirm zero descendants.
    deadline = time.monotonic() + 5.0
    leftovers = _children_of(proc.pid)
    while leftovers and time.monotonic() < deadline:
        time.sleep(0.1)
        leftovers = _children_of(proc.pid)
    assert not leftovers, f"orphan helper processes left after close: {leftovers}"

    manifest = read_manifest(session_dir)
    assert manifest["status"] == "closed"
    assert len(manifest["segments"]) == 1
    seg = manifest["segments"][0]
    assert seg["status"] == "closed", f"segment not closed cleanly: {seg}"
    assert seg["rows"]["event"] >= 500
    xlsx = session_dir / seg["files"]["event_xlsx"]
    csv_f = session_dir / seg["files"]["event_csv"]
    assert xlsx.exists() and csv_f.exists()
    wb = load_workbook(xlsx, read_only=True)
    try:
        rows = sum(1 for _ in wb["Data"].iter_rows(values_only=True)) - 1
    finally:
        wb.close()
    assert rows == seg["rows"]["event"]
    assert not list(session_dir.glob("*.partial"))
    assert not list(session_dir.glob("*.tmp_data"))
