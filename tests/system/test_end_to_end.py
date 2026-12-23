"""System tests: the complete app against a simulated BMS over a real wire.

Each test drives the real MainWindow (real config loader, PollingWorker
thread, parser, decoder, 60 Hz UI pipeline, loggers) the way an operator
would, and checks what the operator sees or what lands on disk / the wire.
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import time

import openpyxl
import pytest
from PySide6.QtWidgets import QApplication

from tests.system.conftest import CANONICAL_CONFIG, number, table_values, tcp_settings, wait_until
from tests.system.sim_device import FRAME_CELLS, PtyBms, encode_frame

ROOT = CANONICAL_CONFIG.parents[2]


def connect(window, settings) -> None:
    assert window._attempt_connect(settings), "connection failed"
    wait_until(lambda: window._packet_count >= 10, 5, "first telemetry")


def test_live_telemetry_is_decoded_into_the_table(window, device, error_boxes):
    connect(window, tcp_settings(device))

    values = table_values(window)
    assert number(values["Cell Voltage 1"]) == pytest.approx(3.300)
    assert number(values["Cell Voltage 2"]) == pytest.approx(3.310)
    assert values["BMS State"] == "Charge"                 # enum label
    assert values["FET Status"] == "Main FET Status"       # bitfield label
    # calc_groups "Cells": min|max|diff|avg
    assert number(values["Cells min"]) == pytest.approx(3.300)
    assert number(values["Cells max"]) == pytest.approx(3.310)
    assert number(values["Cells diff"]) == pytest.approx(0.010)
    assert number(values["Cells avg"]) == pytest.approx(3.305)
    assert error_boxes == []


def test_device_value_changes_reach_the_table(window, device):
    connect(window, tcp_settings(device))
    device.cell_mv = [3650, 3100]
    wait_until(lambda: number(table_values(window)["Cell Voltage 1"]) == pytest.approx(3.650),
               3, "updated cell voltage")
    assert number(table_values(window)["Cells diff"]) == pytest.approx(0.550)


def test_stream_recovers_from_garbage_and_corrupted_frames(window, device):
    connect(window, tcp_settings(device))
    bad_crc = bytearray(encode_frame(FRAME_CELLS, struct.pack(">HH", 1, 1)))
    bad_crc[-1] ^= 0xFF
    device.inject(b"\x00\xFF\xAA\x13\x55" + bytes(bad_crc) + b"\xAA\x55\x00")
    device.cell_mv = [3412, 3413]

    wait_until(lambda: number(table_values(window)["Cell Voltage 1"]) == pytest.approx(3.412),
               3, "a good frame after the corrupted bytes")
    # The corrupted frame's values (0.001 V) must never have been displayed.
    assert number(table_values(window)["Cells min"]) == pytest.approx(3.412)


def test_tx_command_from_the_panel_arrives_on_the_wire(window, device):
    connect(window, tcp_settings(device))

    window._tx_command_combo.setCurrentText("Set Charge Current")
    window._tx_field_inputs["Current Limit"].setText("12.5")   # A, scale 0.1
    window._send_tx_command()

    expected = encode_frame(0x8002, struct.pack(">H", 125))
    wait_until(lambda: expected in device.received(), 3, "Set Charge Current frame")

    window._tx_command_combo.setCurrentText("Request Fault Codes")
    window._send_tx_command()
    wait_until(lambda: encode_frame(0x8001, b"\x01") in device.received(), 3, "Request Fault Codes frame")


@pytest.mark.parametrize("console", ["console shown", "console hidden"])
def test_logging_session_writes_raw_and_decoded_workbooks(window, device, tmp_path, console):
    # Lossless raw capture (.bhraw) and decoded session logs must stay complete
    # even while the Raw Console dock is hidden.
    from app.serial_logging.raw_capture import RX, TX, iter_raw_capture

    window._console_dock.setVisible(console == "console shown")
    connect(window, tcp_settings(device))
    session_dir = tmp_path / "session"
    assert window._start_logging_file(session_dir)
    window._tx_command_combo.setCurrentText("Request Fault Codes")
    window._send_tx_command()
    # A long window, so the few packets already queued in the UI when
    # logging started (counted but legitimately not logged) don't matter.
    start = window._packet_count
    wait_until(lambda: window._packet_count >= start + 200, 10, "logged telemetry")
    received = window._packet_count - start
    window._stop_logging()

    raw_path = session_dir / "seg_0001.bhraw"
    decoded_path = session_dir / "seg_0001_event.xlsx"
    assert (session_dir / "session.json").exists()
    assert raw_path.exists() and decoded_path.exists()

    records = list(iter_raw_capture(raw_path))
    rx_bytes = b"".join(data for direction, _ts, data in records if direction == RX)
    tx_bytes = b"".join(data for direction, _ts, data in records if direction == TX)
    hdr_count = rx_bytes.count(b"\xAA\x55")
    assert hdr_count >= received * 0.9, (
        f"raw capture kept {hdr_count} headers for {received} received packets"
    )
    assert encode_frame(0x8001, b"\x01") in tx_bytes, "TX command missing from raw capture"

    wb = openpyxl.load_workbook(decoded_path, read_only=True)
    try:
        assert wb.sheetnames == ["Metadata", "Data"]
        rows = list(wb["Data"].iter_rows(values_only=True))
    finally:
        wb.close()
    header = [str(h) for h in rows[0]]
    volts = header.index("0x10.Cell Voltage 1 (V)")
    state = header.index("0x30.BMS State.label")
    # One wide row per telemetry cycle (both frames).
    assert len(rows) - 1 >= received // 2 * 0.9
    assert all(r[volts] == pytest.approx(3.300) for r in rows[1:])
    assert all(r[state] == "Charge" for r in rows[1:])


def test_auto_reconnect_after_the_device_drops(window, device):
    connect(window, tcp_settings(device, auto_reconnect=True))
    assert device.connections == 1

    device.drop_connection()
    wait_until(lambda: device.connections == 2, 8, "automatic reconnection")
    device.cell_mv = [3555, 3556]
    wait_until(lambda: number(table_values(window)["Cell Voltage 1"]) == pytest.approx(3.555),
               5, "telemetry after reconnect")


def test_disconnect_stops_the_worker_and_releases_the_port(window, device):
    connect(window, tcp_settings(device))
    worker = window._serial
    window._disconnect()
    assert window._serial is None
    assert not worker.isRunning()
    # The device can accept a fresh session afterwards.
    connect(window, tcp_settings(device))
    assert device.connections == 2


@pytest.mark.skipif(os.name != "posix", reason="pseudo-terminals are POSIX only")
def test_serial_port_end_to_end_over_a_pty(window):
    from app.serial_io.serial_worker import SerialSettings

    bms = PtyBms().start()
    try:
        connect(window, SerialSettings(port=bms.port, baud_rate=115200))
        assert number(table_values(window)["Cell Voltage 2"]) == pytest.approx(3.310)
        window._tx_command_combo.setCurrentText("Request Fault Codes")
        window._send_tx_command()
        wait_until(lambda: encode_frame(0x8001, b"\x01") in bms.received(), 3, "TX over serial")
    finally:
        window._disconnect()
        bms.stop()


@pytest.mark.parametrize("config, expected_rc", [
    (CANONICAL_CONFIG, 0),
    (ROOT / "app" / "resources" / "sample_raw_log.txt", 1),   # not a config
])
def test_config_validator_cli(config, expected_rc):
    proc = subprocess.run(
        [sys.executable, "-m", "app.main", "--validate", str(config)],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    assert proc.returncode == expected_rc, proc.stdout + proc.stderr


def test_adding_a_signal_with_another_unit_keeps_the_plot_live(window, device):
    """Linked plots re-align when one is resized or gets a second Y axis.
    That was taken for a pan by the user: the live plot froze ("Explore")."""
    connect(window, tcp_settings(device))
    window._layout_combo.setCurrentText("2×2")
    window._set_plot_live(True)
    for key in ((0x10, "Cell Voltage 1"), (0x30, "BMS State")):
        window._add_signal_to_panel(0, key)
        for _ in range(20):
            QApplication.processEvents()
            time.sleep(0.01)
    assert window._plot_panels[0].right_vb is not None
    assert window._plot_live
    window.resize(window.width() + 150, window.height() + 120)
    for _ in range(20):
        QApplication.processEvents()
        time.sleep(0.01)
    assert window._plot_live
    # A real pan, on any panel, still stops the plot from running away.
    window._plot_panels[1].plot_item.getViewBox().translateBy(x=-1.0)
    assert not window._plot_live


def test_first_launch_shows_a_usable_layout(qapp, device, error_boxes, tmp_path, monkeypatch):
    """Without saved settings the live plot had no height at all, and the
    Raw Console was a tab of the wrong group, on top of the status bar."""
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QTabBar

    import app.ui.main_window as mw
    ini = str(tmp_path / "fresh.ini")
    monkeypatch.setattr(mw, "QSettings", lambda *a: QSettings(ini, QSettings.Format.IniFormat))
    w = mw.MainWindow()
    try:
        w.show()
        w._load_config_from_path(CANONICAL_CONFIG, suppress_popups=True)
        connect(w, tcp_settings(device))
        w._add_signal_to_panel(0, (0x10, "Cell Voltage 1"))
        for _ in range(50):
            QApplication.processEvents()
            time.sleep(0.01)
        assert min(p.plot_item.getViewBox().height() for p in w._plot_panels) > 80
        assert w.tabifiedDockWidgets(w._console_dock) == [w._activity_dock]
        assert w._console_dock not in w.tabifiedDockWidgets(w._bitfields_dock)
        bars = [t for t in w.findChildren(QTabBar) if t.parent() is w and t.isVisible()]
        assert len(bars) == 2
        assert all(t.geometry().bottom() <= w.statusBar().geometry().top() for t in bars)
    finally:
        w._disconnect(reason="Application closed")
        w.close()
