# Bytehound 1.2.6 — release notes

Changes since **v1.2.5** (2026-10-23), branch `production-hardening`.

---

## What's new in v1.2.6

### Protocol & parser reliability
- **Waveshare 20-byte CAN strict framing:** Removed the unsafe 19-byte dropped-byte heuristic and enforced strict 20-byte Waveshare header/ID/DLC/reserved/checksum validation with clean `AA 55` resync. Prevents UART overruns from shifting payload bytes into bogus spikes (e.g. multi-kilovolt false readings) and logs best-effort CAN/frame IDs in `seg_NNNN_rejected.csv`.
- **Modbus cleanup:** Removed leftover `_await_modbus_response` dead code and stale Modbus RTU documentation references.

### Logging, integrity & GUI responsiveness
- **Exact segment integrity counters:** Sampled directly from the active serial worker at segment open, rotation, and stop, and reset cleanly across auto-reconnects (eliminates negative byte-delta artifacts after worker replacement).
- **Non-blocking 60 s session heartbeat:** Moved disk-space check and periodic manifest heartbeat outside the segment lock with non-blocking atomic replace (`sync=False`, while segment open/close/stop/recovery remain `sync=True`), eliminating a ~250 ms GUI-thread `os.fsync()` stall verified on live hardware.
- **Rate-limited driver-error logging:** Serial driver error notices update the status-bar warning badge immediately while rate-limiting Activity Log / `log.txt` messages to at most 1 per 10 s (`+N since last notice`), preventing log flooding on noisy links.
- **Cleaner CSV & workbook output:** Tightened CSV float formatting from `.15g` to `.12g` (removes CalcGroup diff noise like `0.399999999999999`) and explicitly closed openpyxl write-only sheet generators.

### Security & Analysis Suite
- **Safe AST math evaluator:** Replaced `eval()` in Analysis Suite math channels with `compile_math_expression` (closes Bandit B307 while keeping full arithmetic and math-function support).

### Hardware-in-the-loop (HIL) & User Manual
- **STM32G474RE NUCLEO simulator v1.2.0:** Added `PARTIAL_TEST`, `WS_TEST`, and `WS_STATS` commands plus `partial_frames` and `waveshare_20byte_hil` HIL tests.
- **User Manual (`app/resources/index.html`):** Added dedicated **Merging Sessions** documentation (interactive `Tools → Merge Session…`, automatic merge on stop, workbook layout/edge cases, and `tools/merge_session.py` CLI), updated Logging Settings, Waveshare 20-byte framing, data integrity, and verified KPIs/limits.

### Verified for v1.2.6
- Full pytest suite (1,001 tests, 0 unraisable warnings), `ruff check` (0 errors), `bandit -r app -ll` (0 High), `pip-audit` (0 vulnerabilities), and `tools/check_doc_anchors.py` (0 dead anchors).
- Live STM32G474RE NUCLEO (`COM8`) HIL run (18/19 PASS; `reader_pause` measured real `usbser.sys` + ST-LINK V3 ~16 KB buffer with 100% F12 gap detection) and GUI latency probe at 3,250 fps (baseline p99 3.14 / 4.75 ms, 0 ticks > 50 ms).
- Frozen `Bytehound.exe` smoke tests (`--selftest-finish`, `--selftest-capture`, `--selftest-merge`, `--validate`, clean GUI exit, forced-kill cleanup).

---

## Previous release: Bytehound 1.2.5 (changes since v1.2.3)

---

## Full notes (GitHub release page)

### Long-duration logging — record for days or months

- **Sessions instead of one growing file.** Each recording is a session
  folder: a new segment every hour (configurable), so every workbook stays
  well inside Excel's limits. `session.json` records every segment, gap,
  event and integrity counter.
- **Logging survives unplugs and reconnects.** With Auto-Reconnect on, an
  unplug is recorded as a gap and the same session continues in a new
  segment.
- **Fixed-step log** (optional): one row exactly every step (e.g. 1 s) with
  the newest value of each signal and its age — independent of how busy the
  PC is.
- **Lossless raw capture** of every received byte (`.bhraw`); *Tools →
  Rebuild Decoded Log* regenerates any decoded log from it.
- **Crash-safe.** Logs are written as data arrives; after a crash or power
  cut the next start recovers the session.
- **`log.txt` in every session folder:** the application log of that
  recording (version, configuration, connection, every event), so a zipped
  session explains itself when shared.
- **Log CSVs open cleanly in Excel:** units such as °C display correctly
  and values are written without binary noise (25.9, not
  25.900000000000002).
- **New: Tools → Merge Session…** joins a session's hourly files into one
  workbook, or one workbook per day, for analysis. Runs in the background
  with progress and Cancel.
- Segment workbooks are compiled in a separate background process, so the
  window stays responsive while logging.

### Data integrity — know when something was lost

- Every received byte is accounted for: noise, broken frames and buffer
  overflow are counted (**Discarded**), serial driver errors are shown
  (**Driver errors**), frames with a bad CRC are kept in a rejected-frames
  file.
- **Sequence counters** (new optional *SequenceCounters* sheet): if your
  device sends a rolling counter, Bytehound detects frames lost *before*
  they reached the PC and reports them.
- Fixed several cases where received data could be lost silently (serial
  parser, TCP connections closing, write failures that were not reported).

### Configuration

- **Import preview:** loading a configuration shows errors, warnings and
  exactly what changes (signals added / removed / modified) before you
  activate it. A failed or cancelled import never changes the active one.
- **Restore Previous Configuration…** (File menu): the last 20 activated
  configurations can be brought back.
- **Activating a configuration while connected now takes effect
  immediately** (the app reconnects with it; previously the old decoding
  continued until a manual reconnect). While logging, the session continues
  in a new segment with the new configuration.
- **Validation warnings** for likely mistakes (signal beyond the frame's
  payload length, zero scale, min > max, bitfield bit beyond the signal).
- **Configuration fingerprint** recorded in every session and workbook, so
  each recording proves which configuration decoded it.
- **ValueRules sheet** (new, optional) and a per-signal **clamp_negative**
  column. Fixes: the decoder used to override signals named
  `Drive_Mode` / `Key_Switch` in frame 0x101 of *every* configuration; it
  now does so only for configurations written for it (Ather workbooks decode
  exactly as before).
- Configuration Editor saves are now crash-safe, and JSON configurations
  keep every sheet, column and value of the original exactly.

### Experiment configuration (new optional sheets)

- **Derived sheet:** values computed live from other signals — e.g.
  Power = `[CellVoltage] * [CellCurrent]` — and running totals such as
  **Ah** and **Wh**. They appear in the table, plot, logs and Analysis
  Suite. Formulas are arithmetic only (no code can run from a
  configuration); totals restart with each session and skip gaps.
- **Logging sheet:** the configuration says how its experiment is recorded
  (segment length, fixed step, stale rule) and can **merge the session
  automatically when logging stops** — event log, fixed-step log or both,
  into one workbook or one per day. Also in Logging Settings.
- **Expected frame rate** (Frames `expected_period_ms`): the Activity Log
  says once when a frame stops or slows down and once when it is back; the
  live plot marks its signals stale after 3 periods.

### Live plot

- Gaps (unplug, silent device) are shown as breaks in the line instead of a
  straight line across them.
- On/off, enum and bitfield signals are drawn as steps.
- A panel no longer draws a third unit against the wrong axis.
- A signal that stops arriving is drawn dashed with "(no data for N s)" in
  the legend; periods with a lost connection are shaded.

### Analysis Suite

- Opens months-long logging sessions quickly; exact statistics for any
  range; math channels on sessions.
- Loading shows progress (file, rows read) with Cancel; a workbook with a
  CSV beside it is loaded from the CSV (~100x faster); workbooks keep
  clock time.

### Installing on Windows

The installer is not code-signed yet, so Windows may show **"Windows
protected your PC"**. Click **More info → Run anyway** (or right-click the
installer → Properties → tick **Unblock** → OK, then run it). To check the
file, compare `Get-FileHash Bytehound_Setup_1.2.5.exe` (PowerShell) with
`sha256` in `version.json`.

### Reliability and security

- Update and issue-report links must use HTTPS; downloaded installers are
  re-verified before they run.
- **Report Issue** says clearly that reports are public GitHub issues; the
  loaded configuration is attached only when you tick it (before, it was
  always attached), the whole settings store is no longer sent, your user
  folder name is hidden, and reports now include the app version.
- Test-only packages are no longer bundled in the application.
- Portable (zip) copies show the correct version and no longer offer every
  release as an update.

### Verified

- 65-hour run on a real BMS (1.2.4 soak build) (RS485, 115,200 baud): 4.23 million frames,
  zero errors, every hourly segment closed and complete.
- The new configuration sheets on the real single-cell rig (charge /
  discharge run: Ah and Wh match current × time; automatic merge at stop).
- Automated test suite: 992 tests passing.

### Known limitations

- With many signals plotted at very high frame rates (thousands of frames
  per second) the live plot can make the window lag; data and logs are not
  affected. A fix is in progress.
- TCP/UDP connections are IPv4 only.
- The manual no longer mentions Modbus RTU: Bytehound reads framed serial
  protocols and Waveshare USB-CAN adapters (`crc16_modbus` is only the name
  of a CRC algorithm).
- Logs from v1.2.3 have elapsed time only; this version adds date and time
  to every row.

---

## Short notes (for `version.json` → shown by the in-app updater)

```
Production hardening, Waveshare CAN framing reliability, non-blocking session heartbeats, and updated manual.

- Waveshare 20-byte CAN parser: strict 20-byte frame validation and clean AA 55 resync prevent UART overruns from corrupting decoded values; rejected.csv records best-effort frame/CAN IDs
- Session integrity & GUI responsiveness: exact per-segment integrity counters, clean reset across auto-reconnects, and non-blocking 60 s heartbeats (eliminated ~250 ms GUI-thread fsync stalls)
- Activity Log & log.txt: serial driver error notices rate-limited (1 per 10 s with +N count) while updating the status-bar warning badge immediately
- Analysis Suite: math channels now use a safe AST evaluator; CSV floats formatted to 12 significant digits; openpyxl generators closed cleanly
- STM32G474RE NUCLEO HIL firmware v1.2.0 with partial-frame and Waveshare 20-byte hardware tests
- User Manual updated with full Merge Session documentation (interactive, auto-merge on stop, and CLI)
```

---

## Before publishing

1. `python build.py --release` from a committed tree (updates `sha256` in `version.json` and builds the installer).
2. Owner hands-on check of the installer on this PC or another one.
3. Push, merge `production-hardening` → `master`, tag `v1.2.6`, upload
   installer + zip + `version.json`.
