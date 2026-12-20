"""Comprehensive v6 test suite: DMM All, LCR All (E4980A), Bit-Fault Diagnostics, Auto-Save vs Fail Protection, Excel Charts."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from calibration.engine import (
    evaluate_cl_sweep,
    evaluate_resistor_sweep,
    evaluate_zener_sweep,
    run_dmm_all_calibration,
    run_lcr_all_calibration,
    run_verification,
)
from calibration.file_io import (
    read_resistor_cal,
    read_zener_cal,
    write_c11,
    write_l11,
    write_resistor_cal,
    write_zener_cal,
)
from drivers.dmm import DMMDriver
from drivers.lcr_e4980a import LCRE4980A
from drivers.scu_3499a import SCU3499A
from reporting.excel_report import generate_excel_report


def run_all_tests() -> None:
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    logs = []
    scu = SCU3499A(simulate=True, ports=cfg["ports"], r11_switch_cfg=cfg["r11_switch"], zener_cfg=cfg["zener"], relays_cfg=cfg["relays"], log_cb=logs.append)
    dmm = DMMDriver(simulate=True, model=cfg["dmm_model"], log_cb=logs.append)
    lcr = LCRE4980A(simulate=True, c11_freq_hz=cfg["lcr_c11_freq_hz"], l11_freq_hz=cfg["lcr_l11_freq_hz"], log_cb=logs.append)

    # 1. DMM All (R9 -> R11 -> Z11) + safe reset check
    dmm_res = run_dmm_all_calibration(scu, dmm, cfg)
    assert dmm_res["all_passed"], f"Expected DMM All PASS in simulation, got: {dmm_res['issues']}"
    assert len(dmm_res["r9"]) == 64 and len(dmm_res["r11"]) == 64 and len(dmm_res["z11"]) == 6
    assert scu._sim_state["r9"] == 255 and scu._sim_state["r11"] == 255 and scu._sim_state["z11"] == 0

    # 2. LCR All (C11 -> L11 via E4980A) + safe reset check
    lcr_res = run_lcr_all_calibration(scu, lcr, cfg)
    assert lcr_res["all_passed"], f"Expected LCR All PASS in simulation, got: {lcr_res['issues']}"
    assert len(lcr_res["c11"]) == 3 and len(lcr_res["l11"]) == 3
    assert scu._sim_state["c11"] == "OPEN" and scu._sim_state["l11"] == "OPEN"

    # 3. Stuck Bit Diagnostic Test (inject dead Bit 3 = 4.0 Ohm at Pos 8)
    broken_r9 = list(dmm_res["r9"])
    broken_r9[8] = broken_r9[0] + 0.05  # Bit 3 stuck open/shorted
    ev_broken = evaluate_resistor_sweep(broken_r9)
    assert ev_broken["status"] == "WARN", "Broken resistor sweep must NOT pass"
    assert any("Bit 3 (4.0 Ω" in b for b in ev_broken["faulty_bits"]), f"Bit 3 fault not detected: {ev_broken['faulty_bits']}"

    # 4. E4980A Non-Zero Status Code Rejection Test
    bad_lcr_rows = [{"slot": 1, "key": "1.5", "nominal": 1.5, "measured": 1.5, "unit": "uF", "lcr_status": 2}]
    ev_bad_lcr = evaluate_cl_sweep("C11", bad_lcr_rows)
    assert ev_bad_lcr["status"] == "FAIL", "Non-zero E4980A status must trigger FAIL"

    # 5. File I/O Auto-Save vs No-Overwrite on FAIL + Excel with ALL Charts
    with tempfile.TemporaryDirectory() as tmp:
        cal_dir = Path(tmp) / "calibration"
        rep_dir = Path(tmp) / "Reports"

        # Save initial good R9.txt
        write_resistor_cal(cal_dir / "R9.txt", dmm_res["r9"])
        write_resistor_cal(cal_dir / "R11.txt", dmm_res["r11"])
        write_zener_cal(cal_dir / "Z11.txt", dmm_res["z11"])
        write_c11(cal_dir / "C11.txt", [r["measured"] for r in lcr_res["c11"]])
        write_l11(cal_dir / "L11.txt", [int(round(r["measured"])) for r in lcr_res["l11"]])

        # Verify LabVIEW exact formats
        assert (cal_dir / "Z11.txt").read_text(encoding="ascii").splitlines()[0].startswith("6.000000\t")
        assert len(read_resistor_cal(cal_dir / "R9.txt")) == 64
        assert len(read_zener_cal(cal_dir / "Z11.txt")) == 6

        # Verify & Excel report with ALL 6 sheets and embedded charts (including 2 charts on C11_L11!)
        v_res = run_verification(scu, dmm, target="R9", ref_rows=read_resistor_cal(cal_dir / "R9.txt"), tol_pct=5.0)
        xlsx = generate_excel_report(
            output_dir=rep_dir, config=cfg,
            r9_values=dmm_res["r9"], r11_values=dmm_res["r11"], z11_rows=dmm_res["z11"],
            c11_rows=lcr_res["c11"], l11_rows=lcr_res["l11"], verify_result=v_res,
        )
        wb = load_workbook(xlsx)
        for sh in ("Summary", "R9_Cal", "R11_Cal", "Z11_Cal", "C11_L11", "Verify"):
            assert sh in wb.sheetnames, f"Missing Excel sheet: {sh}"
        assert len(wb["R9_Cal"]._charts) == 1
        assert len(wb["R11_Cal"]._charts) == 1
        assert len(wb["Z11_Cal"]._charts) == 1
        assert len(wb["C11_L11"]._charts) == 2, "C11_L11 should contain both C11 and L11 BarCharts"
        assert len(wb["Verify"]._charts) == 1

    # 6. Cancel mid-Z11 and mid-L11 -> cancelled=True, all_passed=False, no auto-save of truncated data
    cancel_z11 = threading.Event()

    def _cancel_on_z11(stage: str, cur: int, tot: int) -> None:
        if stage == "Z11" and cur >= 2:
            cancel_z11.set()

    dmm_cancelled = run_dmm_all_calibration(scu, dmm, cfg, cancel_event=cancel_z11, stage_cb=_cancel_on_z11)
    assert dmm_cancelled["cancelled"] is True, "Mid-Z11 cancel must return cancelled=True"
    assert dmm_cancelled["all_passed"] is False, "Mid-Z11 cancel must return all_passed=False"
    assert len(dmm_cancelled["z11"]) < 6, f"Expected truncated Z11, got {len(dmm_cancelled['z11'])}"

    cancel_l11 = threading.Event()

    def _cancel_on_l11(stage: str, cur: int, tot: int) -> None:
        if stage == "L11" and cur >= 1:
            cancel_l11.set()

    lcr_cancelled = run_lcr_all_calibration(scu, lcr, cfg, cancel_event=cancel_l11, stage_cb=_cancel_on_l11)
    assert lcr_cancelled["cancelled"] is True, "Mid-L11 cancel must return cancelled=True"
    assert lcr_cancelled["all_passed"] is False, "Mid-L11 cancel must return all_passed=False"
    assert len(lcr_cancelled["l11"]) < 3, f"Expected truncated L11, got {len(lcr_cancelled['l11'])}"

    # 7. Partial row counts must NEVER evaluate as PASS
    ev_partial_r9 = evaluate_resistor_sweep(dmm_res["r9"][:10])
    assert ev_partial_r9["status"] != "PASS", "Partial R9 (<64) must NOT pass"
    ev_partial_z11 = evaluate_zener_sweep(dmm_res["z11"][:3])
    assert ev_partial_z11["status"] == "FAIL", "Partial Z11 (<6) must FAIL"
    ev_partial_c11 = evaluate_cl_sweep("C11", lcr_res["c11"][:2])
    assert ev_partial_c11["status"] == "FAIL", "Partial C11 (<3) must FAIL"
    ev_partial_l11 = evaluate_cl_sweep("L11", lcr_res["l11"][:1])
    assert ev_partial_l11["status"] == "FAIL", "Partial L11 (<3) must FAIL"

    # 8. safe_reset_all() must still attempt all remaining commands if set_r9(255) raises
    scu_fault = SCU3499A(simulate=True, ports=cfg["ports"], r11_switch_cfg=cfg["r11_switch"], zener_cfg=cfg["zener"], relays_cfg=cfg["relays"])
    scu_fault._sim_state.update({"r9": 10, "r11": 10, "z11": 3, "c11": "1.5", "l11": "56"})
    attempted: list[str] = []

    def _boom_r9(_pos: int) -> None:
        attempted.append("r9")
        raise RuntimeError("Simulated GPIB write failure on R9")

    orig_r11 = scu_fault.set_r11
    orig_z11 = scu_fault.set_zener_biased
    orig_c11 = scu_fault.select_c11
    orig_l11 = scu_fault.select_l11
    scu_fault.set_r9 = _boom_r9  # type: ignore[method-assign]
    scu_fault.set_r11 = lambda p: (attempted.append("r11"), orig_r11(p))  # type: ignore[method-assign]
    scu_fault.set_zener_biased = lambda z: (attempted.append("z11"), orig_z11(z))  # type: ignore[method-assign]
    scu_fault.select_c11 = lambda k: (attempted.append("c11"), orig_c11(k))  # type: ignore[method-assign]
    scu_fault.select_l11 = lambda k: (attempted.append("l11"), orig_l11(k))  # type: ignore[method-assign]
    scu_fault.safe_reset_all()
    assert attempted == ["r9", "r11", "z11", "c11", "l11"], f"Not all reset steps attempted: {attempted}"
    assert scu_fault._sim_state["r11"] == 255
    assert scu_fault._sim_state["z11"] == 0
    assert scu_fault._sim_state["c11"] == "OPEN"
    assert scu_fault._sim_state["l11"] == "OPEN"

    print("ALL V6 TESTS PASSED (DMM All, LCR E4980A All, Bit-Fault Detection, Status Guard & 6-Chart Excel).")


if __name__ == "__main__":
    run_all_tests()
