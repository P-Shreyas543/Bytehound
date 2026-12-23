"""Saving an analysis session and opening it again brings back what was on
screen, and nothing in the Analysis Suite fails silently on short logs."""

from __future__ import annotations

import json
import time

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication, QInputDialog

from app.ui.log_io import LogEntry


@pytest.fixture(scope="module", autouse=True)
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def suite(monkeypatch):
    from app.ui.analysis_suite import AnalysisSuiteWindow
    w = AnalysisSuiteWindow()
    w._math_channels = {}
    w.popups = []
    for name in ("_popup_warning", "_popup_information"):
        monkeypatch.setattr(w, name, lambda title, text, _n=name: w.popups.append((title, text)))
    yield w
    w.close()
    w.deleteLater()


def _wait(predicate, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not predicate():
        QApplication.processEvents()
        time.sleep(0.005)
    assert predicate()


@pytest.fixture
def logs(tmp_path):
    paths = []
    for n in (1, 2):
        p = tmp_path / f"log{n}.csv"
        p.write_text("elapsed_ms,Alpha,Beta,Gamma\n" + "".join(f"{i * 100},{i},{i * n},{-i}\n" for i in range(50)))
        paths.append(p)
    return paths


def _open(suite, session):
    suite._on_session_data_loaded(json.loads(json.dumps(session)))
    _wait(lambda: not suite._loader_threads)
    _wait(lambda: suite._pending_session is None, 2)


def _session(paths, params=("Beta", "Gamma")):
    return {"version": 4, "parameters": list(params), "subplots": [list(params)], "subplot_layout": [list(params)],
            "logs": [{"path": str(p), "color": "#ff0000", "visible": True, "time_offset": 0.0} for p in paths],
            "cursors": {}, "view_range": {"x": [1.0, 2.0]}}


def test_opening_a_saved_session_shows_the_same_curves(suite, logs):
    _open(suite, _session(logs))
    assert sorted(suite._get_checked_params()) == ["Beta", "Gamma"]
    assert suite._get_subplot_groups() == [["Beta", "Gamma"]]


@pytest.mark.parametrize("broken", ["missing", "unreadable", "all missing"])
def test_a_log_that_cannot_be_opened_does_not_stop_the_restore(suite, logs, broken):
    if broken == "unreadable":
        logs[1].write_bytes(b"\x00\x01\x02not a log")
    else:
        logs[1].unlink()
    if broken == "all missing":
        logs[0].unlink()
    _open(suite, _session(logs))
    if broken != "all missing":
        assert sorted(suite._get_checked_params()) == ["Beta", "Gamma"]
    assert any(logs[1].name in text for _t, text in suite.popups)


def test_saved_session_includes_math_channels_computed_again(suite, logs):
    suite._math_channels = {"Sum": "[Alpha] + [Beta]"}
    _open(suite, _session(logs, ("Sum",)))
    assert suite._get_checked_params() == ["Sum"]


def _add(suite, columns):
    n = len(next(iter(columns.values())))
    e = LogEntry(id="L", path="l.csv", name="l", color="#123456", elapsed=np.arange(float(n)), columns=dict(columns))
    suite._on_log_loaded("L", "l.csv", e)
    return e


def test_smoothing_window_longer_than_the_log(suite):
    y = np.arange(5.0)
    out = suite._moving_average(y, 11)
    assert out.shape == y.shape
    np.testing.assert_allclose(out, 2.0)


def test_smoothing_is_centred(suite):
    np.testing.assert_allclose(suite._moving_average(np.arange(7.0), 3), [0.5, 1, 2, 3, 4, 5, 5.5])


def test_a_formula_that_cannot_be_computed_is_reported(suite, monkeypatch):
    _add(suite, {"Alpha": np.arange(5.0)})
    answers = iter([("Bad", True), ("[Alpah] * 2", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: next(answers))
    suite._add_custom_math_channel()
    assert suite.popups and "Bad" in suite.popups[0][1]
    assert "Bad" not in suite._math_channels
