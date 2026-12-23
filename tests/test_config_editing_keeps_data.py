"""Opening a configuration in the editor or wizard and saving it must not
change anything the user did not change."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QStyleOptionViewItem

from app.decoder.canonical import export, fingerprint, import_config, save_canonical
from app.decoder.config_loader import load_config
from app.decoder.template_io import CONFIG_CSV_FILES, snapshot_config

TEMPLATE = Path(__file__).resolve().parents[1] / "app" / "resources" / "config_template"

EXTRA = {
    "sequence_counters": [{"id_or_address": "0x4000", "signal_name": "Seq", "bits": "8", "step": "1", "enabled": "TRUE"}],
    "value_rules": [{"id_or_address": "0x4000", "signal_name": "Speed", "source_byte": "0", "match_values": "255",
                     "value_if_match": "0", "value_otherwise": "1", "enabled": "FALSE"}],
    "derived": [{"name": "Twice", "expression": "[Speed]*2", "unit": "", "kind": "live", "frame_id": "0x4000",
                 "enabled": "FALSE", "description": ""}],
    "logging": [{"segment_minutes": "30"}],
    "my_notes": [{"note": "from the test bench"}],
}


@pytest.fixture(scope="module", autouse=True)
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def popups(monkeypatch):
    shown = []
    for name in ("critical", "warning", "information"):
        monkeypatch.setattr(QMessageBox, name, lambda *a, _n=name, **k: shown.append((_n, a[2])))
    return shown


@pytest.fixture
def tables():
    return {
        "protocol": [{"profile_name": "P", "parser_type": "framed", "header_hex": "AA 55", "frame_id_size": "2",
                      "length_size": "1", "crc_type": "CRC16_MODBUS", "crc_size": "2", "enabled": "true"}],
        "frames": [{"frame_id": "0x4000", "frame_name": "F", "payload_length": "8", "direction": "RX", "enabled": "1"}],
        "variables": [
            {"id_or_address": "0x4000", "signal_name": "Seq", "data_type": "UINT8", "byte_order": "", "enabled": "TRUE"},
            {"id_or_address": "0x4000", "signal_name": "Speed", "data_type": "uint16", "byte_order": "Big", "enabled": "Yes"},
            {"id_or_address": "0x4000", "signal_name": "Old", "data_type": "uint16", "byte_order": "LITTLE", "enabled": "no"},
        ],
        **EXTRA,
    }


def _write(tables, folder: Path) -> Path:
    folder.mkdir()
    for name, rows in tables.items():
        with (folder / f"{name}.csv").open("w", newline="", encoding="utf-8") as fp:
            w = csv.DictWriter(fp, list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    return folder


@pytest.fixture(params=["csv", "xlsx", "table_json", "canonical_json"])
def config_path(request, tables, tmp_path):
    folder = _write(tables, tmp_path / "cfg")
    if request.param == "csv":
        return folder
    if request.param == "table_json":
        path = tmp_path / "cfg.json"
        path.write_text(json.dumps(tables), encoding="utf-8")
    elif request.param == "canonical_json":
        path = tmp_path / "cfg.json"
        save_canonical(import_config(folder), path)
    else:
        path = tmp_path / "cfg.xlsx"
        export(import_config(folder), path)
    load_config(path)
    return path


def _open(path):
    from app.ui.config_editor import ConfigEditorWindow
    editor = ConfigEditorWindow()
    editor.open_path(path)
    return editor


def test_save_without_changes_keeps_the_whole_configuration(config_path, popups):
    before = fingerprint(import_config(config_path))
    _open(config_path)._on_validate_and_save()
    assert not [p for p in popups if p[0] != "information"]
    assert fingerprint(import_config(config_path)) == before


def test_missing_column_in_the_first_json_row_is_kept(tmp_path, tables):
    tables["variables"][2]["unit"] = "km/h"            # only the last row has a unit
    path = tmp_path / "c.json"
    path.write_text(json.dumps(tables), encoding="utf-8")
    assert [r.get("unit", "") for r in _open(path).get_data()["variables"]] == ["", "", "km/h"]


def test_rows_deleted_in_the_editor_stay_deleted_in_a_csv_folder(tmp_path, tables):
    tables["polling_schedule"] = [{"id_or_address": "0x4000", "interval_ms": "100", "timeout_ms": "50", "enabled": "TRUE"}]
    folder = _write(tables, tmp_path / "cfg")
    editor = _open(folder)
    editor._tables["polling_schedule"].setRowCount(0)
    editor._on_validate_and_save()
    assert load_config(folder).polling_schedules == []


def test_csv_files_keep_their_names(tmp_path, tables):
    folder = _write(tables, tmp_path / "cfg")
    (folder / "variables.csv").rename(folder / "FrameVariables.csv")
    names = sorted(p.name for p in folder.iterdir())
    _open(folder)._on_validate_and_save()
    assert sorted(p.name for p in folder.iterdir()) == names


def test_new_sheets_offer_the_columns_the_loader_reads():
    from app.ui.config_editor import ConfigEditorWindow
    table = ConfigEditorWindow()._tables["sequence_counters"]
    assert [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())][:2] == ["id_or_address", "signal_name"]


def test_closing_after_a_failed_save_keeps_the_edits(tmp_path, tables, monkeypatch):
    from PySide6.QtGui import QCloseEvent
    editor = _open(_write(tables, tmp_path / "cfg"))
    editor._mark_dirty()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(editor, "_save_to_path", lambda _p: (_ for _ in ()).throw(OSError("disk full")))
    event = QCloseEvent()
    editor.closeEvent(event)
    assert not event.isAccepted()


def test_session_snapshot_and_template_export_include_every_table(tmp_path, tables):
    folder = _write({k: v for k, v in tables.items() if k != "my_notes"}, tmp_path / "cfg")
    snapshot = snapshot_config(folder, tmp_path / "session")
    assert fingerprint(import_config(snapshot)) == fingerprint(import_config(folder))
    assert {f"{t}.csv" for t in EXTRA if t != "my_notes"} <= set(CONFIG_CSV_FILES)


# ── Wizard ──────────────────────────────────────────────────────────────


@pytest.fixture
def wizard():
    from app.ui.config_wizard import ProtocolWizardDialog
    w = ProtocolWizardDialog()
    w._update_step3_delegates()
    yield w
    w.close()


def _generate(wizard, tmp_path, monkeypatch):
    from app.ui import config_wizard as cw
    out = tmp_path / "wizard.xlsx"
    monkeypatch.setattr(cw.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    wizard._save_wizard_config()
    return out


@pytest.mark.parametrize("column,value", [(2, "uint16"), (7, "mV/ms"), (8, "My Group"), (0, "0x9999")])
def test_opening_a_wizard_cell_does_not_change_it(wizard, column, value):
    table = wizard.vars_table
    table.item(0, column).setText(value)
    index = table.model().index(0, column)
    delegate = table.itemDelegateForColumn(column)
    editor = delegate.createEditor(table, QStyleOptionViewItem(), index)
    delegate.setEditorData(editor, index)
    delegate.setModelData(editor, table.model(), index)
    assert table.item(0, column).text() == value


def test_wizard_offers_the_data_types_the_loader_accepts(wizard):
    from app.decoder.types import SUPPORTED_FMT_TYPES
    for table in (wizard.vars_table, wizard.tx_fields_table):
        assert set(table.itemDelegateForColumn(2).options) == set(SUPPORTED_FMT_TYPES)


def test_wizard_config_has_only_what_the_user_defined(wizard, tmp_path, monkeypatch, popups):
    """The template's polling, bitfields and enums were added to every new
    configuration: the app then sent requests for frames nobody defined."""
    for table in (wizard.frames_table, wizard.vars_table, wizard.tx_cmd_table, wizard.tx_fields_table):
        table.setRowCount(0)
    wizard._add_frame_row()
    wizard.frames_table.item(0, 0).setText("0x0123")
    wizard._add_var_row()
    out = _generate(wizard, tmp_path, monkeypatch)
    assert not [p for p in popups if p[0] != "information"]
    cfg = load_config(out)
    assert set(cfg.frames) == {0x0123} and [s.signal_name for s in cfg.all_signals] == ["Signal_1"]
    assert not cfg.polling_schedules and not cfg.calc_groups


def test_wizard_does_not_report_success_for_an_unusable_config(wizard, tmp_path, monkeypatch, popups):
    wizard.vars_table.item(0, 0).setText("not a frame id")
    created = []
    wizard.protocol_created.connect(created.append)
    out = _generate(wizard, tmp_path, monkeypatch)
    assert [p[0] for p in popups] == ["critical"]
    assert created == [] and not out.exists()


def test_new_wizard_frames_get_hex_looking_ids(wizard):
    wizard.frames_table.setRowCount(0)
    wizard._add_frame_row()
    assert wizard.frames_table.item(0, 0).text() == "0x2000"
    assert wizard.frames_table.item(0, 3).flags() & Qt.ItemFlag.ItemIsEditable
