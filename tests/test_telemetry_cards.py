"""Telemetry cards: one card per (frame, signal), and never "OK" for a value
that was not decoded."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from app.decoder.config_loader import load_config
from app.ui.telemetry_cards import TelemetryCardsView


@pytest.fixture(scope="module", autouse=True)
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def view():
    rows = [dict(id_or_address=fid, signal_name=name, data_type=dt)
            for fid in ("0x10", "0x20") for name, dt in (("Voltage", "uint16"), ("Relay", "bool"))]
    v = TelemetryCardsView()
    v.rebuild_from_config(load_config(dict(
        protocol=[dict(profile_name="P", header_hex="AA55", frame_id_size="2", length_size="1",
                       crc_type="crc16_modbus", enabled="TRUE")],
        frames=[dict(frame_id="0x10", frame_name="A", payload_length=""),
                dict(frame_id="0x20", frame_name="B", payload_length="")],
        variables=rows)))
    return v


def test_same_signal_name_in_two_frames_has_two_live_cards(view):
    view.update_signal_value((0x10, "Voltage"), 1.0)
    view.update_signal_value((0x20, "Voltage"), 2.0)
    assert view._cards[(0x10, "Voltage")].val_label.text() == "1.000"
    assert view._cards[(0x20, "Voltage")].val_label.text() == "2.000"


def test_quick_plot_and_its_check_mark_name_the_frame(view):
    asked = []
    view.quick_plot_requested.connect(lambda key, _w: asked.append(key))
    view._cards[(0x20, "Voltage")].plot_btn.click()
    assert asked == [(0x20, "Voltage")]
    view.sync_plot_active_states([(0x20, "Voltage")])
    assert [k for k, c in view._cards.items() if c.plot_btn.isChecked()] == [(0x20, "Voltage")]


@pytest.mark.parametrize("name", ["Voltage", "Relay"])
def test_undecodable_value_is_not_shown_as_ok_or_off(view, name):
    view.update_signal_value((0x10, name), "-", "Payload too short: needs bytes 0..2 but payload is 1 bytes")
    card = view._cards[(0x10, name)]
    assert card.val_label.text() == "--"
    assert card.status_pill.text() == "WARN"
    assert "too short" in card.status_pill.toolTip()
