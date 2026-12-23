# Bytehound

Python desktop tool for framed serial data logging, decoding, TX command building, and live visualization. Driven entirely by user-editable CSV/Excel configuration — no hard-coded frame layouts.

**Key capabilities:** framed UART and Waveshare USB-CAN parsing · SLIP / HDLC / COBS byte-stuffing · live multi-grid oscilloscope plot · offline Analysis Suite with multi-run overlay · TX Commands and Parameter Editor · auto-reconnect with exponential backoff · config validator CLI · one-click installer.

## Requirements

- **Python:** 3.10 or 3.11 (`pyqtdarktheme` does not support 3.12). Releases are built with 3.11.
- **Platforms:** developed and tested on Windows 10/11. The core (decoder, protocol, serial worker, logging) is platform-portable; the title-bar theming and installer are Windows-specific.
- **Hardware:** any serial device matching a user-defined frame protocol. The MCU sketch in [`MCU_BMS_Simulator/`](firmware/MCU_BMS_Simulator/) is the reference fixture.

## Run

```powershell
pip install -r requirements.txt          # or requirements-release.txt for the exact release versions
python -m app.main
```

## Configuration

The app loads a single bundled Excel workbook by default. You can also load a directory of CSVs or an `.xlsx`/`.xlsm` workbook via the UI.

The bundled default config workbook is:

```text
app/resources/frame_config_template.xlsx
```

A config is split across several sheets / CSV files:

| Sheet / file | Purpose |
|---|---|
| `protocol`            | Wire framing: header, frame-id size, length size, CRC type, footer, parser type (`framed`, `waveshare_can_variable_length` or `waveshare_can_20_bytes`). |
| `frames`              | Frame ID → frame name + payload length. |
| `variables`           | One row per decoded signal: byte offset, length, type, scale, offset, unit, group. |
| `bitfields`           | Named bit positions inside a `uint*` signal. |
| `enums`               | Integer → label map for a signal. |
| `calc_groups`         | Aggregate stats (min/max/avg/sum/diff) over a `group`. |
| `tx_commands`         | Named outbound commands (frame ID + static payload or field list). |
| `tx_command_fields`   | One row per field in a TX command (name, type, scale, range). |
| `serial_defaults`     | Initial baud / parity / timeout. |
| `polling_schedule`    | Frame IDs to poll on a fixed interval (request-response devices). |
| `sequence_counters`   | Optional. Marks a rolling counter signal so frames lost before reaching the PC are detected and logged. |

Full schema reference: [instruction.md](Documentation/instruction.md) (`§3 Config Schema`) or the in-app help (`Help → View Documentation`).

### Device configurations (`configs/`)

Workbooks, CSV sets and DBC files that describe real devices are kept in
`configs/` at the repository root. The folder is **git-ignored**: device and
customer configurations are never committed and never packed into a release.
Keep your own copy there. The product's
built-in template (`app/resources/config_template`) and the test fixtures
(`tests/fixtures`) are tracked.

## Repository layout

| Path | Contents |
|---|---|
| `app/` | Application source (`decoder/`, `protocol/`, `serial_io/`, `serial_logging/`, `ui/`, `resources/`) |
| `tests/` | Automated test suite (`pytest`) and fixtures |
| `tools/` | Developer tools: HIL rigs (`hil/`), hardware smoke scripts (`smoke/`), probes, generators |
| `firmware/` | Device simulators: NUCLEO-G474RE, Arduino (`MCU_BMS_Simulator`, `MCU_BMS_SLIP`), S32K312 (needs NXP's `S32K312.h`, see its `description.txt`) |
| `Documentation/` | Specs, design notes, tracker (`Plane.md`), schema reference (`instruction.md`), validation plans |
| `scripts/` | Lint and performance helper scripts |
| `branding/` | Logos and icons |
| `configs/` | Local device configurations (git-ignored) |
| `build.py`, `Bytehound.spec`, `installer.iss` | Release build: PyInstaller, then Inno Setup |

## Test

```powershell
pip install -r requirements-dev.txt
pytest -q                 # full suite
pytest -q -m unit         # one level: unit | integration | system | acceptance
```

Every test carries exactly one level marker (assigned in [`conftest.py`](conftest.py)):

| Level | What it covers | Where |
|---|---|---|
| `unit` | One function or class in isolation | `tests/test_*.py` |
| `integration` | Modules together: real `MainWindow`, worker threads, loggers on disk, sockets | modules in `INTEGRATION_MODULES` |
| `system` | Complete app end-to-end against a simulated device over real wires | `tests/system/` |
| `acceptance` | `ProjectRequirement.md` requirements checked from the user's point of view | `tests/acceptance/` |

Manual hardware smoke scripts (not auto-collected) live in [`tools/smoke/`](tools/smoke/), e.g. [`smoke_headless.py`](tools/smoke/smoke_headless.py) and [`smoke_stress.py`](tools/smoke/smoke_stress.py); run them from the repository root (`python tools/smoke/smoke_headless.py --port COM7`). They require a connected device or the reference BMS simulator.

Tests that use real device configurations read them from the local `configs/` folder and are skipped when it is absent.

## Build

```powershell
pyinstaller Bytehound.spec
```

The Inno Setup script [`installer.iss`](installer.iss) packages `dist/Bytehound` into an offline installer.

## Logs & bug reports

The app writes a rotating log file:

- **Frozen build:** `%APPDATA%\Bytehound\logs\bytehound.log`
- **Dev run:** `logs/bytehound.log` next to the repo root

5 MB per file × 3 backups. Uncaught exceptions are captured to the same log via `sys.excepthook`.

When filing a bug at <https://github.com/P-Shreyas543/Bytehound/issues>, please include:

1. The `bytehound.log` excerpt around the time of the issue.
2. The config file (CSV directory or `.xlsx`) you were loading.
3. A short description of what you were doing (connecting, polling, running an Analysis Suite query, etc.).
4. App version (Help → About Bytehound) and OS version.

## In-app User Manual

Help → View Documentation opens [`app/resources/index.html`](app/resources/index.html) — a complete handbook covering configuration, UART frame definition, TX commands, logging, plotting, analysis suite, and troubleshooting.

## What's new in v1.2.0

| Feature | Details |
|---|---|
| Live Plot Graph Panel Selection | Signal cards feature vibrant checkmark feedback (`✓` in `#2563EB`) and target graph selector menus (`Graph Panel 1`, `Graph Panel 2`, `Add to New Graph Panel`). |
| Redesigned Configuration Wizard | 1-click Quick-Start presets (`🔋 16-Cell BMS Pack`, `⚡ Single-Cell BMS`, `📡 CAN/RS485 Telemetry Stream`), drop-down combobox delegates for `Data Type` & `Direction`, instant row deletion, and real-time on-wire packet diagram preview. |
| Group Calculation Column Binding | Single-instance calculation header placement per group cycle under final frame ID (e.g. `0x2F4` for `Cell Voltages`), resolving duplicate calculation columns in Excel/CSV exports. |
| Startup & Shutdown Audit | Suppressed popups on startup default config loading, non-blocking serial worker thread teardown, and clean temporary file crash recovery. |

## What's new in v1.1.2

| Feature | Details |
|---|---|
| TX Boolean Fields & Bit Packing | Outbound TX commands support `bool` / `boolean` data types automatically bit-packed into byte flags (up to 8 bits per byte). |
| Live Telemetry Readback Labels | Parameter Editor and TX Command fields render dynamic "Current: X" telemetry readback labels in real-time. |
| Merged RX/TX Frame Definitions | Config loader supports merged RX/TX frame definitions (`rxtx` or duplicate frame IDs across RX/TX rows). |
| CalcGroup Unit Inheritance | Group statistics inherit matching variable group units automatically when not explicitly defined. |
| Prefixless Calculations Logging | Logged calculation Excel headers are now prefixless (e.g. `Cell Voltages min (V)`) for clean reporting. |

## What's new in v1.1.0

| Feature | Details |
|---|---|
| Waveshare CAN Support | Adds full configuration and transmission compatibility with Waveshare USB-CAN Fixed 20-Byte mode. |
| Port Auto-Discovery | The connection dialog scans and updates available ports list automatically every 1.0 second. |
| Console Flush Optimization | Batches raw console appends at 60 Hz and bypasses signal history calculations when the plot is hidden. |
| Asynchronous Decoded Logging | Offloads signal processing, enum resolution, and workbook compiling entirely to the background logger thread, eliminating UI lag. |
| Stability Fixes | Fixed PySide disconnect warning and mocked dialog prompts in headless test suites to prevent freezes. |

## Privacy & Code Signing

Bytehound is offline-first and does not collect telemetry or transfer data over the network unless explicitly requested by the user — see [PRIVACY.md](PRIVACY.md) for the full Privacy & Code Signing Policy.

Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.

## Single-Cell Cycler

The Single-Cell BMS Cycler is no longer part of this repository. It is
maintained on the `cycler-standalone` branch (its own README, TRACKER,
build script and installer). `installer.iss` here builds the Bytehound
installer only.
