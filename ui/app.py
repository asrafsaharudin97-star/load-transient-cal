"""Minimalist V1.0 Desktop GUI (6 Tabs: Calibrate | Verify | Results | Settings | About | Guide) with Equipment Status Bar, Pre-Test Check, Elapsed Timer, Sound & Dedicated Stop."""

from __future__ import annotations

import json
import logging
import math
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Dict, List, Optional, Tuple

import ctypes
from PIL import Image, ImageTk

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

from calibration.engine import (
    evaluate_cl_sweep,
    evaluate_resistor_sweep,
    evaluate_zener_sweep,
    run_c11_calibration,
    run_dmm_all_calibration,
    run_l11_calibration,
    run_lcr_all_calibration,
    run_resistor_calibration,
    run_verification,
    run_zener_calibration,
)
from calibration.file_io import (
    read_resistor_cal,
    read_zener_cal,
    write_c11,
    write_l11,
    write_resistor_cal,
    write_verify_dump,
    write_zener_cal,
)
from drivers.dmm import DMMDriver
from drivers.lcr_e4980a import LCRE4980A
from drivers.scu_3499a import SCU3499A
from reporting.excel_report import generate_excel_report
from version import (
    APP_NAME,
    APP_PUBLISHER,
    APP_VERSION,
    BUILD_DATE,
    get_version_string,
    get_window_title,
    resolve_frozen_path,
)

_logger = logging.getLogger(__name__)
MAX_LOG_LINES = 2000

BG_DARK = "#0c0f14"
BG_CARD = "#131720"
BG_INPUT = "#0f131b"
BORDER = "#232936"
TEXT_MAIN = "#e5e7eb"
TEXT_MUTED = "#94a3b8"
ACCENT = "#2563eb"
GREEN = "#10b981"
AMBER = "#f59e0b"
ROSE = "#ef4444"
STOP_DISABLED_BG = "#1f181c"
STOP_DISABLED_FG = "#64748b"


class ToolTip:
    """Lightweight dark-themed hover tooltip."""

    DELAY_MS = 350

    def __init__(self, widget: tk.Widget, text: str) -> None:
        self.widget = widget
        self.text = text
        self._after_id: Optional[str] = None
        self._tip_window: Optional[tk.Toplevel] = None
        self._bind_events(widget)

    def _bind_events(self, widget: tk.Widget) -> None:
        widget.bind("<Enter>", self._on_enter, add="+")
        widget.bind("<Leave>", self._on_leave, add="+")
        widget.bind("<ButtonPress>", self._on_leave, add="+")
        widget.bind("<Destroy>", self._on_destroy, add="+")

    def _on_enter(self, _event=None) -> None:
        self._cancel_pending()
        try:
            self._after_id = self.widget.after(self.DELAY_MS, self._show)
        except tk.TclError:
            self._after_id = None

    def _on_leave(self, _event=None) -> None:
        self._cancel_pending()
        self._hide()

    def _on_destroy(self, _event=None) -> None:
        self._cancel_pending()
        self._hide()

    def _cancel_pending(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except (tk.TclError, RuntimeError):
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        if self._tip_window is not None:
            return
        try:
            if not self.widget.winfo_exists():
                return
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8
        except tk.TclError:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.configure(bg=BORDER)
        try:
            tip.wm_attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(
            tip,
            text=self.text,
            bg="#1e2433",
            fg="#e5e7eb",
            font=("Segoe UI", 8),
            padx=8,
            pady=4,
            justify="left",
            wraplength=360,
            bd=0,
        ).pack(padx=1, pady=1)
        tip.update_idletasks()
        try:
            screen_w = tip.winfo_screenwidth()
            screen_h = tip.winfo_screenheight()
            tip_w = tip.winfo_reqwidth()
            tip_h = tip.winfo_reqheight()
            if x + tip_w > screen_w:
                x = max(0, screen_w - tip_w - 8)
            if y + tip_h > screen_h:
                y = max(0, self.widget.winfo_rooty() - tip_h - 8)
        except tk.TclError:
            pass
        tip.wm_geometry(f"+{x}+{y}")
        self._tip_window = tip

    def _hide(self) -> None:
        if self._tip_window is not None:
            try:
                self._tip_window.destroy()
            except tk.TclError:
                pass
            self._tip_window = None


class LoadTransientCalApp(tk.Tk):
    def __init__(self, base_dir: Path) -> None:
        if sys.platform == "win32":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LoadTransientCal.V1")
            except Exception:
                pass

        super().__init__()
        self.base_dir = base_dir
        self.resource_dir = Path(getattr(sys, "_MEIPASS", self.base_dir))
        self.config_path = base_dir / "config.json"
        self.cfg = self._load_config()

        self._app_icon: Optional[ImageTk.PhotoImage] = None
        self._topbar_logo_img: Optional[ImageTk.PhotoImage] = None
        self._about_logo_img: Optional[ImageTk.PhotoImage] = None
        self._setup_window_icon()

        self.title(get_window_title())
        self.geometry("1080x720")
        self.minsize(940, 620)
        try:
            self.state("zoomed")
        except tk.TclError:
            try:
                self.attributes("-zoomed", True)
            except tk.TclError:
                pass
        self.configure(bg=BG_DARK)
        self._enable_dark_titlebar()

        # State (all measurement arrays start EMPTY so graphs are blank by default)
        self.cal_mode = tk.StringVar(value="DMM All")
        self.verify_target = tk.StringVar(value="R9")
        self.r9_data: List[float] = []
        self.r11_data: List[float] = []
        self.z11_data: List[Tuple[int, float]] = []
        self.c11_data: List[dict] = []
        self.l11_data: List[dict] = []
        self.verify_result: Optional[dict] = None
        self.last_cal_report_path: Optional[Path] = None
        self.last_verify_report_path: Optional[Path] = None
        self.cancel_event = threading.Event()
        self._shutdown_event = threading.Event()
        self.worker_thread: Optional[threading.Thread] = None
        self.pretest_thread: Optional[threading.Thread] = None
        self.reset_thread: Optional[threading.Thread] = None
        self.teardown_thread: Optional[threading.Thread] = None
        self._reset_in_progress = False
        self._reset_clean_done = False
        self._closing = False
        self._close_completed = False
        self._ui_queue: "queue.Queue[Tuple[int, object]]" = queue.Queue()
        self._ui_poll_after_id: Optional[str] = None

        # Monotonic elapsed-time controller state
        self._timer_start: Optional[float] = None
        self._timer_after_id: Optional[str] = None
        self._timer_target_label: Optional[tk.Label] = None

        self.log_visible = False
        self.table_visible = False

        self._sim_timer_widgets: List[tk.Widget] = []
        self._sim_delay_readouts: List[tk.Label] = []
        self._sim_equip_container: Optional[tk.Frame] = None
        self.sim_delay_var = tk.StringVar(value=str(int(self.cfg.get("sim_step_delay_ms", 80))))
        self.sim_delay_var.trace_add("write", self._on_sim_delay_var_changed)

        self._live_cal_buffers: Dict[str, List] = {"R9": [], "R11": [], "Z11": [], "C11": [], "L11": []}
        self._live_verify_rows: List[dict] = []
        self._last_live_cal_draw = 0.0
        self._last_live_verify_draw = 0.0

        self._rebuild_drivers()
        self._configure_styles()
        self._build_topbar()
        self._build_equipment_status_bar()
        self._build_pages()
        self._build_log_drawer()

        self._show_page("cal")
        self._refresh_cal_view()
        self._render_empty_verify_chart()
        self._sync_sim_timer_state()
        mode_lbl = "SIMULATE" if self.cfg.get("simulate", False) else "LIVE BENCH"
        self._append_log(f"{get_version_string()} initialized in {mode_lbl} mode.")

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._schedule_ui_poll()

    def _find_logo_path(self) -> Optional[Path]:
        candidates: List[Path] = [self.base_dir / "asset"]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "asset")
        candidates.append(Path(__file__).resolve().parents[1] / "asset")
        for asset_dir in candidates:
            if not asset_dir.exists():
                continue
            for ext in (".ico", ".png", ".jpg", ".jpeg"):
                matches = list(asset_dir.glob(f"*{ext}"))
                if matches:
                    return matches[0]
        return None

    def _enable_dark_titlebar(self) -> None:
        """Enable native Windows 10/11 dark title bar so the frame blends with BG_DARK."""
        if sys.platform != "win32":
            return
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            if not hwnd:
                hwnd = self.winfo_id()
            value = ctypes.c_int(1)
            for attr in (20, 19):
                res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(hwnd),
                    ctypes.c_uint(attr),
                    ctypes.byref(value),
                    ctypes.sizeof(value),
                )
                if res == 0:
                    break
        except Exception:
            pass

    def _setup_window_icon(self) -> None:
        """Locate logo in asset/ (check .ico, .png, .jpg) and apply to window & taskbar."""
        logo_path = self._find_logo_path()
        if not logo_path or not logo_path.exists():
            return

        # Apply .ico via iconbitmap if available
        if logo_path.suffix.lower() == ".ico":
            try:
                self.iconbitmap(str(logo_path))
            except Exception:
                pass

        # Apply PhotoImage icon via iconphoto
        try:
            pil_img = Image.open(logo_path)
            self._app_icon = ImageTk.PhotoImage(pil_img)
            self.iconphoto(True, self._app_icon)
        except Exception:
            pass

    def _load_config(self) -> dict:
        default_cfg = {"simulate": False}
        load_path = resolve_frozen_path("config.json", self.base_dir)
        try:
            if not load_path.exists():
                return default_cfg
            data = json.loads(load_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise json.JSONDecodeError("config root must be a JSON object", "", 0)
            return data
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            _logger.warning("Failed to load config %s (%s); falling back to defaults.", load_path, exc)
            return default_cfg

    def _close_drivers(self) -> None:
        for attr in ("scu", "dmm", "lcr"):
            drv = getattr(self, attr, None)
            if drv is not None:
                try:
                    drv.close()
                except Exception:
                    pass

    def _safe_after(self, delay_ms: int, fn) -> None:
        if threading.current_thread() is not threading.main_thread():
            try:
                self._ui_queue.put((int(delay_ms), fn))
            except Exception:
                pass
            return
        try:
            if self.winfo_exists() and not self._shutdown_event.is_set():
                self.after(delay_ms, fn)
        except (tk.TclError, RuntimeError):
            pass

    def _schedule_ui_poll(self) -> None:
        if self._shutdown_event.is_set():
            return
        try:
            if self._ui_poll_after_id is None and self.winfo_exists():
                self._ui_poll_after_id = self.after(40, self._drain_ui_queue)
        except (tk.TclError, RuntimeError):
            self._ui_poll_after_id = None

    def _drain_ui_queue(self) -> None:
        self._ui_poll_after_id = None
        if self._shutdown_event.is_set():
            return
        while True:
            try:
                delay_ms, fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if delay_ms > 0:
                try:
                    self.after(delay_ms, fn)
                except (tk.TclError, RuntimeError):
                    pass
            else:
                try:
                    fn()
                except Exception:
                    _logger.exception("Queued UI callback failed")
        self._schedule_ui_poll()

    def _cancel_all_afters(self) -> None:
        self._stop_elapsed_timer(record=False)
        try:
            pending = self.tk.call("after", "info")
        except Exception:
            pending = ()
        if isinstance(pending, str):
            pending = pending.split()
        for after_id in pending or ():
            try:
                self.after_cancel(after_id)
            except Exception:
                pass
        self._ui_poll_after_id = None

    def _is_busy(self) -> bool:
        return any(
            t is not None and t.is_alive()
            for t in (self.worker_thread, self.pretest_thread, self.reset_thread, self.teardown_thread)
        )

    def _prompt_operator(self, title: str, message: str) -> bool:
        done_ev = threading.Event()
        decision = {"ok": False}
        dialog_holder: dict = {"dialog": None}

        def _ask() -> None:
            if done_ev.is_set():
                return
            dialog = tk.Toplevel(self)
            dialog_holder["dialog"] = dialog
            dialog.title(title)
            dialog.configure(bg=BG_CARD)
            dialog.resizable(False, False)
            dialog.transient(self)
            dialog.grab_set()

            def _finish(ok: bool) -> None:
                decision["ok"] = ok
                try:
                    dialog.grab_release()
                except tk.TclError:
                    pass
                dialog.destroy()
                done_ev.set()

            tk.Label(
                dialog, text=message, bg=BG_CARD, fg=TEXT_MAIN,
                wraplength=420, justify="left", padx=16, pady=12,
            ).pack(fill="x")
            row = tk.Frame(dialog, bg=BG_CARD)
            row.pack(fill="x", padx=16, pady=(0, 12))
            tk.Button(
                row, text="OK", command=lambda: _finish(True), bg=ACCENT, fg="#ffffff",
                relief="flat", padx=14, pady=4, cursor="hand2",
            ).pack(side="right", padx=(6, 0))
            tk.Button(
                row, text="Cancel", command=lambda: _finish(False), bg=BG_CARD, fg=TEXT_MAIN,
                relief="flat", padx=14, pady=4, cursor="hand2",
            ).pack(side="right")
            dialog.protocol("WM_DELETE_WINDOW", lambda: _finish(False))
            dialog.update_idletasks()
            dialog.lift()
            dialog.focus_force()

        def _dismiss() -> None:
            dialog = dialog_holder.get("dialog")
            if dialog is not None:
                try:
                    dialog.grab_release()
                except tk.TclError:
                    pass
                try:
                    dialog.destroy()
                except tk.TclError:
                    pass
                dialog_holder["dialog"] = None
            done_ev.set()

        self._safe_after(0, _ask)
        deadline = time.monotonic() + 300.0
        while not done_ev.wait(timeout=0.1):
            if (
                self.cancel_event.is_set()
                or self._shutdown_event.is_set()
                or time.monotonic() >= deadline
            ):
                self._safe_after(0, _dismiss)
                return False
        if self.cancel_event.is_set() or self._shutdown_event.is_set():
            self._safe_after(0, _dismiss)
            return False
        return decision["ok"]

    def _rebuild_drivers(self) -> None:
        self._close_drivers()
        self._reset_clean_done = False
        sim = bool(self.cfg.get("simulate", False))
        self.scu = SCU3499A(
            address=self.cfg.get("scu_address", "GPIB0::9::INSTR"),
            ports=self.cfg.get("ports"),
            r11_switch_cfg=self.cfg.get("r11_switch"),
            zener_cfg=self.cfg.get("zener"),
            relays_cfg=self.cfg.get("relays"),
            simulate=sim,
            log_cb=self._log_async,
        )
        self.dmm = DMMDriver(
            address=self.cfg.get("dmm_address", "GPIB0::23::INSTR"),
            model=self.cfg.get("dmm_model", "34401A"),
            simulate=sim,
            log_cb=self._log_async,
        )
        self.lcr = LCRE4980A(
            address=self.cfg.get("lcr_address", "GPIB0::17::INSTR"),
            c11_freq_hz=float(self.cfg.get("lcr_c11_freq_hz", 1000)),
            l11_freq_hz=float(self.cfg.get("lcr_l11_freq_hz", 10000)),
            level_v=float(self.cfg.get("lcr_level_v", 1.0)),
            simulate=sim,
            log_cb=self._log_async,
        )

    def _resolve_dir(self, key: str, default: str) -> Path:
        p = Path(self.cfg.get(key, default))
        return p if p.is_absolute() else (self.base_dir / p)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview", background=BG_INPUT, foreground=TEXT_MAIN, fieldbackground=BG_INPUT, borderwidth=0, rowheight=24)
        style.configure("Treeview.Heading", background=BG_DARK, foreground=TEXT_MUTED, relief="flat")
        style.configure("TProgressbar", troughcolor="#1e2433", background=ACCENT, thickness=4)
        style.configure(
            "TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_CARD,
            foreground="#ffffff",
            arrowcolor=TEXT_MAIN,
            bordercolor=BORDER,
            lightcolor=BG_INPUT,
            darkcolor=BG_INPUT,
            selectbackground=BG_INPUT,
            selectforeground="#ffffff",
            insertcolor="#ffffff",
            padding=3,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("disabled", BG_DARK), ("readonly", BG_INPUT)],
            foreground=[("disabled", TEXT_MUTED), ("readonly", "#ffffff")],
            selectbackground=[("readonly", BG_INPUT)],
            selectforeground=[("readonly", "#ffffff")],
            background=[("active", BG_CARD), ("readonly", BG_CARD)],
            arrowcolor=[("active", "#ffffff"), ("disabled", TEXT_MUTED)],
        )
        self.option_add("*TCombobox*Listbox*Background", BG_INPUT)
        self.option_add("*TCombobox*Listbox*Foreground", TEXT_MAIN)
        self.option_add("*TCombobox*Listbox*selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox*selectForeground", "#ffffff")

    def _log_async(self, msg: str) -> None:
        self._safe_after(0, lambda: self._append_log(msg))

    def _append_log(self, msg: str) -> None:
        now = datetime.now()
        line = f"[{now.strftime('%H:%M:%S')}] {msg}"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - MAX_LOG_LINES + 1}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        try:
            log_dir = self._resolve_dir("logs_dir", "Logs")
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / f"cal_{now.strftime('%Y%m%d')}.log"
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
        except Exception:
            pass

    # ---------------- COMPLETION SOUND (NON-BLOCKING) ----------------
    def _play_completion_sound(self, passed: bool = True) -> None:
        """Play a short non-blocking tone when a test completes or fails."""
        def _beep() -> None:
            try:
                if sys.platform == "win32":
                    import winsound
                    if passed:
                        winsound.Beep(880, 120)
                        winsound.Beep(1175, 220)
                    else:
                        winsound.Beep(440, 240)
                        winsound.Beep(330, 280)
                else:
                    self._safe_after(0, self.bell)
            except Exception:
                try:
                    self._safe_after(0, self.bell)
                except Exception:
                    pass

        threading.Thread(target=_beep, daemon=True).start()

    # ---------------- OS FOLDER / FILE LAUNCHER ----------------
    def _open_path(self, path: Path) -> None:
        try:
            target = Path(path)
            if not target.exists():
                if target.suffix:
                    messagebox.showinfo("File Not Found", f"The file does not exist yet:\n{target}")
                    return
                target.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(target))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
            self._append_log(f"Opened path -> {target}")
        except OSError as exc:
            messagebox.showerror("Open Failed", f"Could not open:\n{path}\n\n{exc}")

    def _open_latest_report(self, path: Optional[Path]) -> None:
        if path is not None:
            target = Path(path)
            if target.suffix.lower() in (".xlsx", ".txt") and target.exists():
                self._open_path(target)
                return
        reports_dir = self._resolve_dir("reports_dir", "Reports")
        try:
            candidates = [
                p for p in reports_dir.iterdir()
                if p.is_file() and p.suffix.lower() == ".xlsx"
            ]
        except OSError:
            candidates = []
        latest = None
        latest_mtime = -1.0
        for candidate in candidates:
            try:
                mtime = candidate.stat().st_mtime
            except OSError:
                continue
            if mtime > latest_mtime:
                latest = candidate
                latest_mtime = mtime
        if latest is not None:
            self._open_path(latest)
            return
        self._open_path(reports_dir)

    # ---------------- PRE-TEST EQUIPMENT CONNECTION CHECK ----------------
    def _pretest_equipment_check(self, needs_dmm: bool, needs_lcr: bool) -> Tuple[bool, str]:
        """Verify SCU + required meter (*IDN?) before energizing any relay."""
        targets: List[Tuple[str, str, object]] = [
            ("scu", "HP 3499A SCU", self.scu),
        ]
        if needs_dmm:
            dmm_model = self.cfg.get("dmm_model", "34401A")
            targets.append(("dmm", f"DMM ({dmm_model})", self.dmm))
        if needs_lcr:
            targets.append(("lcr", "Keysight E4980A LCR", self.lcr))

        checked: List[str] = []
        failed: List[str] = []
        for key, label, driver in targets:
            self._safe_after(0, lambda k=key: self._set_equip_status(k, "CHECKING"))
            try:
                idn = driver.connect()
                if not idn or not str(idn).strip():
                    raise RuntimeError("empty *IDN? response.")
                checked.append(f"{label}: {idn}")
                self._safe_after(0, lambda k=key: self._set_equip_status(k, "OK"))
            except Exception as exc:
                failed.append(f"{label}: {exc}")
                self._safe_after(0, lambda k=key: self._set_equip_status(k, "FAIL"))

        if failed:
            try:
                self.scu.safe_reset_all()
            except Exception:
                pass
            err = "Equipment connection check failed:\n" + "\n".join(f"• {f}" for f in failed)
            self._log_async(f"Pre-Test Check FAIL -> {' | '.join(failed)}")
            return False, err

        summary = " | ".join(checked)
        self._log_async(f"Pre-Test Check PASS -> {summary}")
        return True, summary

    # ---------------- TOP BAR (5 MINIMALIST TABS) ----------------
    def _build_topbar(self) -> None:
        bar = tk.Frame(self, bg=BG_DARK, highlightbackground=BORDER, highlightthickness=1)
        bar.pack(fill="x", side="top")

        inner = tk.Frame(bar, bg=BG_DARK, padx=16, pady=10)
        inner.pack(fill="x")

        left = tk.Frame(inner, bg=BG_DARK)
        left.pack(side="left")

        self.btn_mode = tk.Button(
            left,
            text="SIM" if self.cfg.get("simulate", False) else "LIVE",
            command=self._toggle_mode,
            bg="#3b2f13" if self.cfg.get("simulate", False) else "#0d3528",
            fg=AMBER if self.cfg.get("simulate", False) else GREEN,
            relief="flat",
            padx=8,
            pady=2,
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        )
        self.btn_mode.pack(side="left")
        ToolTip(self.btn_mode, "Toggle between simulated bench mode (SIM) and live GPIB instruments (LIVE).")

        self.lbl_jig_id = tk.Label(
            left,
            text=self.cfg.get("jig_id", "LCT-STN-01") or "LCT-STN-01",
            bg=BG_DARK,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
        )
        self.lbl_jig_id.pack(side="left", padx=(10, 0))

        center = tk.Frame(inner, bg=BG_CARD, padx=4, pady=3)
        center.pack(side="left", expand=True)
        nav_tooltips = {
            "cal": "Open the Calibrate tab to sweep and save R9, R11, Z11, C11 and L11 banks.",
            "verify": "Open the Verify tab to check measured values against saved reference .txt files.",
            "results": "Open the Results tab to browse and open saved reports, calibration files and logs.",
            "settings": "Open the Settings tab to configure VISA addresses, DMM model, wire mode and instrumentation.",
            "about": "Open the About tab to view application version and developer information.",
            "guide": "Open the Guide tab for step-by-step operating instructions.",
        }
        self.nav_buttons: Dict[str, tk.Button] = {}
        for key, label in [
            ("cal", "Calibrate"),
            ("verify", "Verify"),
            ("results", "Results"),
            ("settings", "Settings"),
            ("about", "About"),
            ("guide", "Guide"),
        ]:
            b = tk.Button(
                center, text=label, command=lambda k=key: self._show_page(k),
                bg=BG_CARD, fg=TEXT_MUTED, activebackground="#1f2633", activeforeground="#ffffff",
                relief="flat", padx=16, pady=4, font=("Segoe UI", 9, "bold"), cursor="hand2"
            )
            b.pack(side="left", padx=2)
            self.nav_buttons[key] = b
            ToolTip(b, nav_tooltips[key])

        right = tk.Frame(inner, bg=BG_DARK)
        right.pack(side="right")
        self.btn_pretest_top = tk.Button(
            right, text="Pre-Test Check", command=self._test_idn, bg=BG_CARD, fg="#93c5fd",
            activebackground="#1f2633", activeforeground="#ffffff", relief="flat", padx=10, pady=4,
            font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_pretest_top.pack(side="left", padx=(0, 6))
        ToolTip(self.btn_pretest_top, "Query *IDN? on the SCU, DMM and LCR to confirm all instruments are connected.")
        btn_log = tk.Button(
            right, text="Log", command=self._toggle_log, bg=BG_DARK, fg=TEXT_MUTED,
            activebackground="#1f2633", activeforeground="#ffffff", relief="flat", padx=10, pady=4,
            font=("Segoe UI", 9), cursor="hand2"
        )
        btn_log.pack(side="left", padx=(0, 6))
        ToolTip(btn_log, "Show or hide the live application log drawer.")
        btn_safe_reset = tk.Button(
            right, text="Safe Reset", command=self._safe_reset, bg="#2b141a", fg="#fda4af",
            activebackground=ROSE, activeforeground="#ffffff", relief="flat", padx=10, pady=4,
            font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        btn_safe_reset.pack(side="left")
        ToolTip(btn_safe_reset, "Safely open all HP 3499A SCU relays and reset the switching matrix.")

    def _build_equipment_status_bar(self) -> None:
        bar = tk.Frame(self, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        bar.pack(fill="x", side="top")

        inner = tk.Frame(bar, bg=BG_CARD, padx=16, pady=6)
        inner.pack(fill="x")

        tk.Label(inner, text="Equipment:", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 10))

        self._equip_indicators: Dict[str, Tuple[tk.Label, tk.Label, tk.Label]] = {}
        dmm_model = self.cfg.get("dmm_model", "34401A")
        equip_tooltips = {
            "scu": "HP 3499A Switch Control Unit connection and *IDN? status.",
            "dmm": "Digital Multimeter connection and *IDN? status.",
            "lcr": "Keysight E4980A LCR Meter connection and *IDN? status.",
        }
        for key, name in [
            ("scu", "HP 3499A SCU"),
            ("dmm", f"DMM ({dmm_model})"),
            ("lcr", "Keysight E4980A LCR"),
        ]:
            pill = tk.Frame(inner, bg=BG_INPUT, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=3)
            pill.pack(side="left", padx=(0, 8))
            dot = tk.Label(pill, text="●", bg=BG_INPUT, fg="#64748b", font=("Segoe UI", 8))
            dot.pack(side="left", padx=(0, 5))
            name_lbl = tk.Label(pill, text=name, bg=BG_INPUT, fg=TEXT_MAIN, font=("Segoe UI", 8, "bold"))
            name_lbl.pack(side="left", padx=(0, 6))
            status_lbl = tk.Label(pill, text="UNCHECKED", bg=BG_INPUT, fg=TEXT_MUTED, font=("Consolas", 8, "bold"))
            status_lbl.pack(side="left")
            self._equip_indicators[key] = (dot, name_lbl, status_lbl)
            tip_text = equip_tooltips[key]
            for widget in (pill, dot, name_lbl, status_lbl):
                ToolTip(widget, tip_text)

        sim_box = tk.Frame(inner, bg=BG_INPUT, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=3)
        sim_box.pack(side="right")
        self._sim_equip_container = sim_box
        tk.Label(sim_box, text="Sim Speed:", bg=BG_INPUT, fg=TEXT_MUTED, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 6))
        spin = tk.Spinbox(
            sim_box, from_=10, to=2000, increment=10, width=5,
            textvariable=self.sim_delay_var, bg=BG_INPUT, fg="#ffffff",
            buttonbackground=BG_CARD, insertbackground="#ffffff", relief="flat",
            disabledbackground=BG_DARK, disabledforeground=TEXT_MUTED,
            font=("Consolas", 8),
        )
        spin.pack(side="left")
        ToolTip(spin, "Delay per simulated step in milliseconds (10-2000 ms, SIM mode only).")
        self._sim_timer_widgets.append(spin)
        readout = tk.Label(sim_box, text=f"{int(self.cfg.get('sim_step_delay_ms', 80))} ms", bg=BG_INPUT, fg=AMBER, font=("Consolas", 8, "bold"))
        readout.pack(side="left", padx=(6, 0))
        self._sim_delay_readouts.append(readout)

    def _set_status_error(self, *label_attrs: str) -> None:
        for attr in label_attrs:
            lbl = getattr(self, attr, None)
            if lbl is not None:
                try:
                    lbl.configure(text="ERROR", fg=ROSE)
                except tk.TclError:
                    pass

    def _set_equip_status(self, key: str, state: str) -> None:
        entry = self._equip_indicators.get(key)
        if not entry:
            return
        dot, _name_lbl, status_lbl = entry
        palette = {
            "UNCHECKED": ("#64748b", TEXT_MUTED),
            "CHECKING": (AMBER, AMBER),
            "OK": (GREEN, GREEN),
            "FAIL": (ROSE, ROSE),
        }
        dot_color, text_color = palette.get(state, ("#64748b", TEXT_MUTED))
        dot.configure(fg=dot_color)
        status_lbl.configure(text=state, fg=text_color)

    def _reset_equip_indicators(self) -> None:
        dmm_entry = self._equip_indicators.get("dmm")
        if dmm_entry:
            dmm_model = self.cfg.get("dmm_model", "34401A")
            dmm_entry[1].configure(text=f"DMM ({dmm_model})")
        for key in ("scu", "dmm", "lcr"):
            self._set_equip_status(key, "UNCHECKED")

    def _toggle_mode(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "Stop the current operation before switching SIM/LIVE mode.")
            return
        new_sim = not bool(self.cfg.get("simulate", False))
        self.cfg["simulate"] = new_sim
        self._rebuild_drivers()
        self._reset_equip_indicators()
        self.btn_mode.configure(
            text="SIM" if new_sim else "LIVE",
            bg="#3b2f13" if new_sim else "#0d3528",
            fg=AMBER if new_sim else GREEN,
        )
        self._sync_sim_timer_state()
        self._append_log(f"Switched mode -> {'SIMULATE' if new_sim else 'LIVE BENCH'}")

    # ---------------- ELAPSED TIMER CONTROLLER ----------------
    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        total = max(0, int(seconds))
        mins, secs = divmod(total, 60)
        hrs, mins = divmod(mins, 60)
        if hrs:
            return f"{hrs:02d}:{mins:02d}:{secs:02d}"
        return f"{mins:02d}:{secs:02d}"

    def _start_elapsed_timer(self, label: tk.Label) -> None:
        self._stop_elapsed_timer(record=False)
        self._timer_start = time.monotonic()
        self._timer_target_label = label
        label.configure(text="Elapsed 00:00", fg=TEXT_MAIN)
        self._tick_elapsed_timer()

    def _tick_elapsed_timer(self) -> None:
        if self._timer_start is None or self._timer_target_label is None:
            return
        elapsed = time.monotonic() - self._timer_start
        self._timer_target_label.configure(text=f"Elapsed {self._format_elapsed(elapsed)}")
        self._timer_after_id = self.after(250, self._tick_elapsed_timer)

    def _stop_elapsed_timer(self, record: bool = True) -> float:
        if self._timer_after_id is not None:
            try:
                self.after_cancel(self._timer_after_id)
            except Exception:
                pass
            self._timer_after_id = None
        elapsed = 0.0
        if self._timer_start is not None:
            elapsed = time.monotonic() - self._timer_start
            if self._timer_target_label is not None:
                self._timer_target_label.configure(
                    text=f"Elapsed {self._format_elapsed(elapsed)}",
                    fg=TEXT_MUTED,
                )
            if record:
                self._append_log(f"Run finished in {elapsed:.1f}s ({self._format_elapsed(elapsed)}).")
            self._timer_start = None
        self._timer_target_label = None
        return elapsed

    def _set_run_controls(self, running: bool) -> None:
        """Toggle dedicated Run, Stop, and Save/Export buttons consistently across Calibrate and Verify."""
        if running:
            self.btn_run_cal.configure(state="disabled", bg="#1e3a5f", fg="#94a3b8")
            self.btn_stop_cal.configure(state="normal", bg=ROSE, fg="#ffffff")
            self.btn_run_verify.configure(state="disabled", bg="#1e3a5f", fg="#94a3b8")
            self.btn_stop_verify.configure(state="normal", bg=ROSE, fg="#ffffff")
            for attr in ("btn_save_txt", "btn_export_cal_xlsx", "btn_export_verify_xlsx", "btn_dump_verify", "btn_save_config", "btn_pretest_top", "btn_test_idn"):
                btn = getattr(self, attr, None)
                if btn is not None:
                    btn.configure(state="disabled")
        else:
            self.btn_run_cal.configure(state="normal", bg=ACCENT, fg="#ffffff")
            self.btn_stop_cal.configure(state="disabled", bg=STOP_DISABLED_BG, fg=STOP_DISABLED_FG)
            self.btn_run_verify.configure(state="normal", bg=ACCENT, fg="#ffffff")
            self.btn_stop_verify.configure(state="disabled", bg=STOP_DISABLED_BG, fg=STOP_DISABLED_FG)
            for attr in ("btn_save_txt", "btn_export_cal_xlsx", "btn_export_verify_xlsx", "btn_dump_verify", "btn_save_config", "btn_pretest_top", "btn_test_idn"):
                btn = getattr(self, attr, None)
                if btn is not None:
                    btn.configure(state="normal")

    def _on_stop_run(self) -> None:
        if not (self.worker_thread and self.worker_thread.is_alive()):
            return
        self.cancel_event.set()
        self.btn_stop_cal.configure(state="disabled")
        self.btn_stop_verify.configure(state="disabled")
        self.lbl_cal_status.configure(text="STOPPING...", fg=ROSE)
        self.lbl_v_status.configure(text="STOPPING...", fg=ROSE)
        self._append_log("Stop requested by operator...")

    def _safe_reset(self) -> None:
        if self._reset_in_progress or (self.reset_thread is not None and self.reset_thread.is_alive()):
            messagebox.showwarning("Busy", "Safe Reset is already in progress.")
            return
        self.cancel_event.set()
        self._reset_clean_done = False
        self._stop_elapsed_timer(record=True)
        sim = bool(self.cfg.get("simulate", False))
        threads = [
            t for t in (self.worker_thread, self.pretest_thread, self.teardown_thread)
            if t is not None and t.is_alive()
        ]

        def _do_reset() -> None:
            try:
                if not sim:
                    for thread in threads:
                        thread.join(timeout=3.0)
                    still_busy = any(
                        t is not None and t.is_alive()
                        for t in (self.worker_thread, self.pretest_thread, self.teardown_thread)
                    )
                    if still_busy:
                        self._log_async("Safe Reset skipped: background operation still active after timeout.")
                        self._safe_after(0, lambda: (
                            self.lbl_cal_status.configure(text="RESET SKIPPED (BUSY)", fg=ROSE),
                            self.lbl_v_status.configure(text="RESET SKIPPED (BUSY)", fg=ROSE),
                            messagebox.showwarning(
                                "Safe Reset Skipped",
                                "A background operation is still active after timeout. "
                                "Safe Reset was not sent to avoid concurrent PyVISA access.",
                            ),
                        ))
                        return
                failed: List[str] = []
                try:
                    failed = self.scu.safe_reset_all()
                except Exception as exc:
                    self._log_async(f"Safe Reset error: {exc}")
                    failed = ["safe_reset_all raised"]
                if failed:
                    msg = "Safe Reset failed: " + ", ".join(failed)
                    self._log_async(msg)
                    self._safe_after(0, lambda m=msg: (
                        self._set_status_error("lbl_cal_status", "lbl_v_status"),
                        self.lbl_cal_status.configure(text="RESET FAILED", fg=ROSE),
                        self.lbl_v_status.configure(text="RESET FAILED", fg=ROSE),
                        messagebox.showerror("Safe Reset Failed", m),
                    ))
                    return
                self._reset_clean_done = True
                self._safe_after(0, lambda: (
                    self.lbl_cal_status.configure(text="SAFE RESET", fg=ROSE),
                    self.lbl_v_status.configure(text="SAFE RESET", fg=ROSE),
                ))
            except Exception as exc:
                self._log_async(f"Safe Reset failed: {exc}")
            finally:
                self._reset_in_progress = False
                self.reset_thread = None

        if threads and not sim:
            self.lbl_cal_status.configure(text="STOPPING...", fg=ROSE)
            self.lbl_v_status.configure(text="STOPPING...", fg=ROSE)
        self._reset_in_progress = True
        self.reset_thread = threading.Thread(target=_do_reset, daemon=True)
        self.reset_thread.start()

    # ---------------- PAGES ----------------
    def _build_pages(self) -> None:
        self.container = tk.Frame(self, bg=BG_DARK, padx=20, pady=16)
        self.container.pack(fill="both", expand=True)
        self.pages: Dict[str, tk.Frame] = {}
        self._build_cal_page()
        self._build_verify_page()
        self._build_results_page()
        self._build_settings_page()
        self._build_about_page()
        self._build_guide_page()

    def _on_sim_delay_var_changed(self, *_args) -> None:
        raw = self.sim_delay_var.get().strip()
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return
        value = max(10, min(2000, value))
        self.cfg["sim_step_delay_ms"] = value
        for lbl in self._sim_delay_readouts:
            try:
                lbl.configure(text=f"{value} ms")
            except tk.TclError:
                pass

    def _sync_sim_timer_state(self) -> None:
        sim = bool(self.cfg.get("simulate", False))
        state = "normal" if sim else "disabled"

        equip = self._sim_equip_container
        if equip is not None:
            try:
                if sim:
                    if not equip.winfo_manager():
                        equip.pack(side="right")
                else:
                    equip.pack_forget()
            except tk.TclError:
                pass

        for widget in self._sim_timer_widgets:
            try:
                widget.configure(state=state)
            except tk.TclError:
                pass
        for lbl in self._sim_delay_readouts:
            try:
                lbl.configure(fg=AMBER if sim else TEXT_MUTED)
            except tk.TclError:
                pass

    def _show_page(self, key: str) -> None:
        for k, frame in self.pages.items():
            if k == key:
                frame.pack(fill="both", expand=True)
                self.nav_buttons[k].configure(bg="#1f2633", fg="#ffffff")
            else:
                frame.pack_forget()
                self.nav_buttons[k].configure(bg=BG_CARD, fg=TEXT_MUTED)
        if key == "results":
            self._refresh_results_list()

    # ---- PAGE 1: UNIFIED CALIBRATE ----
    def _build_cal_page(self) -> None:
        page = tk.Frame(self.container, bg=BG_DARK)
        self.pages["cal"] = page

        top = tk.Frame(page, bg=BG_DARK)
        top.pack(fill="x", pady=(0, 12))

        seg = tk.Frame(top, bg=BG_CARD, padx=3, pady=3)
        seg.pack(side="left")
        cal_mode_tooltips = {
            "DMM All": "Run the full DMM calibration sequence: R9 → R11 → Z11.",
            "LCR All": "Run the full E4980A LCR calibration sequence: C11 → L11.",
            "R9": "Calibrate only the R9 resistor bank with the DMM.",
            "R11": "Calibrate only the R11 resistor bank with the DMM.",
            "Z11": "Calibrate only the Z11 Zener bank (6 → 1) with the DMM.",
            "C11": "Calibrate only the C11 capacitor bank with the E4980A LCR.",
            "L11": "Calibrate only the L11 inductor bank with the E4980A LCR.",
        }
        self.cal_seg_btns: Dict[str, tk.Button] = {}
        for mode in ("DMM All", "LCR All", "R9", "R11", "Z11", "C11", "L11"):
            b = tk.Button(
                seg, text=mode, command=lambda m=mode: self._select_cal_mode(m),
                bg=ACCENT if mode == "DMM All" else BG_CARD, fg="#ffffff" if mode == "DMM All" else TEXT_MUTED,
                relief="flat", padx=10, pady=4, font=("Segoe UI", 9, "bold"), cursor="hand2"
            )
            b.pack(side="left", padx=1)
            self.cal_seg_btns[mode] = b
            ToolTip(b, cal_mode_tooltips[mode])

        actions = tk.Frame(top, bg=BG_DARK)
        actions.pack(side="right")
        self.btn_run_cal = tk.Button(
            actions, text="Run Calibration", command=self._on_run_cal,
            bg=ACCENT, fg="#ffffff", relief="flat", padx=14, pady=5, font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.btn_run_cal.pack(side="left", padx=4)
        ToolTip(self.btn_run_cal, "Start the selected calibration group and plot measurements live.")
        self.btn_stop_cal = tk.Button(
            actions, text="Stop", command=self._on_stop_run, state="disabled",
            bg=STOP_DISABLED_BG, fg=STOP_DISABLED_FG, disabledforeground=STOP_DISABLED_FG,
            relief="flat", padx=14, pady=5, font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.btn_stop_cal.pack(side="left", padx=4)
        ToolTip(self.btn_stop_cal, "Request a graceful stop of the current calibration run.")
        self.btn_save_txt = tk.Button(
            actions, text="Save .txt", command=self._force_save_txt,
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_save_txt.pack(side="left", padx=4)
        ToolTip(self.btn_save_txt, "Manually save the current calibration data to .txt files with auto-backup.")
        self.btn_export_cal_xlsx = tk.Button(
            actions, text="Export .xlsx", command=self._export_excel,
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_export_cal_xlsx.pack(side="left", padx=(4, 0))
        ToolTip(self.btn_export_cal_xlsx, "Export the current calibration and verification data to an Excel report.")
        self.btn_open_cal_folder = tk.Button(
            actions, text="Open Folder", command=lambda: self._open_path(self._resolve_dir("reports_dir", "Reports")),
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_open_cal_folder.pack(side="left", padx=4)
        ToolTip(self.btn_open_cal_folder, "Open the Reports folder in Windows Explorer.")
        self.btn_open_cal_report = tk.Button(
            actions, text="Open Report", command=lambda: self._open_latest_report(self.last_cal_report_path),
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_open_cal_report.pack(side="left", padx=(4, 0))
        ToolTip(self.btn_open_cal_report, "Open the latest calibration report or export file.")

        card = tk.Frame(page, bg=BG_CARD, padx=18, pady=14, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="both", expand=True)

        hdr = tk.Frame(card, bg=BG_CARD)
        hdr.pack(fill="x")
        self.lbl_cal_title = tk.Label(hdr, text="DMM All (R9 → R11 → Z11)", bg=BG_CARD, fg="#ffffff", font=("Segoe UI", 11, "bold"))
        self.lbl_cal_title.pack(side="left")
        self.lbl_cal_status = tk.Label(hdr, text="READY", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9, "bold"))
        self.lbl_cal_status.pack(side="right")
        self.lbl_cal_elapsed = tk.Label(hdr, text="Elapsed 00:00", bg=BG_CARD, fg=TEXT_MUTED, font=("Consolas", 9))
        self.lbl_cal_elapsed.pack(side="right", padx=(0, 12))
        self.lbl_cal_prog = tk.Label(hdr, text="Idle", bg=BG_CARD, fg=TEXT_MUTED, font=("Consolas", 9))
        self.lbl_cal_prog.pack(side="right", padx=(0, 12))

        self.cal_progress = ttk.Progressbar(card, mode="determinate", maximum=100)
        self.cal_progress.pack(fill="x", pady=(8, 10))

        self.cal_fig = Figure(figsize=(7, 3.3), dpi=100, facecolor=BG_CARD)
        self.cal_ax = self.cal_fig.add_subplot(111)
        self.cal_canvas = FigureCanvasTkAgg(self.cal_fig, master=card)
        self.cal_canvas.get_tk_widget().pack(fill="both", expand=True)

        strip = tk.Frame(card, bg=BG_CARD, pady=8)
        strip.pack(fill="x")
        self.lbl_metrics = tk.Label(strip, text="Select DMM All (DMM probe) or LCR All (E4980A probe).", bg=BG_CARD, fg=TEXT_MUTED, font=("Consolas", 9))
        self.lbl_metrics.pack(side="left")
        self.btn_tbl_toggle = tk.Button(
            strip, text="Show Table", command=self._toggle_cal_table,
            bg=BG_CARD, fg="#60a5fa", relief="flat", font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.btn_tbl_toggle.pack(side="right")
        ToolTip(self.btn_tbl_toggle, "Show or hide the measurement data table for the current calibration mode.")

        self.cal_table_frame = tk.Frame(card, bg=BG_CARD)
        self.cal_tree = ttk.Treeview(self.cal_table_frame, columns=("c1", "c2", "c3", "c4"), show="headings", height=6)
        for col, text in [("c1", "Index / Slot"), ("c2", "Measured"), ("c3", "Delta / Nominal"), ("c4", "Check")]:
            self.cal_tree.heading(col, text=text)
            self.cal_tree.column(col, width=130, anchor="center")
        self.cal_tree.pack(fill="x", expand=True)

    def _select_cal_mode(self, mode: str) -> None:
        if self._is_busy():
            return
        self.cal_mode.set(mode)
        for k, b in self.cal_seg_btns.items():
            b.configure(bg=ACCENT if k == mode else BG_CARD, fg="#ffffff" if k == mode else TEXT_MUTED)
        self._refresh_cal_view()

    def _toggle_cal_table(self) -> None:
        self.table_visible = not self.table_visible
        if self.table_visible:
            self.cal_table_frame.pack(fill="x", pady=(4, 0))
            self.btn_tbl_toggle.configure(text="Hide Table")
        else:
            self.cal_table_frame.pack_forget()
            self.btn_tbl_toggle.configure(text="Show Table")

    def _style_axis(self, ax) -> None:
        ax.clear()
        ax.set_facecolor(BG_CARD)
        ax.tick_params(colors=TEXT_MUTED, labelsize=8)
        for spine in ("top", "right"):
            ax.spines[spine].set_visible(False)
        for spine in ("left", "bottom"):
            ax.spines[spine].set_color(BORDER)
        ax.grid(axis="y", color="#1e2433", linestyle="-", linewidth=0.7)

    def _draw_empty_placeholder(self, ax, message: str) -> None:
        ax.text(
            0.5, 0.5, message,
            transform=ax.transAxes, ha="center", va="center",
            color=TEXT_MUTED, fontsize=9,
        )

    def _refresh_cal_view(self) -> None:
        mode = self.cal_mode.get()
        self._style_axis(self.cal_ax)
        for item in self.cal_tree.get_children():
            self.cal_tree.delete(item)

        lim = self.cfg.get("limits", {})
        pos0_max = float(lim.get("pos0_max_ohm", 0.25))
        step_min = float(lim.get("step_min_ohm", 0.15))
        cl_tol = float(lim.get("cl_tol_pct", 10.0))

        if mode in ("DMM All", "R9", "R11"):
            show_bank = "R11" if mode == "R11" else "R9"
            vals = self.r11_data if show_bank == "R11" else self.r9_data
            title = "DMM All (R9 → R11 → Z11) · Static DMM Probe" if mode == "DMM All" else f"{show_bank} Load Bank"
            self.lbl_cal_title.configure(text=title)
            if vals:
                ev = evaluate_resistor_sweep(vals, pos0_max=pos0_max, step_min=step_min)
                self.cal_ax.plot(range(len(vals)), vals, color="#3b82f6", linewidth=2, label=show_bank)
                if mode == "DMM All" and self.r11_data:
                    self.cal_ax.plot(range(len(self.r11_data)), self.r11_data, color="#10b981", linewidth=1.6, linestyle="--", label="R11")
                    self.cal_ax.legend(facecolor=BG_CARD, edgecolor=BORDER, labelcolor=TEXT_MAIN, fontsize=8)
                self.cal_ax.set_xlabel("Position (0–63)", color=TEXT_MUTED, fontsize=8)
                self.cal_ax.set_ylabel("Ohms (Ω)", color=TEXT_MUTED, fontsize=8)
                fault_txt = f" | Fault: {ev['faulty_bits'][0]}" if ev["faulty_bits"] else ""
                self.lbl_metrics.configure(text=f"{show_bank} Pos0: {ev['pos0']:.3f} Ω | Max: {ev['max_val']:.3f} Ω | Avg Δ: {ev['avg_step']:.3f} Ω{fault_txt}")
                for r in ev["rows"]:
                    d_str = "—" if r["delta"] is None else f"{r['delta']:.3f}"
                    self.cal_tree.insert("", "end", values=(f"{r['pos']:.3f}", f"{r['ohms']:.3f} Ω", d_str, r["status"]))
            else:
                self._draw_empty_placeholder(self.cal_ax, "No calibration data yet — click Run Calibration to start")
                self.lbl_metrics.configure(text="Click Run Calibration to start (Auto-saves only when ALL PASS).")
        elif mode == "Z11":
            self.lbl_cal_title.configure(text="Z11 Zener Bank · Port 402 (6 → 1)")
            if self.z11_data:
                ev_z = evaluate_zener_sweep(self.z11_data, tol_pct=float(lim.get("zener_tol_pct", 10.0)))
                xs = [f"Z{r['idx']}" for r in ev_z["rows"]]
                ys = [r["volts"] for r in ev_z["rows"]]
                self.cal_ax.bar(xs, ys, color="#3b82f6", width=0.5)
                self.cal_ax.set_ylabel("Voltage (V)", color=TEXT_MUTED, fontsize=8)
                self.lbl_metrics.configure(text=f"Z11 Status: {ev_z['status']} | Z6={ys[0]:.3f}V → Z1={ys[-1]:.3f}V")
                for r in ev_z["rows"]:
                    self.cal_tree.insert("", "end", values=(f"Z{r['idx']}", f"{r['volts']:.4f} V", f"Nom {r['nominal']:.1f} V", r["status"]))
            else:
                self._draw_empty_placeholder(self.cal_ax, "No Z11 data yet — click Run Calibration to start")
                self.lbl_metrics.configure(text="Click Run Calibration to start Z11 sweep.")
        elif mode in ("LCR All", "C11", "L11"):
            show_c = mode in ("LCR All", "C11")
            rows = self.c11_data if show_c else self.l11_data
            comp = "C11" if show_c else "L11"
            self.lbl_cal_title.configure(text="LCR All (C11 → L11) · E4980A" if mode == "LCR All" else f"{comp} Bank · E4980A")
            if rows:
                ev_cl = evaluate_cl_sweep(comp, rows, tol_pct=cl_tol)
                xs = [f"Slot {r['slot']} ({r['key']})" for r in ev_cl["rows"]]
                ys = [r["measured"] for r in ev_cl["rows"]]
                self.cal_ax.bar(xs, ys, color="#10b981" if show_c else "#f59e0b", width=0.45)
                self.cal_ax.set_ylabel("uF" if show_c else "uH", color=TEXT_MUTED, fontsize=8)
                self.lbl_metrics.configure(text=f"{comp} Status: {ev_cl['status']} | " + ", ".join(f"{r['measured']}{r['unit']}" for r in ev_cl["rows"]))
                for r in ev_cl["rows"]:
                    self.cal_tree.insert("", "end", values=(f"Slot {r['slot']}", f"{r['measured']} {r['unit']}", f"Nom {r['nominal']} ({r['err_pct']:+.1f}%)", r["status"]))
            else:
                self._draw_empty_placeholder(self.cal_ax, f"No {comp} data yet — click Run Calibration to start")
                self.lbl_metrics.configure(text=f"Connect E4980A probes and click Run Calibration for {mode}.")

        self.cal_fig.tight_layout()
        self.cal_canvas.draw_idle()

    def _handle_live_cal_step(self, stage_name: str, cur: int, tot: int, val) -> None:
        pct = int((cur / max(1, tot)) * 100)
        self.lbl_cal_prog.configure(text=f"{stage_name}: {cur}/{tot}")
        self.cal_progress.configure(value=pct)

        if val is not None and stage_name in self._live_cal_buffers:
            buf = self._live_cal_buffers[stage_name]
            buf.append(val)
            if stage_name in ("R9", "R11"):
                self.lbl_metrics.configure(
                    text=f"{stage_name} Pos {cur - 1}: {float(val):.3f} Ω  ({cur}/{tot})"
                )
            elif stage_name == "Z11":
                z_idx = max(1, 7 - len(buf))
                self.lbl_metrics.configure(
                    text=f"Z11 Z{z_idx}: {float(val):.4f} V  ({cur}/{tot})"
                )
            elif isinstance(val, dict):
                unit = val.get("unit", "uF" if stage_name == "C11" else "uH")
                self.lbl_metrics.configure(
                    text=f"{stage_name} Slot {val.get('slot', cur)}: {val.get('measured')} {unit}  ({cur}/{tot})"
                )
        self._draw_live_cal(stage_name, force=(cur == tot))

    def _draw_live_cal(self, stage_name: str, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_live_cal_draw) < 0.08:
            return
        self._last_live_cal_draw = now

        self._style_axis(self.cal_ax)
        if stage_name in ("R9", "R11"):
            mode = self.cal_mode.get()
            if mode == "R11":
                banks = ["R11"]
            elif mode == "R9":
                banks = ["R9"]
            else:
                banks = ["R9", "R11"]
            colors = {"R9": "#3b82f6", "R11": "#10b981"}
            plotted = False
            for bank in banks:
                ys = self._live_cal_buffers.get(bank) or []
                if not ys:
                    continue
                self.cal_ax.plot(
                    range(len(ys)), ys, color=colors[bank], linewidth=2, label=bank
                )
                plotted = True
            if plotted and len(banks) > 1:
                self.cal_ax.legend(
                    facecolor=BG_CARD, edgecolor=BORDER, labelcolor=TEXT_MAIN, fontsize=8
                )
            self.cal_ax.set_xlabel("Position (0–63)", color=TEXT_MUTED, fontsize=8)
            self.cal_ax.set_ylabel("Ohms (Ω)", color=TEXT_MUTED, fontsize=8)
        elif stage_name == "Z11":
            vals = self._live_cal_buffers.get("Z11") or []
            xs = [f"Z{6 - i}" for i in range(len(vals))]
            self.cal_ax.bar(xs, vals, color="#3b82f6", width=0.5)
            self.cal_ax.set_ylabel("Voltage (V)", color=TEXT_MUTED, fontsize=8)
        elif stage_name in ("C11", "L11"):
            items = self._live_cal_buffers.get(stage_name) or []
            xs = [f"Slot {it.get('slot', i + 1)} ({it.get('key', '')})" for i, it in enumerate(items)]
            ys = [float(it.get("measured", 0.0)) for it in items]
            self.cal_ax.bar(
                xs, ys, color="#10b981" if stage_name == "C11" else "#f59e0b", width=0.45
            )
            self.cal_ax.set_ylabel("uF" if stage_name == "C11" else "uH", color=TEXT_MUTED, fontsize=8)
        self.cal_canvas.draw_idle()

    def _on_run_cal(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "A test is already running. Click Stop first.")
            return
        self._reset_clean_done = False

        mode = self.cal_mode.get()
        is_lcr = mode in ("LCR All", "C11", "L11")
        is_live = not bool(self.cfg.get("simulate", False))
        need_lcr_pre_reset = is_lcr and is_live
        need_2w_null = (
            self.cfg.get("wire_mode") == "2W"
            and self.cfg.get("dmm_model") == "34401A"
            and mode in ("DMM All", "R9", "R11")
        )

        # Pre-LCR Safety Gate (protect E4980A front-end from DC bias)
        if need_lcr_pre_reset:
            ok = messagebox.askokcancel(
                "Pre-LCR Safety Gate (E4980A)",
                "E4980A SAFETY CHECK:\n"
                "1. Ensure power / Zener Bias is OFF and DMM probes are disconnected.\n"
                "2. Connect the 4-terminal E4980A LCR probes (Open/Short corrected).\n\n"
                "Click OK to start LCR calibration.",
            )
            if not ok:
                return

        if need_2w_null:
            if not messagebox.askokcancel("2W Probe Null", "Short the DMM probes for 2-Wire Null, then click OK."):
                return

        if mode == "Z11" and self.cfg.get("pause_before_z11", False) and is_live:
            if not messagebox.askokcancel("Zener Bias Check", "Ensure Zener Bias is turned ON for Z11, then click OK."):
                return

        self.cancel_event.clear()
        self._set_run_controls(running=True)
        self.cal_progress.configure(value=0)
        self.lbl_cal_status.configure(text="PRE-TEST CHECK...", fg=AMBER)
        self._start_elapsed_timer(self.lbl_cal_elapsed)

        self._live_cal_buffers = {"R9": [], "R11": [], "Z11": [], "C11": [], "L11": []}
        self._last_live_cal_draw = 0.0
        self._style_axis(self.cal_ax)
        self.cal_canvas.draw_idle()
        for item in self.cal_tree.get_children():
            self.cal_tree.delete(item)

        def _stage(stage_name: str, cur: int, tot: int, val=None) -> None:
            self._safe_after(0, lambda s=stage_name, c=cur, t=tot, v=val: self._handle_live_cal_step(s, c, t, v))

        def _prompt_before_z11() -> bool:
            if not (self.cfg.get("pause_before_z11", False) and is_live):
                return True
            return self._prompt_operator(
                "Zener Bias Check",
                "Ensure Zener Bias is turned ON for Z11, then click OK.",
            )

        def _worker() -> None:
            try:
                ok_conn, conn_msg = self._pretest_equipment_check(needs_dmm=not is_lcr, needs_lcr=is_lcr)
                if not ok_conn:
                    self._play_completion_sound(passed=False)
                    self._safe_after(0, lambda m=conn_msg: (
                        self.lbl_cal_status.configure(text="CONN FAIL", fg=ROSE),
                        messagebox.showerror("Pre-Test Equipment Check Failed", m),
                    ))
                    return

                if self.cancel_event.is_set():
                    self._safe_after(0, lambda: self.lbl_cal_status.configure(text="STOPPED", fg=ROSE))
                    self._play_completion_sound(passed=False)
                    return

                if need_lcr_pre_reset:
                    failed = self.scu.safe_reset_all()
                    if failed:
                        raise RuntimeError(
                            "Pre-LCR safe reset failed: " + ", ".join(failed)
                        )
                if need_2w_null:
                    self.dmm.perform_2w_null()
                    if not self._prompt_operator(
                        "2W NULL Complete",
                        "2W NULL complete. Reconnect DMM leads to the test jig, then click OK to start sweep.",
                    ):
                        self._safe_after(0, lambda: self.lbl_cal_status.configure(text="STOPPED", fg=ROSE))
                        self._play_completion_sound(passed=False)
                        return

                self._safe_after(0, lambda: self.lbl_cal_status.configure(text="RUNNING...", fg=AMBER))
                cdir = self._resolve_dir("calibration_dir", "calibration")
                rdir = self._resolve_dir("reports_dir", "Reports")
                lim = self.cfg.get("limits", {})

                if mode == "DMM All":
                    res = run_dmm_all_calibration(
                        self.scu, self.dmm, self.cfg,
                        cancel_event=self.cancel_event,
                        stage_cb=_stage,
                        before_z11_cb=_prompt_before_z11,
                    )
                    if res.get("all_passed"):
                        if len(res["r9"]) == 64:
                            self.r9_data = res["r9"]
                        if len(res["r11"]) == 64:
                            self.r11_data = res["r11"]
                        if len(res["z11"]) == 6:
                            self.z11_data = res["z11"]
                    self._safe_after(0, lambda r=res: self._handle_group_outcome("DMM All", r, cdir, rdir))

                elif mode == "LCR All":
                    res = run_lcr_all_calibration(self.scu, self.lcr, self.cfg, cancel_event=self.cancel_event, stage_cb=_stage)
                    if res.get("all_passed"):
                        if len(res["c11"]) == 3:
                            self.c11_data = res["c11"]
                        if len(res["l11"]) == 3:
                            self.l11_data = res["l11"]
                    self._safe_after(0, lambda r=res: self._handle_group_outcome("LCR All", r, cdir, rdir))

                elif mode in ("R9", "R11"):
                    vals = run_resistor_calibration(
                        self.scu, self.dmm, bank=mode, wire_mode=self.cfg.get("wire_mode", "4W"),
                        settling_delay_ms=int(self.cfg.get("settling_delay_ms", 100)),
                        pos0_max=float(lim.get("pos0_max_ohm", 0.25)),
                        step_min=float(lim.get("step_min_ohm", 0.15)),
                        cancel_event=self.cancel_event,
                        progress_cb=lambda c, t, v: _stage(mode, c, t, v),
                        sim_step_delay_ms=int(self.cfg.get("sim_step_delay_ms", 80)),
                    )
                    if self.cancel_event.is_set():
                        self._safe_after(0, lambda: self.lbl_cal_status.configure(text="STOPPED", fg=ROSE))
                        self._play_completion_sound(passed=False)
                        return
                    ev = evaluate_resistor_sweep(vals, pos0_max=float(lim.get("pos0_max_ohm", 0.25)), step_min=float(lim.get("step_min_ohm", 0.15)))
                    if ev["status"] == "PASS" and len(vals) == 64:
                        if mode == "R9":
                            self.r9_data = vals
                        else:
                            self.r11_data = vals
                    self._safe_after(0, lambda: self._handle_single_outcome(mode, ev["status"] == "PASS", ev.get("faulty_bits", []), cdir))

                elif mode == "Z11":
                    z_res = run_zener_calibration(
                        self.scu, self.dmm, settling_delay_ms=int(self.cfg.get("settling_delay_ms", 100)),
                        tol_pct=float(lim.get("zener_tol_pct", 10.0)), cancel_event=self.cancel_event,
                        progress_cb=lambda c, t, v: _stage("Z11", c, t, v),
                        sim_step_delay_ms=int(self.cfg.get("sim_step_delay_ms", 80)),
                    )
                    if self.cancel_event.is_set():
                        self._safe_after(0, lambda: self.lbl_cal_status.configure(text="STOPPED", fg=ROSE))
                        self._play_completion_sound(passed=False)
                        return
                    ev = evaluate_zener_sweep(z_res, tol_pct=float(lim.get("zener_tol_pct", 10.0)))
                    if ev["status"] == "PASS" and len(z_res) == 6:
                        self.z11_data = z_res
                    self._safe_after(0, lambda: self._handle_single_outcome("Z11", ev["status"] == "PASS", ev["issues"], cdir))

                elif mode == "C11":
                    c_res = run_c11_calibration(
                        self.scu, self.lcr, settling_delay_ms=int(self.cfg.get("lcr_settling_delay_ms", 150)),
                        tol_pct=float(lim.get("cl_tol_pct", 10.0)), cancel_event=self.cancel_event,
                        progress_cb=lambda c, t, v: _stage("C11", c, t, v),
                        sim_step_delay_ms=int(self.cfg.get("sim_step_delay_ms", 80)),
                    )
                    if self.cancel_event.is_set():
                        self._safe_after(0, lambda: self.lbl_cal_status.configure(text="STOPPED", fg=ROSE))
                        self._play_completion_sound(passed=False)
                        return
                    ev = evaluate_cl_sweep("C11", c_res, tol_pct=float(lim.get("cl_tol_pct", 10.0)))
                    if ev["status"] == "PASS" and len(c_res) == 3:
                        self.c11_data = c_res
                    self._safe_after(0, lambda: self._handle_single_outcome("C11", ev["status"] == "PASS", ev["issues"], cdir))

                elif mode == "L11":
                    l_res = run_l11_calibration(
                        self.scu, self.lcr, settling_delay_ms=int(self.cfg.get("lcr_settling_delay_ms", 150)),
                        tol_pct=float(lim.get("cl_tol_pct", 10.0)), cancel_event=self.cancel_event,
                        progress_cb=lambda c, t, v: _stage("L11", c, t, v),
                        sim_step_delay_ms=int(self.cfg.get("sim_step_delay_ms", 80)),
                    )
                    if self.cancel_event.is_set():
                        self._safe_after(0, lambda: self.lbl_cal_status.configure(text="STOPPED", fg=ROSE))
                        self._play_completion_sound(passed=False)
                        return
                    ev = evaluate_cl_sweep("L11", l_res, tol_pct=float(lim.get("cl_tol_pct", 10.0)))
                    if ev["status"] == "PASS" and len(l_res) == 3:
                        self.l11_data = l_res
                    self._safe_after(0, lambda: self._handle_single_outcome("L11", ev["status"] == "PASS", ev["issues"], cdir))

            except Exception as exc:
                self._log_async(f"Calibration error: {exc}")
                self._play_completion_sound(passed=False)
                self._safe_after(0, lambda e=exc: (
                    self._set_status_error("lbl_cal_status"),
                    messagebox.showerror("Error", str(e)),
                ))
            finally:
                self._safe_after(0, self._finish_cal_ui)

        self.worker_thread = threading.Thread(target=_worker, daemon=True)
        self.worker_thread.start()

    def _handle_group_outcome(self, group: str, res: dict, cdir: Path, rdir: Path) -> None:
        if res.get("cancelled"):
            self.lbl_cal_status.configure(text="STOPPED", fg=ROSE)
            self._play_completion_sound(passed=False)
            return
        if res["all_passed"]:
            try:
                if group == "DMM All":
                    write_resistor_cal(cdir / "R9.txt", self.r9_data)
                    write_resistor_cal(cdir / "R11.txt", self.r11_data)
                    write_zener_cal(cdir / "Z11.txt", self.z11_data)
                else:
                    write_c11(cdir / "C11.txt", [r["measured"] for r in self.c11_data])
                    write_l11(cdir / "L11.txt", [int(round(r["measured"])) for r in self.l11_data])
                xlsx = generate_excel_report(
                    output_dir=rdir, config=self.cfg, r9_values=self.r9_data or None, r11_values=self.r11_data or None,
                    z11_rows=self.z11_data or None, c11_rows=self.c11_data or None, l11_rows=self.l11_data or None,
                    verify_result=self.verify_result,
                )
            except Exception as exc:
                self._append_log(f"{group} save/export error: {exc}")
                self._set_status_error("lbl_cal_status")
                self._play_completion_sound(passed=False)
                messagebox.showerror("Save/Export Failed", f"{group} passed, but saving files failed:\n\n{exc}")
                return
            self.last_cal_report_path = Path(xlsx)
            self.lbl_cal_status.configure(text="ALL PASS · AUTO-SAVED", fg=GREEN)
            self._append_log(f"{group} ALL PASS -> Auto-saved .txt & Excel: {xlsx.name}")
            self._play_completion_sound(passed=True)
            messagebox.showinfo("ALL PASS — Auto-Saved", f"{group} passed all checks!\nCalibration .txt files and Excel report saved:\n{xlsx}")
        else:
            self.lbl_cal_status.configure(text="REVIEW NEEDED (NOT SAVED)", fg=AMBER)
            issues_txt = "\n".join(f"• {x}" for x in res["issues"]) or "• Readings out of tolerance."
            self._append_log(f"{group} FAIL/WARN -> .txt NOT overwritten. Issues: {res['issues']}")
            self._play_completion_sound(passed=False)
            messagebox.showwarning(
                f"{group} — Review Required",
                f"Existing .txt files were NOT overwritten due to warnings/errors:\n\n{issues_txt}\n\n"
                "Review the chart/table first, or click 'Save .txt' manually to save anyway.",
            )

    def _handle_single_outcome(self, bank: str, passed: bool, issues: List[str], cdir: Path) -> None:
        if passed:
            try:
                if not self._write_single_txt(bank, cdir):
                    raise RuntimeError(f"No in-memory data available to save {bank}.txt.")
            except Exception as exc:
                self._append_log(f"{bank} save error: {exc}")
                self._set_status_error("lbl_cal_status")
                self._play_completion_sound(passed=False)
                messagebox.showerror("Save Failed", f"Could not save {bank}.txt:\n\n{exc}")
                return
            self.last_cal_report_path = cdir / f"{bank}.txt"
            self.lbl_cal_status.configure(text=f"{bank} PASS · AUTO-SAVED", fg=GREEN)
            self._append_log(f"{bank} PASS -> Auto-saved {bank}.txt")
            self._play_completion_sound(passed=True)
        else:
            self.lbl_cal_status.configure(text=f"{bank} WARN/FAIL (NOT SAVED)", fg=AMBER)
            msg = "\n".join(f"• {x}" for x in issues) or "• Readings exceeded tolerance limits."
            self._play_completion_sound(passed=False)
            messagebox.showwarning(f"{bank} — Review Required", f"{bank}.txt was NOT overwritten:\n\n{msg}")

    def _write_single_txt(self, bank: str, cdir: Path) -> bool:
        if bank == "R9" and self.r9_data:
            write_resistor_cal(cdir / "R9.txt", self.r9_data)
        elif bank == "R11" and self.r11_data:
            write_resistor_cal(cdir / "R11.txt", self.r11_data)
        elif bank == "Z11" and self.z11_data:
            write_zener_cal(cdir / "Z11.txt", self.z11_data)
        elif bank == "C11" and self.c11_data:
            write_c11(cdir / "C11.txt", [r["measured"] for r in self.c11_data])
        elif bank == "L11" and self.l11_data:
            write_l11(cdir / "L11.txt", [int(round(r["measured"])) for r in self.l11_data])
        else:
            return False
        return True

    def _force_save_txt(self) -> None:
        mode = self.cal_mode.get()
        cdir = self._resolve_dir("calibration_dir", "calibration")
        if mode == "DMM All":
            banks = ("R9", "R11", "Z11")
        elif mode == "LCR All":
            banks = ("C11", "L11")
        else:
            banks = (mode,)

        written: List[str] = []
        skipped: List[str] = []
        for bank in banks:
            try:
                if self._write_single_txt(bank, cdir):
                    written.append(f"{bank}.txt")
                else:
                    skipped.append(f"{bank}.txt")
            except Exception as exc:
                self._append_log(f"{mode} save error for {bank}: {exc}")
                self._set_status_error("lbl_cal_status")
                self._play_completion_sound(passed=False)
                already = f"\n\nAlready saved: {', '.join(written)}" if written else ""
                messagebox.showerror("Save Failed", f"Could not save {bank}.txt:\n\n{exc}{already}")
                return

        if not written:
            self._append_log(f"Save .txt skipped: no in-memory data for {', '.join(skipped)}.")
            self._set_status_error("lbl_cal_status")
            messagebox.showwarning("Nothing Saved", "No in-memory data available to save:\n" + "\n".join(skipped))
            return

        saved_txt = ", ".join(written)
        if skipped:
            self._append_log(f"Saved {saved_txt}; skipped empty banks: {', '.join(skipped)}")
            self.lbl_cal_status.configure(text="SAVED (PARTIAL)", fg=AMBER)
            messagebox.showwarning(
                "Partially Saved",
                f"Saved (with auto-backup) to:\n{cdir}\n\nWritten: {saved_txt}\nSkipped (empty): {', '.join(skipped)}",
            )
            return

        self._append_log(f"Saved {saved_txt} to {cdir}")
        messagebox.showinfo("Saved", f"{saved_txt} saved (with auto-backup) to:\n{cdir}")

    def _finish_cal_ui(self) -> None:
        self._stop_elapsed_timer(record=True)
        self._set_run_controls(running=False)
        self._refresh_cal_view()

    def _export_excel(self) -> None:
        try:
            out = generate_excel_report(
                output_dir=self._resolve_dir("reports_dir", "Reports"),
                config=self.cfg,
                r9_values=self.r9_data or None,
                r11_values=self.r11_data or None,
                z11_rows=self.z11_data or None,
                c11_rows=self.c11_data or None,
                l11_rows=self.l11_data or None,
                verify_result=self.verify_result,
            )
        except Exception as exc:
            self._append_log(f"Excel report export error: {exc}")
            self._set_status_error("lbl_cal_status", "lbl_v_status")
            self._play_completion_sound(passed=False)
            messagebox.showerror("Export Failed", f"Could not export Excel report:\n\n{exc}")
            return
        self.last_cal_report_path = Path(out)
        self.last_verify_report_path = Path(out)
        self._append_log(f"Excel report exported -> {out}")
        messagebox.showinfo("Excel Report", f"Excel report (with charts) saved:\n{out}")

    # ---- PAGE 2: VERIFY ----
    def _build_verify_page(self) -> None:
        page = tk.Frame(self.container, bg=BG_DARK)
        self.pages["verify"] = page

        top = tk.Frame(page, bg=BG_DARK)
        top.pack(fill="x", pady=(0, 12))

        seg = tk.Frame(top, bg=BG_CARD, padx=3, pady=3)
        seg.pack(side="left")
        verify_target_tooltips = {
            "R9": "Verify the R9 resistor bank against calibration/R9.txt.",
            "R11": "Verify the R11 resistor bank against calibration/R11.txt.",
            "Z11": "Verify the Z11 Zener bank against calibration/Z11.txt.",
        }
        self.v_seg_btns: Dict[str, tk.Button] = {}
        for t in ("R9", "R11", "Z11"):
            b = tk.Button(
                seg, text=t, command=lambda x=t: self._select_verify_target(x),
                bg=ACCENT if t == "R9" else BG_CARD, fg="#ffffff" if t == "R9" else TEXT_MUTED,
                relief="flat", padx=14, pady=4, font=("Segoe UI", 9, "bold"), cursor="hand2"
            )
            b.pack(side="left", padx=1)
            self.v_seg_btns[t] = b
            ToolTip(b, verify_target_tooltips[t])

        act = tk.Frame(top, bg=BG_DARK)
        act.pack(side="right")
        self.btn_run_verify = tk.Button(
            act, text="Run Verify", command=self._on_run_verify,
            bg=ACCENT, fg="#ffffff", relief="flat", padx=14, pady=5, font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.btn_run_verify.pack(side="left", padx=4)
        ToolTip(self.btn_run_verify, "Start verification of the selected target against its reference .txt file.")
        self.btn_stop_verify = tk.Button(
            act, text="Stop", command=self._on_stop_run, state="disabled",
            bg=STOP_DISABLED_BG, fg=STOP_DISABLED_FG, disabledforeground=STOP_DISABLED_FG,
            relief="flat", padx=14, pady=5, font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.btn_stop_verify.pack(side="left", padx=4)
        ToolTip(self.btn_stop_verify, "Request a graceful stop of the current verification run.")
        self.btn_dump_verify = tk.Button(
            act, text="Dump .txt", command=self._save_verify_dump, bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_dump_verify.pack(side="left", padx=4)
        ToolTip(self.btn_dump_verify, "Save the raw verification measurements as a '<target> dump.txt' file.")
        self.btn_export_verify_xlsx = tk.Button(
            act, text="Export .xlsx", command=self._export_excel, bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_export_verify_xlsx.pack(side="left", padx=(4, 0))
        ToolTip(self.btn_export_verify_xlsx, "Export the current verification and calibration data to an Excel report.")
        self.btn_open_verify_folder = tk.Button(
            act, text="Open Folder", command=lambda: self._open_path(self._resolve_dir("reports_dir", "Reports")),
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_open_verify_folder.pack(side="left", padx=4)
        ToolTip(self.btn_open_verify_folder, "Open the Reports folder in Windows Explorer.")
        self.btn_open_verify_report = tk.Button(
            act, text="Open Report", command=lambda: self._open_latest_report(self.last_verify_report_path),
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        self.btn_open_verify_report.pack(side="left", padx=(4, 0))
        ToolTip(self.btn_open_verify_report, "Open the latest verification report or dump file.")

        card = tk.Frame(page, bg=BG_CARD, padx=18, pady=14, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="both", expand=True)

        hdr = tk.Frame(card, bg=BG_CARD)
        hdr.pack(fill="x")
        self.lbl_v_title = tk.Label(hdr, text="Verify R9 against R9.txt", bg=BG_CARD, fg="#ffffff", font=("Segoe UI", 11, "bold"))
        self.lbl_v_title.pack(side="left")
        self.lbl_v_status = tk.Label(hdr, text="READY", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9, "bold"))
        self.lbl_v_status.pack(side="right")
        self.lbl_v_elapsed = tk.Label(hdr, text="Elapsed 00:00", bg=BG_CARD, fg=TEXT_MUTED, font=("Consolas", 9))
        self.lbl_v_elapsed.pack(side="right", padx=(0, 12))

        self.v_fig = Figure(figsize=(7, 2.5), dpi=100, facecolor=BG_CARD)
        self.v_ax = self.v_fig.add_subplot(111)
        self.v_canvas = FigureCanvasTkAgg(self.v_fig, master=card)
        self.v_canvas.get_tk_widget().pack(fill="both", expand=True, pady=(8, 8))

        self.v_tree = ttk.Treeview(card, columns=("pos", "ref", "meas", "err_pct", "status"), show="headings", height=7)
        for col, text in [("pos", "Pos"), ("ref", "RefVal"), ("meas", "Measured"), ("err_pct", "Err %"), ("status", "Status")]:
            self.v_tree.heading(col, text=text)
            self.v_tree.column(col, width=110, anchor="center")
        self.v_tree.pack(fill="x")

    def _render_empty_verify_chart(self) -> None:
        self._style_axis(self.v_ax)
        self._draw_empty_placeholder(self.v_ax, "No verification data yet — click Run Verify to start")
        self.v_fig.tight_layout()
        self.v_canvas.draw_idle()

    def _select_verify_target(self, target: str) -> None:
        if self._is_busy():
            return
        self.verify_target.set(target)
        for k, b in self.v_seg_btns.items():
            b.configure(bg=ACCENT if k == target else BG_CARD, fg="#ffffff" if k == target else TEXT_MUTED)
        self.lbl_v_title.configure(text=f"Verify {target} against {target}.txt")

    def _on_run_verify(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "A test is already running. Click Stop first.")
            return
        self._reset_clean_done = False
        t = self.verify_target.get()
        cdir = self._resolve_dir("calibration_dir", "calibration")
        ref_file = cdir / f"{t}.txt"
        try:
            if ref_file.exists():
                ref_rows = read_zener_cal(ref_file) if t == "Z11" else read_resistor_cal(ref_file)
            elif t == "R9" and self.r9_data:
                ref_rows = list(enumerate(self.r9_data))
            elif t == "R11" and self.r11_data:
                ref_rows = list(enumerate(self.r11_data))
            elif t == "Z11" and self.z11_data:
                ref_rows = list(self.z11_data)
            else:
                messagebox.showwarning("Missing Reference", f"Reference file {ref_file} not found. Run Calibrate {t} first.")
                return
        except Exception as exc:
            self._append_log(f"Verify reference load error: {exc}")
            self._set_status_error("lbl_v_status")
            messagebox.showerror(
                "Reference File Error",
                f"Could not load reference file:\n{ref_file}\n\n{exc}",
            )
            return

        wire_mode = self.cfg.get("wire_mode", "4W")
        need_2w_null = (
            wire_mode == "2W"
            and self.cfg.get("dmm_model") == "34401A"
            and t in ("R9", "R11")
        )
        if need_2w_null:
            if not messagebox.askokcancel("2W Probe Null", "Short the DMM probes for 2-Wire Null, then click OK."):
                return

        self.cancel_event.clear()
        self._set_run_controls(running=True)
        self.lbl_v_status.configure(text="PRE-TEST CHECK...", fg=AMBER)
        self._start_elapsed_timer(self.lbl_v_elapsed)

        self._live_verify_rows = []
        self._last_live_verify_draw = 0.0
        self._style_axis(self.v_ax)
        self.v_canvas.draw_idle()
        for item in self.v_tree.get_children():
            self.v_tree.delete(item)

        def _v_stage(stage_name: str, cur: int, tot: int, row) -> None:
            self._safe_after(0, lambda s=stage_name, c=cur, t=tot, r=row: self._handle_live_verify_step(s, c, t, r))

        def _worker() -> None:
            try:
                ok_conn, conn_msg = self._pretest_equipment_check(needs_dmm=True, needs_lcr=False)
                if not ok_conn:
                    self._play_completion_sound(passed=False)
                    self._safe_after(0, lambda m=conn_msg: (
                        self.lbl_v_status.configure(text="CONN FAIL", fg=ROSE),
                        messagebox.showerror("Pre-Test Equipment Check Failed", m),
                    ))
                    return

                if self.cancel_event.is_set():
                    self._safe_after(0, lambda: self.lbl_v_status.configure(text="STOPPED", fg=ROSE))
                    self._play_completion_sound(passed=False)
                    return

                if need_2w_null:
                    self.dmm.perform_2w_null()
                    if not self._prompt_operator(
                        "2W NULL Complete",
                        "2W NULL complete. Reconnect DMM leads to the test jig, then click OK to start sweep.",
                    ):
                        self._safe_after(0, lambda: self.lbl_v_status.configure(text="STOPPED", fg=ROSE))
                        self._play_completion_sound(passed=False)
                        return

                self._safe_after(0, lambda: self.lbl_v_status.configure(text="RUNNING...", fg=AMBER))
                res = run_verification(
                    self.scu, self.dmm, target=t, ref_rows=ref_rows,
                    wire_mode=wire_mode,
                    settling_delay_ms=int(self.cfg.get("settling_delay_ms", 100)),
                    tol_pct=float(self.cfg.get("limits", {}).get("verify_tol_pct", 2.0)),
                    cancel_event=self.cancel_event,
                    sim_step_delay_ms=int(self.cfg.get("sim_step_delay_ms", 80)),
                    progress_cb=lambda c, tot, r, target=t: _v_stage(target, c, tot, r),
                )
                if self.cancel_event.is_set():
                    self._safe_after(0, lambda: self.lbl_v_status.configure(text="STOPPED", fg=ROSE))
                    self._play_completion_sound(passed=False)
                    return
                self.verify_result = res
                self._play_completion_sound(passed=(res["status"] == "PASS"))
                self._safe_after(0, self._render_verify)
            except Exception as exc:
                self._log_async(f"Verification error: {exc}")
                self._play_completion_sound(passed=False)
                self._safe_after(0, lambda e=exc: (
                    self._set_status_error("lbl_v_status"),
                    messagebox.showerror("Error", str(e)),
                ))
            finally:
                self._safe_after(0, self._finish_verify_ui)

        self.worker_thread = threading.Thread(target=_worker, daemon=True)
        self.worker_thread.start()

    def _finish_verify_ui(self) -> None:
        self._stop_elapsed_timer(record=True)
        self._set_run_controls(running=False)

    def _handle_live_verify_step(self, stage_name: str, cur: int, tot: int, row) -> None:
        self.lbl_v_status.configure(text=f"RUNNING {stage_name} {cur}/{tot}...", fg=AMBER)
        if isinstance(row, dict):
            self._live_verify_rows.append(row)
            iid = self.v_tree.insert(
                "", "end",
                values=(
                    row.get("pos"),
                    f"{float(row.get('ref', 0.0)):.3f}",
                    f"{float(row.get('meas', 0.0)):.3f}",
                    f"{float(row.get('err_pct', 0.0)):+.2f}%",
                    row.get("status", ""),
                ),
            )
            self.v_tree.see(iid)
        self._draw_live_verify(force=(cur == tot))

    def _draw_live_verify(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_live_verify_draw) < 0.08:
            return
        self._last_live_verify_draw = now

        self._style_axis(self.v_ax)
        rows = self._live_verify_rows
        if rows:
            xs = [r["pos"] for r in rows]
            ys = [r["err_pct"] for r in rows]
            color = GREEN if all(r.get("status") == "PASS" for r in rows) else ROSE
            self.v_ax.plot(xs, ys, color=color, linewidth=2)
            self.v_ax.set_ylabel("Error (%)", color=TEXT_MUTED, fontsize=8)
        self.v_canvas.draw_idle()

    def _render_verify(self) -> None:
        res = self.verify_result
        if not res:
            self._render_empty_verify_chart()
            return
        issues = res.get("issues") or []
        if res["status"] != "PASS" and issues:
            self.lbl_v_status.configure(
                text="FAIL · " + "; ".join(issues[:2]),
                fg=ROSE,
            )
        else:
            self.lbl_v_status.configure(
                text=f"Max {res['max_err_pct']:.2f}% · {res['status']}",
                fg=GREEN if res["status"] == "PASS" else ROSE,
            )
        for item in self.v_tree.get_children():
            self.v_tree.delete(item)
        for r in res["rows"]:
            self.v_tree.insert("", "end", values=(r["pos"], f"{r['ref']:.3f}", f"{r['meas']:.3f}", f"{r['err_pct']:+.2f}%", r["status"]))

        self._style_axis(self.v_ax)
        self.v_ax.plot([r["pos"] for r in res["rows"]], [r["err_pct"] for r in res["rows"]], color=GREEN if res["status"] == "PASS" else ROSE, linewidth=2)
        self.v_ax.set_ylabel("Error (%)", color=TEXT_MUTED, fontsize=8)
        self.v_fig.tight_layout()
        self.v_canvas.draw_idle()

    def _save_verify_dump(self) -> None:
        if not self.verify_result:
            messagebox.showwarning("No Data", "Run Verify first.")
            return
        t = self.verify_result["target"]
        out = self._resolve_dir("calibration_dir", "calibration") / f"{t} dump.txt"
        try:
            write_verify_dump(out, self.verify_result["rows"])
        except Exception as exc:
            self._append_log(f"Verification dump save error: {exc}")
            self._set_status_error("lbl_v_status")
            self._play_completion_sound(passed=False)
            messagebox.showerror("Save Failed", f"Could not save verification dump:\n{out}\n\n{exc}")
            return
        self.last_verify_report_path = Path(out)
        self._append_log(f"Saved verification dump -> {out}")
        messagebox.showinfo("Saved", f"Verification dump saved:\n{out}")

    # ---- PAGE 3: RESULTS (OPEN FOLDER & RECENT OUTPUTS) ----
    def _build_results_page(self) -> None:
        page = tk.Frame(self.container, bg=BG_DARK)
        self.pages["results"] = page

        top = tk.Frame(page, bg=BG_DARK)
        top.pack(fill="x", pady=(0, 12))
        tk.Label(top, text="Result Folders & Recent Files", bg=BG_DARK, fg="#ffffff", font=("Segoe UI", 11, "bold")).pack(side="left")

        btns = tk.Frame(top, bg=BG_DARK)
        btns.pack(side="right")
        btn_open_reports = tk.Button(
            btns, text="Open Reports (.xlsx)", command=lambda: self._open_path(self._resolve_dir("reports_dir", "Reports")),
            bg=ACCENT, fg="#ffffff", relief="flat", padx=12, pady=5, font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        btn_open_reports.pack(side="left", padx=4)
        ToolTip(btn_open_reports, "Open the Reports folder containing generated .xlsx Excel reports.")
        btn_open_cal = tk.Button(
            btns, text="Open Calibration (.txt)", command=lambda: self._open_path(self._resolve_dir("calibration_dir", "calibration")),
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        btn_open_cal.pack(side="left", padx=4)
        ToolTip(btn_open_cal, "Open the calibration folder containing saved .txt reference files.")
        btn_open_logs = tk.Button(
            btns, text="Open Logs (.log)", command=lambda: self._open_path(self._resolve_dir("logs_dir", "Logs")),
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        btn_open_logs.pack(side="left", padx=4)
        ToolTip(btn_open_logs, "Open the Logs folder containing daily .log session files.")
        btn_open_selected = tk.Button(
            btns, text="Open Selected File", command=self._on_open_selected_result,
            bg=BG_CARD, fg=TEXT_MAIN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9), cursor="hand2"
        )
        btn_open_selected.pack(side="left", padx=4)
        ToolTip(btn_open_selected, "Open the file currently selected in the results list.")
        btn_refresh = tk.Button(
            btns, text="Refresh", command=self._refresh_results_list,
            bg=BG_CARD, fg="#60a5fa", relief="flat", padx=12, pady=5, font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        btn_refresh.pack(side="left", padx=(4, 0))
        ToolTip(btn_refresh, "Rescan the Reports, Calibration and Logs folders and refresh the file list.")

        card = tk.Frame(page, bg=BG_CARD, padx=18, pady=14, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="both", expand=True)

        tk.Label(card, text="Double-click any file below to open it directly.", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 8))

        self.res_tree = ttk.Treeview(card, columns=("folder", "name", "size", "modified"), show="headings", height=16)
        for col, text, w in [
            ("folder", "Folder", 110),
            ("name", "File Name", 340),
            ("size", "Size", 90),
            ("modified", "Modified", 160),
        ]:
            self.res_tree.heading(col, text=text)
            self.res_tree.column(col, width=w, anchor="w" if col == "name" else "center")
        self.res_tree.pack(fill="both", expand=True)
        self.res_tree.bind("<Double-1>", self._on_open_selected_result)
        self._result_row_paths: Dict[str, Path] = {}

    def _refresh_results_list(self) -> None:
        for item in self.res_tree.get_children():
            self.res_tree.delete(item)
        self._result_row_paths.clear()

        entries: List[Tuple[float, int, str, Path]] = []
        for label, key, default in [
            ("Reports", "reports_dir", "Reports"),
            ("Calibration", "calibration_dir", "calibration"),
            ("Logs", "logs_dir", "Logs"),
        ]:
            folder = self._resolve_dir(key, default)
            try:
                if not folder.exists():
                    continue
                for p in folder.iterdir():
                    try:
                        if p.is_file() and p.suffix.lower() in (".xlsx", ".txt", ".log"):
                            st = p.stat()
                            entries.append((st.st_mtime, st.st_size, label, p))
                    except OSError:
                        continue
            except OSError as exc:
                self._append_log(f"Results scan skipped {folder}: {exc}")
                continue

        for mtime, size, label, p in sorted(entries, key=lambda x: x[0], reverse=True)[:100]:
            size_kb = f"{size / 1024:.1f} KB"
            mod_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
            iid = self.res_tree.insert("", "end", values=(label, p.name, size_kb, mod_str))
            self._result_row_paths[iid] = p

    def _on_open_selected_result(self, _event=None) -> None:
        sel = self.res_tree.selection()
        if not sel:
            return
        target = self._result_row_paths.get(sel[0])
        if target and target.suffix.lower() in (".xlsx", ".txt", ".log"):
            self._open_path(target)

    # ---- PAGE 4: SETTINGS ----
    def _build_settings_page(self) -> None:
        page = tk.Frame(self.container, bg=BG_DARK)
        self.pages["settings"] = page

        card = tk.Frame(page, bg=BG_CARD, padx=22, pady=16, highlightbackground=BORDER, highlightthickness=1)
        card.pack(anchor="n", pady=(8, 0))
        tk.Label(card, text="Station Settings", bg=BG_CARD, fg="#ffffff", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 10))

        self.cfg_vars: Dict[str, tk.StringVar] = {
            "operator_name": tk.StringVar(value=self.cfg.get("operator_name", "Lab Engineer")),
            "jig_id": tk.StringVar(value=self.cfg.get("jig_id", "LCT-STN-01")),
            "scu_address": tk.StringVar(value=self.cfg.get("scu_address", "GPIB0::9::INSTR")),
            "dmm_address": tk.StringVar(value=self.cfg.get("dmm_address", "GPIB0::23::INSTR")),
            "dmm_model": tk.StringVar(value=self.cfg.get("dmm_model", "34401A")),
            "wire_mode": tk.StringVar(value=self.cfg.get("wire_mode", "4W")),
            "lcr_address": tk.StringVar(value=self.cfg.get("lcr_address", "GPIB0::17::INSTR")),
            "lcr_c11_freq_hz": tk.StringVar(value=str(self.cfg.get("lcr_c11_freq_hz", 1000))),
            "lcr_l11_freq_hz": tk.StringVar(value=str(self.cfg.get("lcr_l11_freq_hz", 10000))),
            "calibration_dir": tk.StringVar(value=self.cfg.get("calibration_dir", "calibration")),
        }
        self.pause_z11_var = tk.BooleanVar(value=bool(self.cfg.get("pause_before_z11", False)))

        visa_keys = ("scu_address", "dmm_address", "lcr_address")
        live_visa = self._discover_visa_resources()
        self.visa_combos: Dict[str, ttk.Combobox] = {}
        fields = [
            ("Operator Name", "operator_name"),
            ("Station / Jig ID", "jig_id"),
            ("3499A SCU VISA", "scu_address"),
            ("DMM VISA", "dmm_address"),
            ("DMM Model (34401A / Fluke 8845A)", "dmm_model"),
            ("Wire Mode (4W / 2W)", "wire_mode"),
            ("E4980A LCR VISA", "lcr_address"),
            ("E4980A C11 Freq (Hz)", "lcr_c11_freq_hz"),
            ("E4980A L11 Freq (Hz)", "lcr_l11_freq_hz"),
            ("Calibration Folder", "calibration_dir"),
        ]
        for label, key in fields:
            r = tk.Frame(card, bg=BG_CARD, pady=3)
            r.pack(fill="x")
            tk.Label(r, text=label, bg=BG_CARD, fg=TEXT_MUTED, width=26, anchor="w", font=("Segoe UI", 9)).pack(side="left")
            if key in visa_keys:
                combo = ttk.Combobox(
                    r,
                    textvariable=self.cfg_vars[key],
                    values=self._build_visa_options(self.cfg_vars[key].get(), live_visa),
                    state="normal",
                    width=36,
                    font=("Consolas", 9),
                )
                combo.pack(side="left", expand=False)
                self.visa_combos[key] = combo
            elif key == "dmm_model":
                ttk.Combobox(
                    r,
                    textvariable=self.cfg_vars[key],
                    values=["34401A", "Fluke 8845A"],
                    state="readonly",
                    width=36,
                    font=("Segoe UI", 9),
                ).pack(side="left", expand=False)
            elif key == "wire_mode":
                ttk.Combobox(
                    r,
                    textvariable=self.cfg_vars[key],
                    values=["4W", "2W"],
                    state="readonly",
                    width=36,
                    font=("Segoe UI", 9),
                ).pack(side="left", expand=False)
            else:
                tk.Entry(r, textvariable=self.cfg_vars[key], width=38, bg=BG_INPUT, fg="#ffffff", insertbackground="#ffffff", relief="flat").pack(side="left", expand=False, ipady=3)

        chk_pause = tk.Checkbutton(
            card, text="Pause before Z11 (Manual Zener Bias check in LIVE mode)", variable=self.pause_z11_var,
            bg=BG_CARD, fg=TEXT_MAIN, selectcolor=BG_INPUT, activebackground=BG_CARD, activeforeground="#ffffff", font=("Segoe UI", 9)
        )
        chk_pause.pack(anchor="w", pady=(8, 4))
        ToolTip(chk_pause, "Pause and ask the operator to confirm Zener Bias is ON before the Z11 sweep in LIVE mode.")

        btn_row = tk.Frame(card, bg=BG_CARD, pady=8)
        btn_row.pack(fill="x")
        self.btn_scan_visa = tk.Button(
            btn_row, text="Scan VISA", command=self._on_scan_visa,
            bg=BG_INPUT, fg="#93c5fd", relief="flat", padx=10, pady=6,
            font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.btn_scan_visa.pack(side="left", padx=(0, 8))
        ToolTip(self.btn_scan_visa, "Scan live VISA resources and refresh the three VISA address dropdowns.")
        self.btn_test_idn = tk.Button(btn_row, text="Test *IDN? (All 3 Instruments)", command=self._test_idn, bg=BG_INPUT, fg=TEXT_MAIN, relief="flat", padx=14, pady=6, cursor="hand2")
        self.btn_test_idn.pack(side="left")
        ToolTip(self.btn_test_idn, "Query *IDN? on the SCU, DMM and LCR to verify live GPIB communication.")
        self.btn_save_config = tk.Button(btn_row, text="Save config.json", command=self._save_settings, bg=ACCENT, fg="#ffffff", relief="flat", padx=16, pady=6, font=("Segoe UI", 9, "bold"), cursor="hand2")
        self.btn_save_config.pack(side="right")
        ToolTip(self.btn_save_config, "Validate and save the current station settings to config.json.")

        tk.Frame(card, bg=BG_CARD, width=596, height=1).pack()

    def _discover_visa_resources(self) -> List[str]:
        """Return live VISA resource names, or an empty list if unavailable."""
        try:
            import pyvisa
            rm = pyvisa.ResourceManager()
            try:
                return [str(res) for res in rm.list_resources()]
            finally:
                try:
                    rm.close()
                except Exception:
                    pass
        except Exception:
            return []

    def _build_visa_options(self, current: str, live_resources: List[str]) -> List[str]:
        options: List[str] = []
        candidates = [current] + list(live_resources) + [f"GPIB0::{i}::INSTR" for i in range(1, 31)]
        for item in candidates:
            value = str(item).strip()
            if value and value not in options:
                options.append(value)
        return options

    def _on_scan_visa(self) -> None:
        live = self._discover_visa_resources()
        for key, combo in self.visa_combos.items():
            try:
                current = self.cfg_vars[key].get().strip()
                combo.configure(values=self._build_visa_options(current, live))
            except (tk.TclError, KeyError):
                pass
        summary = f"VISA scan -> {len(live)} live resource(s) found"
        if live:
            summary += ": " + ", ".join(live)
        self._append_log(summary + ".")

    def _test_idn(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "A calibration or verification run is currently active.")
            return
        self._reset_clean_done = False
        for attr in ("btn_pretest_top", "btn_test_idn"):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.configure(state="disabled")

        def _worker() -> None:
            ok = False
            msg = ""
            try:
                ok, msg = self._pretest_equipment_check(needs_dmm=True, needs_lcr=True)
            except Exception as exc:
                msg = f"Pre-Test Check error: {exc}"
            finally:
                def _done() -> None:
                    for attr in ("btn_pretest_top", "btn_test_idn"):
                        btn = getattr(self, attr, None)
                        if btn is not None:
                            btn.configure(state="normal")
                    if ok:
                        self._play_completion_sound(passed=True)
                        messagebox.showinfo("Pre-Test Equipment Check OK", msg.replace(" | ", "\n"))
                    else:
                        self._play_completion_sound(passed=False)
                        messagebox.showerror("Pre-Test Equipment Check Failed", msg)

                self._safe_after(0, _done)

        thread = threading.Thread(target=_worker, daemon=True)
        self.pretest_thread = thread
        try:
            thread.start()
        except Exception:
            for attr in ("btn_pretest_top", "btn_test_idn"):
                btn = getattr(self, attr, None)
                if btn is not None:
                    btn.configure(state="normal")
            raise

    def _save_settings(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "Stop the current operation before saving settings.")
            return
        try:
            c11_freq = float(self.cfg_vars["lcr_c11_freq_hz"].get())
            l11_freq = float(self.cfg_vars["lcr_l11_freq_hz"].get())
            sim_delay_ms = int(self.sim_delay_var.get().strip())
        except (ValueError, TypeError) as exc:
            messagebox.showerror("Invalid Settings", f"Enter valid numeric LCR frequencies and Sim Speed.\n\n{exc}")
            return
        if not (10 <= sim_delay_ms <= 2000):
            messagebox.showerror("Invalid Settings", "Sim Speed (ms) must be between 10 and 2000 ms.")
            return

        wire_mode = self.cfg_vars["wire_mode"].get().strip()
        dmm_model = self.cfg_vars["dmm_model"].get().strip()
        if wire_mode not in ("2W", "4W"):
            messagebox.showerror("Invalid Settings", "Wire Mode must be either '2W' or '4W'.")
            return
        if dmm_model not in ("34401A", "Fluke 8845A"):
            messagebox.showerror("Invalid Settings", "DMM Model must be either '34401A' or 'Fluke 8845A'.")
            return
        if not (math.isfinite(c11_freq) and c11_freq > 0 and math.isfinite(l11_freq) and l11_freq > 0):
            messagebox.showerror("Invalid Settings", "LCR frequencies must be finite positive numbers.")
            return

        new_cfg = dict(self.cfg)
        for k in ("operator_name", "jig_id", "scu_address", "dmm_address", "dmm_model", "wire_mode", "lcr_address", "calibration_dir"):
            new_cfg[k] = self.cfg_vars[k].get().strip()
        new_cfg["lcr_c11_freq_hz"] = c11_freq
        new_cfg["lcr_l11_freq_hz"] = l11_freq
        new_cfg["sim_step_delay_ms"] = sim_delay_ms
        new_cfg["pause_before_z11"] = bool(self.pause_z11_var.get())

        tmp_path = self.config_path.with_name(self.config_path.name + ".tmp")
        try:
            tmp_path.write_text(json.dumps(new_cfg, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.config_path)
        except Exception as exc:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            messagebox.showerror("Save Failed", f"Could not save config.json:\n\n{exc}")
            return

        self.cfg = new_cfg
        self.sim_delay_var.set(str(sim_delay_ms))
        self.lbl_jig_id.configure(text=self.cfg.get("jig_id", "LCT-STN-01") or "LCT-STN-01")
        self._sync_sim_timer_state()
        self._rebuild_drivers()
        self._reset_equip_indicators()
        self._refresh_cal_view()
        messagebox.showinfo("Saved", "config.json saved successfully.")

    # ---- PAGE 5: ABOUT ----
    def _build_about_page(self) -> None:
        page = tk.Frame(self.container, bg=BG_DARK)
        self.pages["about"] = page

        card = tk.Frame(page, bg=BG_CARD, padx=26, pady=22, highlightbackground=BORDER, highlightthickness=1)
        card.pack(anchor="n", pady=(8, 0))

        hdr = tk.Frame(card, bg=BG_CARD)
        hdr.pack(anchor="w", pady=(0, 14))

        logo_path = self._find_logo_path()
        if logo_path and logo_path.exists():
            try:
                pil_logo = Image.open(logo_path).convert("RGBA")
                pil_logo = pil_logo.resize((48, 48), Image.Resampling.LANCZOS)
                self._about_logo_img = ImageTk.PhotoImage(pil_logo)
                logo_frame = tk.Frame(hdr, bg=BG_DARK, highlightbackground=BORDER, highlightthickness=1)
                logo_frame.pack(side="left", padx=(0, 14))
                tk.Label(logo_frame, image=self._about_logo_img, bg=BG_DARK, bd=0).pack(padx=4, pady=4)
            except Exception:
                pass

        tk.Label(hdr, text=f"About {APP_NAME}", bg=BG_CARD, fg="#ffffff", font=("Segoe UI", 12, "bold")).pack(side="left")

        for label, value in [
            ("Developer", APP_PUBLISHER),
            ("Version", f"v{APP_VERSION}"),
            ("Build Date", BUILD_DATE),
        ]:
            row = tk.Frame(card, bg=BG_CARD, pady=4)
            row.pack(fill="x")
            tk.Label(row, text=label, bg=BG_CARD, fg=TEXT_MUTED, width=18, anchor="w", font=("Segoe UI", 9, "bold")).pack(side="left")
            tk.Label(row, text=value, bg=BG_CARD, fg=TEXT_MAIN, anchor="w", font=("Segoe UI", 9)).pack(side="left")

        gh_row = tk.Frame(card, bg=BG_CARD, pady=4)
        gh_row.pack(fill="x")
        tk.Label(gh_row, text="GitHub", bg=BG_CARD, fg=TEXT_MUTED, width=18, anchor="w", font=("Segoe UI", 9, "bold")).pack(side="left")
        gh_url = "https://github.com/asrafsaharudin97-star"
        gh_link = tk.Label(gh_row, text=gh_url, bg=BG_CARD, fg="#60a5fa", anchor="w", font=("Segoe UI", 9, "underline"), cursor="hand2")
        gh_link.pack(side="left")
        gh_link.bind("<Button-1>", lambda _e: webbrowser.open(gh_url))

        tk.Frame(card, bg=BG_CARD, width=592, height=1).pack()

    # ---- PAGE 6: GUIDE ----
    def _build_guide_page(self) -> None:
        page = tk.Frame(self.container, bg=BG_DARK)
        self.pages["guide"] = page

        canvas = tk.Canvas(page, bg=BG_DARK, highlightthickness=0, bd=0)
        scrollbar = tk.Scrollbar(page, orient="vertical", command=canvas.yview)

        inner = tk.Frame(canvas, bg=BG_DARK)

        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        def _on_enter(event):
            canvas.bind_all("<MouseWheel>", _on_mousewheel)
            canvas.bind_all("<Button-4>", lambda e: canvas.yview_scroll(-1, "units"))
            canvas.bind_all("<Button-5>", lambda e: canvas.yview_scroll(1, "units"))

        def _on_leave(event):
            canvas.unbind_all("<MouseWheel>")
            canvas.unbind_all("<Button-4>")
            canvas.unbind_all("<Button-5>")

        canvas.bind("<Enter>", _on_enter)
        canvas.bind("<Leave>", _on_leave)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        card = tk.Frame(inner, bg=BG_CARD, padx=26, pady=22, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", padx=40)

        tk.Label(card, text="Operator Guide", bg=BG_CARD, fg="#ffffff", font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(0, 16))

        def _section(title):
            tk.Frame(card, bg=BORDER, height=1).pack(fill="x", pady=(14, 10))
            tk.Label(card, text=title, bg=BG_CARD, fg="#ffffff", font=("Segoe UI", 11, "bold"), anchor="w", justify="left").pack(anchor="w", pady=(0, 8))

        def _subsection(title):
            tk.Label(card, text=title, bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9, "bold"), anchor="w", justify="left").pack(anchor="w", pady=(8, 4))

        def _step(num, text):
            row = tk.Frame(card, bg=BG_CARD, pady=2)
            row.pack(fill="x")
            tk.Label(row, text=f"{num}.", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(side="left", anchor="nw")
            tk.Label(row, text=text, bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9), anchor="w", justify="left", wraplength=700).pack(side="left", padx=(6, 0))

        def _bullet(text):
            row = tk.Frame(card, bg=BG_CARD, pady=2)
            row.pack(fill="x")
            tk.Label(row, text="\u2022", bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(side="left", anchor="nw")
            tk.Label(row, text=text, bg=BG_CARD, fg=TEXT_MUTED, font=("Segoe UI", 9), anchor="w", justify="left", wraplength=700).pack(side="left", padx=(6, 0))

        _section("Before You Start")
        _step(1, "Turn on the HP 3499A SCU, DMM (Agilent 34401A / Fluke 8845A), and Keysight E4980A LCR Meter, and check all GPIB cables.")
        _step(2, "Confirm the top mode is set to LIVE (not SIM).")
        _step(3, "Enter Operator Name and Jig ID so they appear in the Excel report.")
        _step(4, "Click Pre-Test Check and verify all required instruments show OK.")

        _section("Part 1: How to Calibrate (Calibrate Tab)")
        _subsection("DMM Calibration (DMM All: R9 \u2192 R11 \u2192 Z11):")
        _step(1, "Connect DMM leads to the jig (2W or 4W as set in Settings).")
        _step(2, "Select DMM All (or R9 / R11 / Z11) and click Run.")
        _step(3, "2W Probe NULL (34401A in 2W mode): When prompted, short the DMM probe tips together and click OK to subtract lead resistance, then reconnect to the jig.")
        _step(4, "Before Z11: Confirm the Z11 setup when prompted, then continue.")
        _step(5, "ALL PASS auto-backs up old files to calibration/Backup/, saves new .txt files, and generates the Excel report. WARN / FAIL / CANCELLED will NOT overwrite existing files \u2014 check flagged rows and faulty relay bits (Bit 0\u20135).")

        _subsection("LCR Calibration (LCR All: C11 \u2192 L11):")
        _step(1, "Connect the Keysight E4980A LCR Meter.")
        _step(2, "Select LCR All (or C11 / L11) and click Run.")
        _step(3, "Confirm the Pre-LCR Safety Gate prompt before the sweep begins.")
        _step(4, "On ALL PASS, C11.txt, L11.txt, and the Excel report save automatically.")

        _section("Part 2: How to Verify (Verify Tab)")
        _step(1, "Confirm valid reference .txt files exist in calibration/.")
        _step(2, "Connect the required instrument, select R9, R11, or Z11, and click Run.")
        _step(3, "2W Probe NULL (34401A in 2W mode for R9/R11): Follow the probe-shorting prompt to avoid false failures on low-resistance steps (e.g., Pos 0).")
        _step(4, "Review PASS/FAIL results on the table and chart. After the run finishes, export the Excel report or click Dump .txt to inspect raw data.")

        _section("Safety \u0026 Quick Tips")
        _bullet("Safe Reset: Click Safe Reset anytime to safely turn off all SCU relays.")
        _bullet("Do not change Settings or close the app while a sweep, Pre-Test, or Safe Reset is active.")
        _bullet("Use the Results tab to browse saved .txt / .xlsx files, and open the Log drawer if ERROR appears.")

    # ---------------- LOG DRAWER ----------------
    def _build_log_drawer(self) -> None:
        self.log_frame = tk.Frame(self, bg="#090c11", highlightbackground=BORDER, highlightthickness=1, padx=14, pady=8)
        self.log_text = tk.Text(self.log_frame, height=6, bg="#090c11", fg="#94a3b8", font=("Consolas", 8), relief="flat", state="disabled")
        self.log_text.pack(fill="x")

    def _toggle_log(self) -> None:
        self.log_visible = not self.log_visible
        if self.log_visible:
            self.log_frame.pack(fill="x", side="bottom")
        else:
            self.log_frame.pack_forget()

    def _finalize_close(self) -> None:
        self._shutdown_event.set()
        self.cancel_event.set()
        self._stop_elapsed_timer(record=False)
        self._cancel_all_afters()
        try:
            self._close_drivers()
        except Exception:
            pass
        finally:
            self._close_completed = True
        try:
            self.quit()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass

    def _alive_close_threads(self) -> List[threading.Thread]:
        return [
            t for t in (self.worker_thread, self.pretest_thread, self.reset_thread, self.teardown_thread)
            if t is not None and t.is_alive()
        ]

    def _confirm_force_close(self, title: str, message: str) -> bool:
        return bool(messagebox.askyesno(title, message))

    def _resume_after_cancelled_close(self) -> None:
        self._closing = False
        self._shutdown_event.clear()
        self._schedule_ui_poll()

    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        sim = bool(self.cfg.get("simulate", False))

        # a) Signal all background operations to stop.
        self.cancel_event.set()
        self._shutdown_event.set()

        # b) Cancel every pending Tkinter after() timer (elapsed, redraws, tooltips).
        self._stop_elapsed_timer(record=False)
        self._cancel_all_afters()

        if sim:
            # SIM mode has no hardware timeouts: reset and exit immediately.
            try:
                failed = self.scu.safe_reset_all()
                if not failed:
                    self._reset_clean_done = True
            except Exception:
                pass
            self._finalize_close()
            return

        # LIVE idle: skip duplicate reset only if an identical reset just completed
        # cleanly with no active worker/reset/teardown thread.
        if self._reset_clean_done and not self._reset_in_progress and not self._alive_close_threads():
            self._finalize_close()
            return

        reset_t = self.reset_thread
        if reset_t is not None and reset_t.is_alive():
            reset_t.join(timeout=2.5)
        if self._reset_clean_done and not self._reset_in_progress and not self._alive_close_threads():
            self._finalize_close()
            return
        if reset_t is not None and reset_t.is_alive():
            self._append_log("Close requested while Safe Reset is still running.")
            force_close = self._confirm_force_close(
                "Safe Reset Still Running",
                "Safe reset is still running. Force close now? Relays may remain ON.\n\n"
                "Choose No to keep the app open while safe reset continues.",
            )
            if not force_close:
                self._append_log("Close cancelled; safe reset is still running.")
                self._resume_after_cancelled_close()
                return
            self._append_log("Force close confirmed; safe reset may be incomplete.")
            self._finalize_close()
            return

        teardown_skipped = False

        # c) Run safe reset (c) then close all drivers (d) on a daemon thread.
        def _teardown() -> None:
            nonlocal teardown_skipped
            try:
                for thread in (self.worker_thread, self.pretest_thread):
                    if thread is not None and thread.is_alive():
                        thread.join(timeout=5.0)
                if any(t is not None and t.is_alive() for t in (self.worker_thread, self.pretest_thread)):
                    teardown_skipped = True
                    self._log_async("Shutdown safe reset skipped: background operation still active after timeout.")
                    return
                failed: List[str] = []
                try:
                    failed = self.scu.safe_reset_all()
                except Exception as exc:
                    self._log_async(f"Shutdown safe reset error: {exc}")
                if failed:
                    self._log_async("Shutdown safe reset incomplete: " + ", ".join(failed))
                else:
                    self._reset_clean_done = True
            finally:
                try:
                    if not teardown_skipped:
                        self._close_drivers()
                finally:
                    self.teardown_thread = None

        self.teardown_thread = threading.Thread(target=_teardown, daemon=True)
        self.teardown_thread.start()
        teardown_t = self.teardown_thread
        teardown_t.join(timeout=7.0)
        if teardown_t.is_alive() or teardown_skipped:
            self._append_log("Shutdown teardown timed out; safe reset may be incomplete.")
            force_close = self._confirm_force_close(
                "Safe Reset Still Running",
                "Safe reset is still running. Force close now? Relays may remain ON.\n\n"
                "Choose No to keep the app open while safe reset continues.",
            )
            if not force_close:
                self._append_log("Close cancelled; safe reset is still running.")
                self._resume_after_cancelled_close()
                return
            self._append_log("Force close confirmed; safe reset may be incomplete.")
            self._finalize_close()
            return
        self._finalize_close()
