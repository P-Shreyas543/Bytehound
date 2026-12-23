"""A damaged saved setting must never keep the app from starting: the user
cannot reach a menu to repair it (GitHub #27 and #28 were exactly this)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QSettings
from PySide6.QtWidgets import QApplication

UI = Path(__file__).resolve().parents[1] / "app" / "ui"

# Every key the UI reads, found in the source so that new ones are covered.
KEYS = sorted({
    re.sub(r"\{[^}]*\}", "0", key)
    for path in UI.glob("*.py")
    for key in re.findall(r"settings\.value\(\s*f?\"([^\"]+)\"", path.read_text(encoding="utf-8"))
} | {"analysis/cursor_positions", "analysis/recent_files", "conn/baud", "conn/timeout_ms", "conn/data_bits",
     "conn/stop_bits", "conn/parity", "conn/type", "conn/tcp_port", "conn/udp_port", "conn/auto_reconnect"})
GARBAGE = {"text": "garbage", "empty": "", "number": -7, "nested": [["x", "y"], ["bad"], 5], "odd list": [None, "a"]}


@pytest.fixture(scope="module", autouse=True)
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.mark.parametrize("kind", GARBAGE)
@pytest.mark.parametrize("window", ["main", "analysis", "connection"])
def test_app_opens_with_damaged_settings(kind, window):
    from app.ui.analysis_suite import AnalysisSuiteWindow
    from app.ui.dialogs import ConnectionDialog
    from app.ui.main_window import APP_NAME, APP_ORG, MainWindow

    settings = QSettings(APP_ORG, APP_NAME)
    make = {"main": MainWindow, "analysis": AnalysisSuiteWindow,
            "connection": lambda: ConnectionDialog(settings)}[window]
    settings.clear()
    for key in KEYS:
        settings.setValue(key, GARBAGE[kind])
    settings.sync()
    try:
        win = make()
        QCoreApplication.processEvents()
        win.close()
        win.deleteLater()
    finally:
        settings.clear()


def test_undamaged_curves_survive_next_to_damaged_ones():
    from app.ui.plot_orchestration import _saved_signal_key
    assert _saved_signal_key(["752", "Pack_Voltage"]) == (752, "Pack_Voltage")
    assert _saved_signal_key(["calc", "Cell max"]) == ("calc", "Cell max")
    assert _saved_signal_key(["x", "y"]) is None
