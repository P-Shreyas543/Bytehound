# Bytehound User Guide

Welcome to **Bytehound**! This tool is for developers, engineers, and test/debug users who need a configurable, reliable way to interface with serial devices. The application follows an industry-standard layout and provides features for dynamic data decoding, plotting, logging, and command transmission.

For the in-depth, illustrated handbook see **Help → View Documentation** inside the app (it opens `app/resources/index.html`).

## Table of Contents

1. [Getting Started](#getting-started)
2. [User Interface Overview](#user-interface-overview)
3. [Configuration Workflow](#configuration-workflow)
4. [Connecting to a Serial Device](#connecting-to-a-serial-device)
5. [Viewing and Visualizing Data](#viewing-and-visualizing-data)
6. [Logging](#logging)
7. [Transmitting Commands (TX)](#transmitting-commands-tx)
8. [Themes and Layout](#themes-and-layout)
9. [Build & Distribution](#build--distribution)
10. [Auto-Update Architecture](#auto-update-architecture)

---

## Getting Started

```bash
pip install -r requirements.txt
python -m app.main
```

---

## User Interface Overview

- **Menu Bar**: `File`, `Edit`, `View`, `Device`, `Tools`, `Help`.
- **Toolbar**: Port selector, Refresh, Baud, Connect.
- **Left Dock — Settings & Status**: serial line settings, decoder status, recent configs, group filter.
- **Center**: live decoded variables table with a search/filter input.
- **Right Dock — Analysis & Controls**: tabs for Live Plot, Bitfields, Enums, TX Commands.
- **Bottom Dock — Raw Console**: hex RX/TX log.

Any closed dock can be re-opened from the **View** menu. View → Reset Window Layout restores the default arrangement.

---

## Configuration Workflow

A core tenet: **no variables or frame structures are hard-coded**. Everything is driven by CSV files (or an `.xlsx` workbook).

### Exporting a Template
1. **File → Export Template** to save a `frame_config_template.xlsx`.

### Editing the Configuration

> **Note on `FrameConfig` vs `Variables`:**
> `FrameConfig` is the overall container representing the entire configuration. You **do not** need to fill a separate `FrameConfig` sheet alongside `Variables`. In modern configs, you only configure the sheets below.

#### Sheet Overview & Requirements:
- **`Protocol` (Required)** — Framing rules:
  - `profile_name`: Name for your protocol profile.
  - `parser_type` *(optional, default `framed`)*:
    - `framed`: Standard custom microcontroller / UART framing.
    - `waveshare_can_variable_length` (or `waveshare_can`, `variable_length`): Waveshare USB-CAN Variable-Length protocol (`0xAA ... 0x55`).
    - `waveshare_can_20_bytes` (or `fixed_20_bytes`): Waveshare USB-CAN Fixed 20-Byte protocol (`0xAA 0x55 ...`).
  - `header_hex`: Sync header bytes in hex (e.g. `AA55` or `0xAA 0x55`).
  - `frame_id_size`: Size of frame ID in bytes (e.g. `1`, `2`, or `4` for CAN).
  - `length_size`: Size of payload length field in bytes (`1` or `2`).
  - `crc_type`: CRC algorithm (`crc16_modbus`, `crc16_ccitt`, `crc32` or `none`).
  - `footer_hex` *(optional)*: Trailing footer bytes if applicable.
- **`Variables` / `FrameVariables` (Required for decoding)** — Payload byte layout per frame:
  - `id_or_address`: Frame ID in hex (e.g. `0x10`) or decimal.
  - `signal_name`: Variable name (e.g. `Battery_Voltage`, `Temperature`).
  - `start_byte`: Zero-indexed byte offset inside the payload (or left empty for auto-packing).
  - `data_type`: Type (`uint8`, `int8`, `uint16`, `int16`, `uint32`, `int32`, `float32`, `float64`, `boolean`).
  - `byte_order`: `little_endian` (`le`) or `big_endian` (`be`).
  - `scale` & `offset`: Multiplier and additive offset (Engineering value = `raw * scale + offset`).
  - `unit`: Display unit (e.g. `V`, `A`, `°C`, `RPM`).
  - `count` *(optional)*: Number of elements if this variable is an array.
  - `group` *(optional)*: Category tag for UI grouping and filtering.
- **`Frames` (Optional / Recommended)** — Frame metadata:
  - `frame_id`: Frame ID matching `id_or_address`.
  - `frame_name`: Human-readable name for the frame.
  - `length` *(optional)*: Expected payload length in bytes.
  - `direction` *(optional)*: `rx`, `tx`, or `rxtx`.
  *(Note: If the `Frames` sheet is omitted, frames are auto-created from the entries in `Variables`)*.
- **`Bitfields` (Optional)** — Per-bit names for variables with `data_type: bitfield`.
- **`Enums` (Optional)** — Value-to-label mappings for enumerated status variables.
- **`CalcGroups` (Optional)** — Group statistics (`min`, `max`, `diff`, `sum`, `avg`) over array variables.
- **`TxCommands` / `TxCommandFields` (Optional)** — Outbound command packets and editable parameter fields.
- **`SerialDefaults` (Optional)** — Default connection parameters (`baud_rate`, `parity`, `stop_bits`, `data_bits`).

### Importing a Configuration
1. **File → Import Config**.
2. Select your config **workbook** (`.xlsx`/`.xlsm`), or select **any** `.csv` inside a config folder (the app will load that folder).
3. Verify in **Decoder Status** on the left.

Recently used configs are stored and accessible via the dropdown in the Decoder Status box.

---

## Connecting to a Serial Device

1. Plug in the device.
2. Choose your **COM port** (the list auto-refreshes when ports are plugged/unplugged) and **Baud**.
3. (Optional) Adjust Data bits / Stop bits / Parity / Timeout in the left panel.
4. Click **Connect**.

Data flows into the raw console and live table.

**Capture in a separate process** in the Connect dialog is an experimental option that reads the serial port in a background process. It is off by default; leave it off unless asked to try it.

---

## Viewing and Visualizing Data

### Live Table
Updates in real time. Array variables expand into per-index rows. Use the search box and the **Variable Groups** filter to narrow down. Toggle **Show calculated values** to include CalcGroup statistics.

### Live Plot
- Tick variables in the **Select Variables to Plot** list (clicking a row toggles the checkbox).
- Choose a rolling time **Window**.
- **⏸ Pause / ▶ Live** (Space) freezes or resumes the rolling view; clicking ▶ Live also re-fits the Y axis and snaps X back to `0 → now`.
- **Export** writes the visible series to CSV.
- **Tools → Plot Settings → Plot history memory** sets how much memory the plot history may use, shared by all signals (default 512 MB). When it is full the oldest plot points are dropped; logs are not affected.

### Bitfields & Enums
Tabs showing live ON/OFF state per named bit and the active enum label per variable.

---

## Logging

Logging is built for long tests — hours, days or months. Each recording is a **session folder** split into segments, so files stay a manageable size and Excel can open every one of them.

### Recording
1. **Device → Start Logging** and name the session. A folder with that name is created (default: `~/Documents/Bytehound/session_<date>_<time>`).
2. **Device → Stop Logging** to finish. Data is written continuously; nothing waits for Stop.

### What a session folder contains

| File | Contents |
|---|---|
| `seg_0001_event.csv` / `.xlsx` | Decoded signals, one row per received cycle, with `time_utc` and `time_local` |
| `seg_0001_fixed.csv` / `.xlsx` | Fixed-step log (if enabled): one row every step, exactly |
| `seg_0001.bhraw` | Lossless capture of every byte sent and received |
| `seg_0001_rejected.csv` | Frames that failed the CRC / framing check, with the reason (only if any) |
| `session.json` | Summary: settings, configuration fingerprint, every segment with row counts, sizes and checksums, disconnect gaps, disk warnings |
| `config/` | Copy of the configuration used for the recording |

A new segment starts every hour (configurable) and before any file reaches 1,000,000 rows. Finished segments are converted to `.xlsx` in the background.

### Fixed-step logging
Enable it in **Tools → Logging Settings**. Each row is stamped exactly every step (for example 0.1 s or 1 s) regardless of when the BMS sends each frame, and holds the newest value of every signal at that instant plus its age in milliseconds. A value older than *N* steps counts as stale; you can keep it or leave the cell blank. Rows are written even when no data arrives, so the time grid is always complete.

### Long tests: disconnects, crashes and disk space
- **Disconnects:** with *Auto-reconnect* on, logging does not stop when the device drops. The gap is recorded in `session.json`, Auto-Fetch is resumed with the same settings, and a new segment starts when the device is back.
- **Crash or power loss:** on the next start, unfinished sessions are completed automatically; everything written up to the moment of the crash is kept.
- **Disk space:** a warning is shown below 10 GB free, and logging stops cleanly below 2 GB (both configurable). Data is never deleted automatically.
- **Nothing lost silently:** if the PC was too busy to write every decoded frame, you are offered a rebuild from the raw capture when you stop logging. Discarded bytes and serial driver errors are shown in the status bar.

### Rebuilding a decoded log
To re-decode a recording (for example with a corrected configuration), load the configuration and use **Tools → Rebuild Decoded Log**, then pick a `.bhraw` file.

The 📂 button next to the logging status opens the log folder.

### Analysing long sessions
Open the whole session in the **Analysis Suite** (*Tools → Analysis Suite → File → Open Logging Session…*, or pick the folder's `session.json`). Any length opens in seconds:

- **Zoomed out**, each curve shows the minimum and maximum of every time bucket, so spikes are never hidden. **Zoom in** and full-resolution data is loaded automatically for the visible range.
- **Statistics** for the visible range use all recorded samples: min, max, mean, standard deviation and sample count are exact for any range. For very long ranges the median and percentiles are estimated and marked **≈**.
- **Cursors** always read the recorded value at that instant.
- **Export** writes every recorded row of the visible range (CSV, optionally also Excel, split into sheets of 1,000,000 rows).
- Disconnects appear as gaps in the curves.

Single segment files (`seg_0001_event.csv`, `.xlsx`) can also be opened on their own with *File → Load Logs*. The Analysis Suite also supports overlaying multiple runs and smoothing; math channels are not yet available for whole sessions.

---

## Transmitting Commands (TX)

If your config defines `TxCommands`:
1. Open the **TX Commands** tab.
2. Pick a command. Editable numeric fields, boolean flag toggles, and live telemetry readbacks (`Current: X`) appear next to field inputs.
3. Enter physical values or boolean states — the app validates bounds (`min_value`, `max_value`) and packs them into raw bytes (with sequential boolean flags bit-packed into byte flags).
4. **Build** previews the framed packet (header + frame_id + length + payload + CRC) with interactive field tooltips in the byte visualizer.
5. **Send** transmits over the active serial port.

---

## Themes and Layout

- **View → Theme**: Dark, Light, or System (auto). Choice persists across sessions.
- **View → Toolbar / Settings & Status / Analysis & Controls / Raw Console**: toggle docks/toolbar.
- **View → Reset Window Layout**: restore the default arrangement.
- Window geometry and dock layout are saved automatically on close.

---

## Build & Distribution

### Requirements
1. Python 3.11 and `pip install -r requirements-release.txt` (the exact versions a release is tested with)
2. [Inno Setup](https://jrsoftware.org/isinfo.php).

### PyInstaller
```bash
python build.py
```
This builds `dist/Bytehound`, the licence files, the installer and the portable zip.

### Inno Setup
`build.py` runs Inno Setup 6 when it is installed. The offline installer is produced in `installer_output/`. The default install location is `Program Files\Bytehound`.

---

## Auto-Update Architecture

The app contains an embedded auto-updater (`app/ui/updater.py`).

1. **Help → Check for Updates** reads `version.json` and fetches the remote manifest URL.
2. The versions are compared (PEP 440 rules).
3. If a newer version exists, the user is prompted to download and install.
4. The installer's SHA-256 is checked, the app closes (it asks first if a recording is running), the installer runs silently, and the new version starts.

To publish a new version:

1. Bump `version`, `build_date`, `installer_url` and `release_notes` in `version.json`, merge to `master`, and wait for the "Test & build" workflow to pass.
2. Push the tag `v<version>`. The "Release" workflow tests and builds again and creates a **draft** GitHub release with the installer, the zip, `SHA256SUMS.txt` and the finished `version.json`.
3. Install the draft's installer on a clean Windows PC and try it with a real device.
4. Publish the draft, then host the installer and that `version.json` at the URLs in `version.json`. Upload the installer first: running copies offer the update as soon as they see the new manifest.

## Single-Cell BMS Cycler Deployment Note

For the dedicated single-cell cycler workflow, use the `single_cell_cycler` application and its Windows installer. Configure the actual BMS serial number in **Webhook → BMS Serial / ID** so remote alerts identify the correct unit. The current protocol does not transmit that identifier directly; if the field is blank, alerts use the USB adapter serial number or COM port as a connection fallback.

The cycler is designed for long runs with automatic serial reconnect, webhook retry, asynchronous rotating CSV logs, and logs stored in a writable per-user directory in frozen builds. Perform a real-device soak test before unattended production operation.
