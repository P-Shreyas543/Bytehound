"""Parameter Editor writes: the frame sent to the device changes the chosen
signal and nothing else."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QMessageBox, QTableWidget

from app.decoder.config_loader import load_config
from app.protocol.packet_parser import create_parser
from app.ui import parameter_editor
from app.ui.parameter_editor import ParameterEditorMixin


@pytest.fixture(scope="module", autouse=True)
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def answers(monkeypatch):
    """What the user answers, and the questions that were asked."""
    state = dict(reply=QMessageBox.StandardButton.No, asked=[])

    def question(_parent, _title, text, *_a, **_k):
        state["asked"].append(text)
        return state["reply"]
    monkeypatch.setattr(QMessageBox, "question", question)
    return state


class Editor(ParameterEditorMixin):
    def __init__(self, *variables, received=None):
        self._config = load_config(dict(
            protocol=[dict(profile_name="P", header_hex="AA55", frame_id_size="2", length_size="1",
                           crc_type="crc16_modbus", enabled="TRUE")],
            frames=[dict(frame_id="0x10", frame_name="F", payload_length="4")],
            variables=[dict(id_or_address="0x10", read_write="RW", **v) for v in variables]))
        self._latest_payload_by_frame = {0x10: received} if received is not None else {}
        self._serial = MagicMock(is_open=True)
        self._editor_table = QTableWidget(0, 4)
        self.toasts = []

    def _toast(self, text):
        self.toasts.append(text)

    def _log_activity(self, _text):
        pass

    def write(self, name, value):
        spec = next(s for s in self._config.all_signals if s.signal_name == name)
        self._on_editor_write(spec, str(value))

    def sent(self):
        parser = create_parser(self._config.protocol)
        for call in self._serial.enqueue_priority_tx.call_args_list:
            parser.feed(call.args[0])
        return [p.payload for p in parser.extract_all()]


LIMIT = dict(signal_name="Limit", data_type="uint16")
MODE = dict(signal_name="Mode", data_type="uint8")


def test_writing_a_packed_field_keeps_its_neighbours(answers):
    ed = Editor(dict(signal_name="Lo", data_type="uint8", start_byte="1", bit_index="0", bit_length="4"),
                dict(signal_name="Hi", data_type="uint8", start_byte="1", bit_index="4", bit_length="4"),
                received=b"\x11\xAB\x33\x44")
    ed.write("Hi", 5)
    assert ed.sent() == [b"\x11\x5B\x33\x44"]


def test_unknown_neighbours_are_not_zeroed_without_asking(answers):
    ed = Editor(LIMIT, MODE)
    ed.write("Limit", 500)
    assert ed.sent() == []
    assert "Mode" in answers["asked"][0]


def test_accepted_zeroing_is_sent_and_asked_once(answers):
    answers["reply"] = QMessageBox.StandardButton.Yes
    ed = Editor(LIMIT, MODE)
    ed.write("Limit", 500)
    ed.write("Limit", 600)
    assert ed.sent() == [b"\xF4\x01\x00\x00", b"\x58\x02\x00\x00"]
    assert len(answers["asked"]) == 1


def test_two_quick_writes_both_stick_before_the_device_reports_back(answers):
    ed = Editor(LIMIT, MODE, received=b"\x00\x00\x07\x00")
    ed.write("Limit", 500)
    ed.write("Mode", 3)
    assert ed.sent()[-1] == b"\xF4\x01\x03\x00"
    assert answers["asked"] == []


def test_a_value_the_device_changed_later_is_not_reverted(answers, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(parameter_editor.time, "monotonic", lambda: clock[0])
    ed = Editor(LIMIT, MODE, received=b"\x00\x00\x07\x00")
    ed.write("Limit", 500)
    clock[0] += 60
    ed._latest_payload_by_frame[0x10] = b"\x2C\x01\x09\x00"     # Limit is now 300, Mode 9
    ed.write("Mode", 3)
    assert ed.sent()[-1] == b"\x2C\x01\x03\x00"


def test_full_uint32_range_and_scaled_values_can_be_entered(answers):
    ed = Editor(dict(signal_name="Serial", data_type="uint32", max_value="4294967295", scale="1"),
                received=bytes(4))
    ed._populate_editor_table()
    ed._editor_table.cellWidget(0, 3).findChild(QAbstractSpinBox).setValue(4294967295)
    ed._editor_table.cellWidget(0, 3).findChild(parameter_editor.QPushButton).click()
    ed2 = Editor(dict(signal_name="Current", data_type="int16", scale="0.1"), received=bytes(4))
    ed2._populate_editor_table()
    ed2._editor_table.cellWidget(0, 3).findChild(QAbstractSpinBox).setValue(-12.5)
    ed2._editor_table.cellWidget(0, 3).findChild(parameter_editor.QPushButton).click()
    assert ed.sent() == [b"\xFF\xFF\xFF\xFF"]
    assert ed2.sent() == [b"\x83\xFF\x00\x00"]
