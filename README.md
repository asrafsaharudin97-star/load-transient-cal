# Load Transient Calibration Station — v6 (Python)

Minimalist 5-tab Python calibration & verification suite for the **Load Change Transient** station (**HP 3499A SCU** + **Agilent 34401A / Fluke 8845A DMM** + **Keysight E4980A LCR Meter**).

## Quick Start

```bash
pip install -r requirements.txt
python main.py
```

Run offline simulation & safety tests:

```bash
python tests/test_simulation.py
```

## Tabs (5-Tab GUI)

- **`Calibrate`** — Mode selector (`DMM All`, `LCR All`, `R9`, `R11`, `Z11`, `C11`, `L11`), live chart, optional data table, `Run Calibration` / `Stop`, `Save .txt`, `Export .xlsx`, progress bar and elapsed timer.
- **`Verify`** — Re-measure `R9`, `R11` or `Z11` against the stored `.txt` reference; error % chart, `Dump .txt` and `Export .xlsx` (tolerance from `limits.verify_tol_pct`).
- **`Results`** — Open the `Reports`, `calibration` and `Logs` folders; lists the 100 most recent `.xlsx` / `.txt` / `.log` files (double-click to open).
- **`Settings`** — Operator / jig ID, VISA addresses for SCU + DMM + LCR, DMM model (`34401A` / Fluke 8845A), wire mode (`4W` / `2W`), E4980A frequencies, `Pause before Z11`, `Test *IDN?` and `Save config.json`.
- **`About`** — Developer, version and version date.

Also in the top bar: `SIM` / `LIVE` mode toggle, `Pre-Test Check` (with per-instrument `UNCHECKED` / `CHECKING` / `OK` / `FAIL` equipment status pills), collapsible `Log` drawer and `Safe Reset` button.

## Key Features (v6)

- **2 Safe 1-Click Calibration Groups:**
  - **`DMM All (R9 → R11 → Z11)`** — Static DMM probe, 100% hands-free sweep.
  - **`LCR All (C11 → L11)`** — Keysight E4980A (`CPD @ 1 kHz`, `LSQ @ 10 kHz`, `:BIAS:STAT OFF`, `:FETC?` status check) with **Pre-LCR Safety Gate** in `LIVE` mode.
- **Smart Auto-Save Gate:** Auto-backups and saves `.txt` + Excel `.xlsx` (with embedded charts) **only when ALL PASS**; holds overwrite for operator review when any bank is `WARN`/`FAIL`.
- **Diagnostics & Audit:** Specific 6-bit faulty relay detection (`Bit 0..5`), 1x automatic glitch retry (`+150 ms`), and persistent daily audit logs in `Logs/cal_YYYYMMDD.log`.
- **Safety First:** `Safe Reset` drives all relays OFF (`R9=255`, `R11=255`, `Z11=0`, `C11/L11=OPEN`); `Pre-Test Check` verifies `*IDN?` on the SCU + required meters before energizing any relay.
- **Simulation Mode:** Toggle `SIM` to run the full workflow offline without bench hardware (used by the test suite).
- **Completion Feedback:** Elapsed timer plus a non-blocking completion tone (high chirp = PASS, low tone = FAIL).

## Build Windows Executable

```bat
build\build_exe.bat
```

Creates `dist/LoadTransientCal/LoadTransientCal.exe` (PyInstaller one-folder build), copies `config.json` plus the `calibration/`, `Reports/` and `Logs/` folders beside it, and compiles `build/installer.iss` if Inno Setup 6 is installed.
