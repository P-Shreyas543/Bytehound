"""Analysis Suite with a logging session (Plane.md Part B), end to end:
open → plot overview → zoom to full resolution → exact stats → cursor value
→ full-resolution export."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.decoder.config_loader import load_config
from app.decoder.frame_decoder import decode_frame
from app.serial_logging.session import SessionLog, SessionSettings

TEMPLATE = Path(__file__).resolve().parents[1] / "app" / "resources" / "config_template"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def session_folder(tmp_path_factory):
    config = load_config(TEMPLATE)
    folder = tmp_path_factory.mktemp("as") / "bench_session"
    clk = {"wall": 1_800_000_000.0, "perf": 50.0}

    class Raw:
        def start(self, path, meta):
            path.write_bytes(b"")

        def stop(self):
            return None

    s = SessionLog(folder, config, SessionSettings(segment_seconds=600), raw_capture=Raw(),
                   clock=lambda: clk["wall"], perf=lambda: clk["perf"], disk_free=lambda p: 1 << 40)
    s.start()
    # 3 hours at 10 Hz cycles = 108k rows over 18 segments: overview must use
    # summaries, a 2-minute zoom must be full resolution.
    for i in range(108_000):
        for fid, f in config.frames.items():
            payload = bytes(((i // 7 + k * 31 + fid) & 0xFF) for k in range(f.payload_length))
            s.log_frame(decode_frame(config, fid, payload, {}), clk["perf"])
        clk["wall"] += 0.1
        clk["perf"] += 0.1
        if i % 10 == 0:
            s.tick()
            seg = s._segment
            while seg is not None and seg.event is not None and seg.event.pending_rows() > 20_000:
                time.sleep(0.01)
    s.stop()
    assert s.await_finished(300)
    return folder


def _pump(app, seconds, until=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until and until():
            return True
        time.sleep(0.01)
    return until is None


def test_session_in_analysis_suite(qapp, session_folder, tmp_path, monkeypatch):
    from app.serial_logging import session_analysis as sa
    from app.ui import analysis_suite as asu

    monkeypatch.setattr(asu.AnalysisSuiteWindow, "_popup_warning", lambda self, *a, **k: None)
    # Scale the full-resolution threshold to this 3-hour test session (the
    # real one is 400k rows): the overview must use summaries, a 2-minute
    # zoom must be full resolution.
    monkeypatch.setattr(sa, "FULL_RES_LIMIT", 20_000)
    win = asu.AnalysisSuiteWindow()
    try:
        win._open_logging_session(str(session_folder))
        assert _pump(qapp, 60, until=lambda: len(win._logs) == 1)
        entry = next(iter(win._logs.values()))
        assert entry.is_session and entry.start_timestamp == pytest.approx(1_800_000_000.0)
        param = next(p for p in entry.available_params() if p.startswith("0x1000."))

        tree = win._param_tree
        item = next(tree.topLevelItem(i) for i in range(tree.topLevelItemCount())
                    if tree.topLevelItem(i).text(0) == param)
        item.setCheckState(0, Qt.Checked)
        assert _pump(qapp, 30, until=lambda: entry.id in win._curves and param in win._curves[entry.id])
        assert entry.view.level != 0                       # 3 h overview: min/max summary

        # Zoom to two minutes → full resolution arrives in the background.
        pw = win._plot_widgets[0]
        pw.setXRange(3600.0, 3720.0, padding=0)
        assert _pump(qapp, 30, until=lambda: entry.view.level == 0)
        x, y = win._curves[entry.id][param].getData()
        assert np.nanmin(x) <= 3600.0 and np.nanmax(x) >= 3720.0

        # Stats of the visible range are exact (match brute force on the CSVs).
        src = entry.source
        frames = []
        for seg in src.segments:
            df = pd.read_csv(seg.csv, usecols=["time_utc", param])
            t = (pd.to_datetime(df["time_utc"], utc=True, format="ISO8601").astype("int64") / 1e9
                 - src.start_epoch).to_numpy()
            frames.append((t, pd.to_numeric(df[param], errors="coerce").to_numpy(dtype=float)))
        t = np.concatenate([a for a, _ in frames])
        v = np.concatenate([b for _, b in frames])
        rows = win._visible_curve_rows()
        row = next(r for r in rows if r["param"] == param)
        x0, x1 = row["x_range"]
        st = row["stats_fn"](x0, x1)
        sel = (t >= x0) & (t <= x1) & ~np.isnan(v)
        assert st["n"] == int(sel.sum())
        assert st["mean"] == pytest.approx(v[sel].mean())
        assert st["median"] == pytest.approx(np.median(v[sel])) and not st["approx"]

        # Whole-session stats: exact min/max/mean/n via summaries.
        monkeypatch.setattr(sa, "FULL_RES_LIMIT", 1000)
        full = entry.range_stats(param, 0.0, src.duration)
        ok = ~np.isnan(v)
        assert full["n"] == int(ok.sum()) and not full["approx"]
        assert full["median"] == pytest.approx(np.median(v[ok]))
        assert full["min"] == pytest.approx(v[ok].min()) and full["max"] == pytest.approx(v[ok].max())
        assert full["mean"] == pytest.approx(v[ok].mean(), rel=1e-12)

        # Cursor / hover values are full resolution, not envelope points.
        q = 3650.05
        expect = float(np.interp(q, t[ok], v[ok]))
        assert entry.value_at(param, q) == pytest.approx(expect)

        # Export the visible range at full resolution.
        out = tmp_path / "zoom.csv"
        n = entry.source.export_range([param], x0, x1, out)
        assert n == int(((t >= x0) & (t <= x1)).sum())
    finally:
        win.close()
        _pump(qapp, 0.2)


def test_checking_parameters_quickly_keeps_the_full_range(qapp):
    """Checking several parameters before the first plot was fitted used to
    "restore" pyqtgraph's default 0–1 range and pin every plot to it."""
    from app.ui import analysis_suite as asu
    from app.ui.log_io import LogEntry

    win = asu.AnalysisSuiteWindow()
    win.resize(1200, 800)
    win.show()
    try:
        x = np.linspace(0.0, 1000.0, 5001)
        entry = LogEntry(id="L1", path="mem.csv", name="mem", elapsed=x,
                         columns={"A (V)": np.sin(x), "B (V)": np.cos(x), "C (A)": x * 0.01})
        win._on_log_loaded("L1", "mem.csv", entry)
        tree = win._param_tree
        for i in range(tree.topLevelItemCount()):
            tree.topLevelItem(i).setCheckState(0, Qt.Checked)   # no event processing in between
        _pump(qapp, 1.0)
        lo, hi = win._plot_widgets[0].getPlotItem().vb.viewRange()[0]
        assert lo <= 1.0 and hi >= 999.0
    finally:
        win.close()
        _pump(qapp, 0.2)


def test_session_math_channels_use_full_resolution(qapp, session_folder, monkeypatch):
    """Math channels on a session are computed from the full-resolution data
    of the view; zoomed out (envelope) they are gaps, never envelope math."""
    from app.serial_logging import session_analysis as sa
    from app.serial_logging.session_analysis import SessionSource
    from app.ui.log_io import SessionEntry

    monkeypatch.setattr(sa, "FULL_RES_LIMIT", 20_000)
    src = SessionSource(session_folder)
    src.ensure_summary()
    entry = SessionEntry(src, id="S", path="p", name="s", color="#fff")
    a, b = [p for p in entry.available_params() if p.startswith("0x1000.")][:2]
    entry.set_math_channels({"Sum": f"[{a}] + [{b}]"})
    assert "Sum" in entry.columns

    entry.apply(entry.load(["Sum"], 3600.0, 3720.0, 0))
    np.testing.assert_allclose(entry.columns["Sum"], entry.view.y[a] + entry.view.y[b], equal_nan=True)
    q = 3650.0
    assert entry.value_at("Sum", q) == pytest.approx(src.value_at(a, q) + src.value_at(b, q), rel=1e-9)

    entry.apply(entry.load(["Sum"], 0.0, src.duration, 600))
    assert np.all(np.isnan(entry.columns["Sum"]))      # no maths on an envelope


def test_offset_change_keeps_smoothing(qapp):
    """Updating curves (offset change, session zoom) used to set raw data and
    silently drop the subplot's smoothing / normalising."""
    from app.ui import analysis_suite as asu
    from app.ui.log_io import LogEntry

    win = asu.AnalysisSuiteWindow()
    win.resize(1200, 800)
    win.show()
    try:
        x = np.linspace(0.0, 100.0, 2001)
        rng = np.random.default_rng(0)
        y = np.sin(x) + rng.normal(0, 0.5, x.size)
        entry = LogEntry(id="L1", path="mem.csv", name="mem", elapsed=x, columns={"A (V)": y})
        win._on_log_loaded("L1", "mem.csv", entry)
        tree = win._param_tree
        tree.topLevelItem(0).setCheckState(0, Qt.Checked)
        _pump(qapp, 0.5)
        group = win._plot_groups[0]
        win._smoothed_subplots.add(frozenset(group))
        win._smoothing_window = 25
        win._rebuild_plots()
        _pump(qapp, 0.3)
        smoothed = win._curves["L1"]["A (V)"].getData()[1].copy()
        entry.time_offset = 5.0
        win._update_curves_for_log("L1")
        after = win._curves["L1"]["A (V)"].getData()[1]
        np.testing.assert_allclose(after, smoothed)          # still smoothed
        assert np.std(np.diff(after)) < np.std(np.diff(y))   # i.e. not the raw noisy data
    finally:
        win.close()
        _pump(qapp, 0.2)


def _open_with_first_param(win, qapp, folder):
    win._open_logging_session(str(folder))
    assert _pump(qapp, 60, until=lambda: len(win._logs) == 1)
    entry = next(iter(win._logs.values()))
    param = next(p for p in entry.available_params() if p.startswith("0x1000."))
    tree = win._param_tree
    next(tree.topLevelItem(i) for i in range(tree.topLevelItemCount())
         if tree.topLevelItem(i).text(0) == param).setCheckState(0, Qt.Checked)
    assert _pump(qapp, 30, until=lambda: param in win._curves.get(entry.id, {}))
    return entry, param


def test_export_csv_of_a_session_writes_the_recorded_rows(qapp, session_folder, tmp_path, monkeypatch):
    """File > Export CSV while zoomed out: the plot shows a min/max envelope,
    the file must hold every recorded row."""
    from app.serial_logging import session_analysis as sa
    from app.ui import analysis_suite as asu
    out = tmp_path / "view.csv"
    monkeypatch.setattr(sa, "FULL_RES_LIMIT", 20_000)
    monkeypatch.setattr(asu.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), "CSV Files (*.csv)"))
    monkeypatch.setattr(asu.QInputDialog, "getInt", lambda *a, **k: (1, True))
    win = asu.AnalysisSuiteWindow()
    try:
        entry, param = _open_with_first_param(win, qapp, session_folder)
        assert entry.view.level != 0
        x0, x1 = win._visible_curve_rows()[0]["x_range"]
        win._export_visible_csv()
        assert _pump(qapp, 90, until=lambda: getattr(win, "_session_export_thread", None) is None and out.exists())
        expected = sum(int(((t >= x0) & (t <= x1)).sum())
                       for t in (entry.source._array(s, "t") for s in entry.source.segments))
        assert len(pd.read_csv(out)) == expected
    finally:
        win.close()
        _pump(qapp, 0.2)


def test_cancelled_session_export_leaves_no_partial_file(qapp, session_folder, tmp_path):
    from app.ui.analysis_suite import SessionExportThread
    from app.serial_logging.session_analysis import SessionSource
    from types import SimpleNamespace
    src = SessionSource(session_folder)
    src.ensure_caches()
    out = tmp_path / "part.csv"
    thread = SessionExportThread([(SimpleNamespace(source=src), src.signals()[:1], 0.0, src.duration, str(out))], False)
    done = []
    thread.sigFinished.connect(lambda *a: done.append(a))
    thread.isInterruptionRequested = lambda: out.exists()      # cancelled while writing
    thread.run()
    assert done == []
    assert not out.exists()


def test_xy_plot_of_a_zoomed_out_session_uses_real_rows(qapp, session_folder, monkeypatch):
    """Zoomed out, the arrays hold min and max per time bucket. Plotting
    min(x) against min(y) shows pairs that never happened: two signals that
    move in opposite directions looked correlated."""
    from app.serial_logging import session_analysis as sa
    from app.serial_logging.session_analysis import SessionSource
    from app.ui.log_io import SessionEntry
    from app.ui.xy_plot import XYPlotWindow

    monkeypatch.setattr(sa, "FULL_RES_LIMIT", 20_000)
    src = SessionSource(session_folder)
    src.ensure_caches()
    entry = SessionEntry(src, id="S", path="s", name="s", color="#123456")
    a = next(p for p in entry.available_params() if p.startswith("0x1000."))
    entry.set_math_channels({"negative": f"-[{a}]"})
    entry.ensure([a])
    assert entry.view.level != 0
    win = XYPlotWindow({"S": entry})
    try:
        win._x_combo.setCurrentText(a)
        win._y_combo.setCurrentText("negative")
        x, y = win._curves[0].getData()
        assert x.size > 1000
        np.testing.assert_allclose(y, -x)
    finally:
        win.close()


def test_xy_regression_with_unusable_data_does_not_raise(qapp):
    from app.ui.log_io import LogEntry
    from app.ui.xy_plot import XYPlotWindow
    x = np.arange(5.0)
    for col in (np.full(5, 3.0), np.array([1.0, np.inf, 2.0, np.nan, 3.0])):
        win = XYPlotWindow({"L": LogEntry(id="L", name="L", elapsed=x, columns={"A": col, "B": x})})
        win._regress_cb.setChecked(True)
        win._show_max_cb.setChecked(True)
        win._do_plot()
        win.close()


@pytest.mark.parametrize("value,text", [(3312.0, "3312"), (3.3127, "3.3127"), (52.375, "52.375"), (0.0, "0"),
                                        (float("nan"), "—"), (1234567.0, "1.23457e+06")])
def test_statistics_and_cursors_show_enough_digits(value, text):
    """3 digits turned a 3312 mV cell into "3.31e+03"."""
    from app.ui.analysis_widgets import CursorReadoutPanel, StatisticsPanel
    assert StatisticsPanel._fmt(value) == text
    assert CursorReadoutPanel._fmt_val(value) == text
