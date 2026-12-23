# Bytehound Privacy & Code Signing Policy

_Last updated: 2026-12-18_

## Privacy Statement

> **This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.**

Bytehound is an offline-first desktop telemetry and logging application. It contains **no analytics, no usage tracking, no advertising SDKs, and no automatic background network requests**.

### Local Data Storage

All telemetry recordings, raw captures (`.bhraw`), decoded logs (`.csv` / `.xlsx`), session manifests (`session.json`), configuration files, application logs (`bytehound.log`), and user preferences (`QSettings` / Windows Registry) are stored exclusively on the user's local machine.

### User-Initiated Network Features (Opt-In Only)

Bytehound contacts external or networked endpoints **only** when explicitly initiated by the user:

1. **Device Connections (TCP / UDP):** Connects solely to the host/IP and port manually entered by the user in the Connection dialog.
2. **Check for Updates (`Help → Check for Updates`):** Runs only when clicked by the user (never automatically at startup). Sends a standard HTTPS `GET` request to fetch `version.json` from `https://bytehound.shreyasp182002.workers.dev/version.json`. No telemetry, hardware IDs, or personal data are sent. If a newer version is available, the installer is downloaded only after explicit user confirmation and verified against its published SHA-256 hash before launching.
3. **Report Issue (`Help → Report Issue…`):** Runs only when the user explicitly fills out and submits the report form.
   - The dialog notifies the user that submitted reports create **public GitHub issues** at `https://github.com/P-Shreyas543/Bytehound/issues` via `https://bytehound.shreyasp182002.workers.dev/report_issue` over HTTPS.
   - Included diagnostics are limited to app version, OS/Python/Qt version, connection type/counters, logging settings, and recent `bytehound.log` lines, with the local Windows user folder name redacted.
   - The active configuration file is attached **only** if the user explicitly checks the attachment box.
4. **External Links (`Help → About Bytehound`):** Opens the project homepage, license, or GitHub repository in the system web browser only when clicked by the user.

### Third-Party Components

Bytehound bundles open-source Python libraries (including PySide6/Qt, PyQtGraph, NumPy, Pandas, openpyxl, pyserial, QtAwesome, and PyQtDarkTheme) solely for local UI rendering, protocol decoding, serial/socket I/O, and file export. None of these components are configured to transmit telemetry.

---

## Code Signing Policy

- **Signing Service:** Free code signing for official Windows release binaries (`Bytehound.exe` and `Bytehound_Setup_*.exe`) is provided by [SignPath.io](https://signpath.io/), using certificates issued by the [SignPath Foundation](https://signpath.org/).
- **Build Provenance:** Signed release binaries are built exclusively from this public source repository (`https://github.com/P-Shreyas543/Bytehound`) via automated, transparent GitHub Actions workflows — never signed from unverified local developer builds.
- **Team Roles & Access Control:**
  - **Maintainer / Author & Approver:** Shreyas P (`@P-Shreyas543`)
  - All accounts with commit, review, or signing approval privileges enforce Multi-Factor Authentication (MFA) on both GitHub and SignPath.

## Contact

For privacy or security questions, open an issue at https://github.com/P-Shreyas543/Bytehound/issues or contact the maintainer via https://github.com/P-Shreyas543.
