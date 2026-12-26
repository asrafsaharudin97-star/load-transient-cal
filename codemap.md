# load-transient-cal — Code Map

## Architecture & File Map
- `version.py` — Single Source of Truth (SSOT) for app metadata (`APP_NAME`, `APP_EXE_NAME`, `APP_VERSION`, `APP_PUBLISHER`, `APP_DESCRIPTION`, `BUILD_DATE`) plus `get_version_tuple()`, `get_version_string()`, `get_window_title()`, and `resolve_frozen_path()`.
- `_build_meta.py` — Auto-generated build-date module created by `build/sync_version.py` and bundled into frozen `.exe` (falls back to `<today>-dev` when absent).
- `main.py` — Entry point (`main()`): supports `--version` / `-V`, resolves frozen/dev `base_dir` (`sys.frozen` -> executable dir, else source dir), and launches `LoadTransientCalApp`.
- `ui/app.py` — Tkinter desktop UI (`LoadTransientCalApp`): 6 tabs (Calibrate, Verify, Results, Settings, About, Guide), worker lifecycle, elapsed timer, log drawer, `_open_path` / `_open_latest_report` for folders and outputs, `_pretest_equipment_check`, `_safe_reset`, `_on_close`, `_safe_after`. Uses `version.py` for window title, startup log, and About tab; uses `resolve_frozen_path()` for `config.json` read and frozen-safe `asset/` search.
- `calibration/engine.py` — Sweep/verification orchestration (`run_resistor_calibration`, `run_zener_calibration`, `run_c11_calibration`, `run_l11_calibration`, `run_dmm_all_calibration`, `run_lcr_all_calibration`, `run_verification`) and evaluators (`evaluate_resistor_sweep`, `evaluate_zener_sweep`, `evaluate_cl_sweep`).
- `calibration/file_io.py` — LabVIEW-compatible `.txt` I/O (`write_resistor_cal`, `read_resistor_cal`, `write_zener_cal`, `read_zener_cal`, `write_c11`, `write_l11`, `write_verify_dump`, `_backup_if_exists`).
- `drivers/scu_3499a.py` — HP/Agilent 3499A SCU (`SCU3499A`): digital ports (`set_r9`, `set_r11`, `set_zener_biased`), relay banks (`select_c11`, `select_l11`), isolated `safe_reset_all()`.
- `drivers/dmm.py` — Agilent 34401A / Fluke 8845A (`DMMDriver`): `configure_resistance`, `perform_2w_null`, `configure_dc_voltage`, `read_resistance`, `read_dc_voltage`, `to_local`.
- `drivers/lcr_e4980a.py` — Keysight E4980A LCR (`LCRE4980A`): `configure_capacitance`, `configure_inductance`, `measure_primary`.
- `reporting/excel_report.py` — 6-sheet timestamped `.xlsx` report with embedded openpyxl charts (`generate_excel_report`: Summary, R9_Cal, R11_Cal, Z11_Cal, C11_L11, Verify) including `Software Version` metadata from `version.py`.
- `tests/test_simulation.py` — End-to-end simulation and safety regression suite (`python -B -m unittest discover -s tests`).
- `config.json` — Runtime station config (GPIB addresses, ports, relay commands, limits, `simulate`, `wire_mode`, `pause_before_z11`, output dirs).
- `build/sync_version.py` — Generates `_build_meta.py`, `build/version_info.iss`, and `build/file_version_info.txt` from `version.py`.
- `build/installer.iss` — Inno Setup 6 installer script (imports `version_info.iss` with `#ifndef` fallbacks, stable `AppId`, `PrivilegesRequired=lowest`, `users-modify` dirs, protects `config.json` and `calibration\*.txt`).
- `build/build_exe.bat` — One-shot Windows build script (Python/PyInstaller checks, `sync_version.py`, PyInstaller `--onedir` with `--version-file` and `_build_meta`, auto-detects `ISCC.exe` for Inno Setup).
- `build_exe.py` / `LoadTransientCal.spec` — Python PyInstaller one-folder packaging (`build_exe.py` calls `sync_version()` and reads `APP_EXE_NAME` from `version.py`).
- `asset/` — Application icons.

## Data & Control Flow
```
UI Button (_on_run_cal / _on_run_verify)
  -> Pre-run gates (LCR safety, 2W NULL if 34401A+2W, Z11 bias via before_z11_cb)
  -> Daemon worker thread (_pretest_equipment_check -> calibration/engine.py)
  -> Drivers (SCU3499A + DMMDriver / LCRE4980A; safe_reset_all in finally)
  -> Evaluators (strict exact row counts: R9/R11=64, Z11=6, C11/L11=3)
  -> _safe_after(0, _handle_group_outcome / _handle_single_outcome / _render_verify)
  -> On ALL PASS only: file_io.py (calibration/Backup/ -> .txt) + excel_report.py (Reports/*.xlsx)
```

## Hardware & Protocol Invariants (Do Not Break)
- **Active-low / safe states:** Resistor banks R9/R11 use `255` = ALL OFF (`0..63` active); Zener Z11 uses `0` = OPEN/OFF; C11/L11 relays use Break-Before-Make (`ROUT:OPEN` before `ROUT:CLOS`, `"OPEN"` = all open).
- **Isolated failsafe:** `SCU3499A.safe_reset_all()` and all engine `finally:` blocks wrap each hardware command in its own `try/except` with logging so one GPIB error never blocks remaining resets or masks the original exception.
- **34401A 2-wire NULL ordering:** `CONF:RES` resets math/NULL on 34401A. Call `dmm.configure_resistance("2W")` before `dmm.perform_2w_null()` (using `READ?`, not `MEAS:RES?`), and do not re-run `CONF:RES` while `dmm._null_active` is True.
- **Keysight E4980A protocol:** `:TRIG:IMM` is valid per manual — do not replace unless verified on hardware. Keep `:INIT` before `:TRIG:IMM`, `:BIAS:STAT OFF`, and `:FETC?` `status == 0` validation.
- **Idempotent VISA `connect()`:** Every driver's `connect()` calls `self.close()` before opening a new handle; old drivers are closed in `_rebuild_drivers()` and `_on_close()`.
- **LabVIEW `.txt` compatibility:** Exact ASCII `\r\n` endings and decimal precision (`R9/R11`: `0.000\t0.278` 64 rows; `Z11`: `6.000000\t...` 6 rows; `C11`/`L11`: 3 rows). Auto-backup to `Backup/` before overwrite. Never auto-save or overwrite valid in-memory data on `WARN`, `FAIL`, `CANCEL`, or truncated row counts.
- **Thread safety:** Never call PyVISA from the Tk main thread while `self.worker_thread` is alive. Set `cancel_event`, join worker before `safe_reset_all()` / `close()`, run `_test_idn` off the main thread, disable Save/Export controls during runs, and wrap cross-thread UI callbacks in `_safe_after()`.
- **Frozen paths:** All runtime paths derive from `base_dir` (`sys.frozen`-safe) and `config.json` (`calibration_dir`, `reports_dir`, `logs_dir`). Reads for config/assets follow `resolve_frozen_path()` priority: (1) beside `sys.executable`, (2) `sys._MEIPASS`, (3) dev source root; writes (e.g. `_save_settings()`) always target `base_dir`.

## UI Conventions
- Theme colors: dark palette constants (`BG_DARK`, `BG_CARD`, `BG_INPUT`, `BORDER`, `TEXT_MAIN`, `TEXT_MUTED`, `ACCENT`, `GREEN`, `AMBER`, `ROSE`).
- Buttons use flat `tk.Button` with `Segoe UI` fonts and `cursor="hand2"`.
- Results tab lists `.xlsx`/`.txt`/`.log` outputs; double-click or **Open Selected File** opens via `_open_path()`.
- Calibrate/Verify tabs have **Open Folder** (always available) and **Open Report** (tracked last report, else newest `.xlsx` in `Reports/`, else the folder).

## Verification
```powershell
python -B -m py_compile version.py build/sync_version.py main.py ui/app.py calibration/engine.py calibration/file_io.py drivers/scu_3499a.py drivers/dmm.py drivers/lcr_e4980a.py reporting/excel_report.py build_exe.py tests/test_simulation.py
python build/sync_version.py
python -B main.py --version
python -B -m unittest discover -s tests
```
