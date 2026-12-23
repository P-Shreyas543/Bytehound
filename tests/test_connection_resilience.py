"""Connection handling a user relies on during a long recording: a slow write
is not an unplug, Disconnect means disconnect, and Cancel means keep going."""

from __future__ import annotations

import sys
import threading
import time

import pytest
import serial
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from app.serial_io import serial_worker
from app.serial_io.serial_worker import PollingWorker, SerialSettings
from tests.conftest import dummy_protocol_config


@pytest.fixture(scope="module", autouse=True)
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def win(monkeypatch):
    import app.ui.main_window as mw
    monkeypatch.setattr(mw.MainWindow, "_check_and_recover_temp_logs", lambda self: None)
    window = mw.MainWindow()
    yield window
    window._logging = False
    window.close()


def _pump(seconds=0.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)


class FakePort:
    """A serial port that behaves as pyserial does when closed under a read."""

    def __init__(self, **kwargs):
        self.options = kwargs
        self.is_open = True
        self.write_error = None
        self.hold = False       # block inside the read until closed
        self.blocked = threading.Event()

    def reset_input_buffer(self):
        pass

    @property
    def in_waiting(self):
        self.blocked.set()
        while self.hold and self.is_open:
            time.sleep(0.001)
        if not self.is_open:
            raise serial.SerialException("ClearCommError failed (OSError(9, 'The handle is invalid.', None, 6))")
        return 0

    def write(self, data):
        if self.write_error:
            raise self.write_error
        return len(data)

    def close(self):
        self.is_open = False


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(serial_worker, "ErrorTrackingSerial", FakePort)
    w = PollingWorker(SerialSettings(port="COM9", baud_rate=9600), dummy_protocol_config(header=b"\xAA\x55"), [])
    w.lost, w.warnings = [], []
    w.connection_lost.connect(lambda: w.lost.append(1))
    w.warning_occurred.connect(w.warnings.append)
    w.open()
    w._serial.blocked.wait(2)
    yield w
    w.close()


def test_write_timeout_keeps_the_connection(worker):
    worker._serial.write_error = serial.SerialTimeoutException("Write timeout")
    worker.enqueue_priority_tx(b"\x00" * 64)
    _pump()
    assert worker.lost == []
    assert worker.is_open
    assert "not sent" in worker.warnings[0].lower()


def test_write_timeout_leaves_time_for_a_whole_frame_at_low_baud(worker):
    # 255 payload bytes + overhead at 9600 baud take 0.27 s on the wire.
    assert worker._serial.options["write_timeout"] >= 0.3


def test_unplug_is_still_reported_once(worker):
    worker._serial.is_open = False
    _pump()
    assert worker.lost == [1]


def test_user_disconnect_is_not_reported_as_an_unplug(worker):
    worker._serial.hold = True
    _pump(0.05)
    worker.close()
    _pump(0.05)
    assert worker.lost == []


def test_cancelling_close_keeps_the_live_view_running(win, monkeypatch):
    win._logging = True
    win._ui_timer.start()
    win._y_autofit_timer.start()
    win._reconnect_timer.start(60_000)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Cancel)
    assert win.close() is False
    assert win._ui_timer.isActive()
    assert win._y_autofit_timer.isActive()
    assert win._reconnect_timer.isActive()


def test_automatic_reconnect_can_be_cancelled(win, monkeypatch):
    """Clicking the button used to open the connection dialog while the retry
    timer kept running behind it: the retry could open the port, and the
    user's OK then orphaned that worker."""
    import app.ui.main_window as mw
    dialogs = []

    class Dialog:
        def __init__(self, *a, **k):
            dialogs.append(self)

        def exec(self):
            return QDialog.DialogCode.Rejected
    monkeypatch.setattr(mw, "ConnectionDialog", Dialog)
    win._load_default_config()
    win._saved_settings = SerialSettings(port="COM9", auto_reconnect=True)
    win._on_connection_lost()
    assert win._connect_action.text() == "Cancel Reconnect"
    win._on_toggle_connect()
    assert not win._reconnect_timer.isActive()
    assert win._connect_action.text() == "Connect"
    assert dialogs == []
    win._on_toggle_connect()
    assert len(dialogs) == 1


def test_connecting_closes_the_previous_connection_first(win, monkeypatch):
    win._load_default_config()
    monkeypatch.setattr(serial_worker, "ErrorTrackingSerial", FakePort)
    assert win._attempt_connect(SerialSettings(port="COM8"))
    first = win._serial
    assert win._attempt_connect(SerialSettings(port="COM9"))
    assert win._serial is not first
    assert first.isFinished()


# ─── Crash reporting ────────────────────────────────────────────────────────


def test_crash_dialog_is_shown_from_the_gui_thread_only(monkeypatch):
    import app.main as main
    shown = []
    monkeypatch.setattr(main, "_exec_crash_dialog", lambda *a: shown.append(threading.current_thread()))

    def crash():
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            main._show_crash_dialog(*sys.exc_info())
    t = threading.Thread(target=crash)
    t.start()
    t.join()
    assert shown == []
    _pump(0.05)
    assert shown == [threading.main_thread()]
    crash()
    _pump(0.05)
    assert len(shown) == 2, "a second crash is reported too"


def test_installed_app_logs_outside_its_program_folder(monkeypatch, tmp_path):
    """The per-user install folder is writable, so the log used to land in
    ``_internal`` — deleted by every update, just when it was needed."""
    import app.main as main
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert main._log_dirs() == [tmp_path / "Bytehound" / "logs"]
