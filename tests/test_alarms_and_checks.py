"""Fault alarms, status texts, and values a configuration must not contain."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.decoder.config_loader import ConfigError, load_config
from app.decoder.frame_decoder import decode_frame
from app.protocol.packet_builder import build_packet

PROTOCOL = [{"profile_name": "P", "parser_type": "framed", "header_hex": "AA 55", "frame_id_size": "2",
             "length_size": "1", "crc_type": "crc16_modbus", "crc_size": "2"}]


def _config(tmp_path: Path, **tables):
    import json
    base = {
        "protocol": PROTOCOL,
        "frames": [{"frame_id": "0x10", "frame_name": "Status", "payload_length": "1"}],
        "variables": [{"id_or_address": "0x10", "signal_name": "State", "data_type": "uint8"}],
    }
    path = tmp_path / "c.json"
    path.write_text(json.dumps({**base, **tables}), encoding="utf-8")
    return load_config(path)


@pytest.fixture
def window(tmp_path):
    from app.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    w = MainWindow()
    w._load_config_from_path(tmp_path / "c.json", config=_config(tmp_path, enums=[
        {"id_or_address": "0x10", "signal_name": "State", "value": str(i), "label": label}
        for i, label in enumerate(["No Fault", "Overvoltage Fault", "Idle"])]), remember=False)
    yield w
    w.close()
    w.deleteLater()
    app.processEvents()


def _feed(window, value):
    window._apply_decoded(decode_frame(window._config, 0x10, bytes([value]), {}))


def _alarms(window):
    return window._activity_log.toPlainText().count("[ALARM]")


@pytest.mark.parametrize("label,is_fault", [
    ("Overvoltage Fault", True), ("FAULT", True), ("CommError", True), ("Cell_Errors", True), ("faulted", True),
    ("No Fault", False), ("NO_FAULT", False), ("NoError", False), ("Fault Cleared", False), ("Error-free", False),
    ("Without error", False), ("Default", False), ("Terror", False), ("Idle", False),
])
def test_which_labels_are_faults(label, is_fault):
    from app.ui.telemetry_pipeline import is_fault_label
    assert is_fault_label(label) is is_fault


def test_no_fault_does_not_raise_an_alarm(window):
    _feed(window, 0)
    assert _alarms(window) == 0


def test_a_fault_that_comes_back_is_reported_again(window, monkeypatch):
    import app.ui.telemetry_pipeline as tp
    now = [1000.0]
    monkeypatch.setattr(tp.time, "monotonic", lambda: now[0])
    _feed(window, 1)
    _feed(window, 1)
    assert _alarms(window) == 1                # once while it lasts
    _feed(window, 0)
    _feed(window, 1)
    assert _alarms(window) == 1                # a flickering fault does not flood the log
    _feed(window, 0)
    now[0] += 60
    _feed(window, 1)
    assert _alarms(window) == 2


def test_an_unknown_state_replaces_the_old_label(window):
    window._update_detail_tabs(decode_frame(window._config, 0x10, b"\x02", {}).signals[0])
    window._update_detail_tabs(decode_frame(window._config, 0x10, b"\x09", {}).signals[0])
    assert window._enum_table.item(0, 2).text() == "9"
    assert "Idle" not in window._enum_table.item(0, 3).text()


def test_frames_that_cannot_be_decoded_do_not_flood_the_console(window):
    for _ in range(500):
        window._apply_decoded(decode_frame(window._config, 0x999, b"\x00", {}))
    assert window._console.toPlainText().count("0x0999") == 1


@pytest.mark.parametrize("column,value", [("baud_rate", "0"), ("baud_rate", "-9600"), ("data_bits", "9"),
                                          ("stop_bits", "3"), ("parity", "X"), ("timeout_ms", "-1")])
def test_impossible_serial_settings_are_refused(tmp_path, column, value):
    row = {"baud_rate": "115200", "data_bits": "8", "stop_bits": "1", "parity": "N", "timeout_ms": "100", column: value}
    with pytest.raises(ConfigError, match=f"serial_defaults.*{column}"):
        _config(tmp_path, serial_defaults=[row])


@pytest.mark.parametrize("column,value", [("interval_ms", "0"), ("interval_ms", "-5"), ("timeout_ms", "0")])
def test_impossible_polling_times_are_refused(tmp_path, column, value):
    row = {"id_or_address": "0x10", "interval_ms": "100", "timeout_ms": "50", column: value}
    with pytest.raises(ConfigError, match=f"polling_schedule row 2.*{column}"):
        _config(tmp_path, polling_schedule=[row])


def test_a_bit_position_without_a_length_is_refused(tmp_path):
    """It was ignored: the whole integer was shown as if it were the field."""
    with pytest.raises(ConfigError, match="variables row 2.*bit_length"):
        _config(tmp_path, variables=[{"id_or_address": "0x10", "signal_name": "Mode", "data_type": "uint8",
                                      "bit_index": "4"}])


@pytest.mark.parametrize("parser", ["waveshare_can_variable_length", "waveshare_can_20_bytes"])
def test_can_ids_above_29_bits_are_not_sent(tmp_path, parser):
    protocol = _config(tmp_path, protocol=[{"profile_name": "P", "parser_type": parser, "header_hex": "AA",
                                            "frame_id_size": "4", "length_size": "1", "crc_type": "none",
                                            "crc_size": "0"}]).protocol
    assert build_packet(protocol, 0x1FFFFFFF, b"\x01")
    with pytest.raises(ValueError, match="CAN ID"):
        build_packet(protocol, 0x20000000, b"\x01")


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_a_signal_that_sends_no_real_number_does_not_break_the_plot(window, value, recwarn):
    """Runs in a timer: an exception there would hit the user every 0.5 s."""
    key = (0x10, "State")
    window._add_signal_to_panel(0, key)
    buf = window._plot_history_buffer(key) if hasattr(window, "_plot_history_buffer") else None
    if buf is None:
        from app.ui.plot_panel import TimeSeriesBuffer
        buf = window._plot_history[key] = TimeSeriesBuffer()
    for i, v in enumerate((value, value, 5.0)[:3 if value == value else 2]):
        buf.append(float(i) / 10, v)
    window._plot_window_seconds = None
    window._fit_panel_y_now(window._plot_panels[0])
    assert not [w for w in recwarn if issubclass(w.category, RuntimeWarning)]
    low, high = window._plot_panels[0].plot_item.getViewBox().viewRange()[1]
    assert low < high < 1e6


def test_a_steady_signal_shows_when_it_last_arrived(window):
    model = window._table_model
    key = (0x10, "State")
    model.stage_live_cells(key, "1", "1", "ok", "10:00:00")
    model.commit_staged()
    model.stage_live_cells(key, "1", "1", "ok", "10:00:05")
    model.commit_staged()
    assert model.cell_text(model.row_for_key(key), 9) == "10:00:05"
