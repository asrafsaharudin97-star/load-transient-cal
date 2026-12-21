"""Comprehensive v6 test suite: DMM All, LCR All (E4980A), Bit-Fault Diagnostics, Auto-Save vs Fail Protection, Excel Charts."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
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


def _make_drivers(cfg: dict, logs: list | None = None):
    logs = logs if logs is not None else []
    scu = SCU3499A(
        simulate=True,
        ports=cfg["ports"],
        r11_switch_cfg=cfg["r11_switch"],
        zener_cfg=cfg["zener"],
        relays_cfg=cfg["relays"],
        log_cb=logs.append,
    )
    dmm = DMMDriver(simulate=True, model=cfg["dmm_model"], log_cb=logs.append)
    lcr = LCRE4980A(
        simulate=True,
        c11_freq_hz=cfg["lcr_c11_freq_hz"],
        l11_freq_hz=cfg["lcr_l11_freq_hz"],
        log_cb=logs.append,
    )
    return scu, dmm, lcr


class SimulationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        cls.cfg["sim_step_delay_ms"] = 2
        cls.scu, cls.dmm, cls.lcr = _make_drivers(cls.cfg)
        cls.dmm_res = run_dmm_all_calibration(cls.scu, cls.dmm, cls.cfg)
        cls.lcr_res = run_lcr_all_calibration(cls.scu, cls.lcr, cls.cfg)

    def test_1_dmm_all_calibration_simulation(self) -> None:
        self.assertTrue(self.dmm_res["all_passed"], f"Expected DMM All PASS in simulation, got: {self.dmm_res['issues']}")
        self.assertEqual(len(self.dmm_res["r9"]), 64)
        self.assertEqual(len(self.dmm_res["r11"]), 64)
        self.assertEqual(len(self.dmm_res["z11"]), 6)
        self.assertEqual(self.scu._sim_state["r9"], 255)
        self.assertEqual(self.scu._sim_state["r11"], 255)
        self.assertEqual(self.scu._sim_state["z11"], 0)

    def test_2_lcr_all_calibration_simulation(self) -> None:
        self.assertTrue(self.lcr_res["all_passed"], f"Expected LCR All PASS in simulation, got: {self.lcr_res['issues']}")
        self.assertEqual(len(self.lcr_res["c11"]), 3)
        self.assertEqual(len(self.lcr_res["l11"]), 3)
        self.assertEqual(self.scu._sim_state["c11"], "OPEN")
        self.assertEqual(self.scu._sim_state["l11"], "OPEN")

    def test_3_stuck_bit_diagnostic(self) -> None:
        broken_r9 = list(self.dmm_res["r9"])
        broken_r9[8] = broken_r9[0] + 0.05  # Bit 3 stuck open/shorted
        ev_broken = evaluate_resistor_sweep(broken_r9)
        self.assertEqual(ev_broken["status"], "WARN", "Broken resistor sweep must NOT pass")
        self.assertTrue(
            any("Bit 3 (4.0 Ω" in b for b in ev_broken["faulty_bits"]),
            f"Bit 3 fault not detected: {ev_broken['faulty_bits']}",
        )

    def test_4_e4980a_nonzero_status_rejected(self) -> None:
        bad_lcr_rows = [{"slot": 1, "key": "1.5", "nominal": 1.5, "measured": 1.5, "unit": "uF", "lcr_status": 2}]
        ev_bad_lcr = evaluate_cl_sweep("C11", bad_lcr_rows)
        self.assertEqual(ev_bad_lcr["status"], "FAIL", "Non-zero E4980A status must trigger FAIL")

    def test_5_file_io_and_excel_report_with_all_charts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cal_dir = Path(tmp) / "calibration"
            rep_dir = Path(tmp) / "Reports"

            write_resistor_cal(cal_dir / "R9.txt", self.dmm_res["r9"])
            write_resistor_cal(cal_dir / "R11.txt", self.dmm_res["r11"])
            write_zener_cal(cal_dir / "Z11.txt", self.dmm_res["z11"])
            write_c11(cal_dir / "C11.txt", [r["measured"] for r in self.lcr_res["c11"]])
            write_l11(cal_dir / "L11.txt", [int(round(r["measured"])) for r in self.lcr_res["l11"]])

            self.assertTrue(
                (cal_dir / "Z11.txt").read_text(encoding="ascii").splitlines()[0].startswith("6.000000\t")
            )
            self.assertEqual(len(read_resistor_cal(cal_dir / "R9.txt")), 64)
            self.assertEqual(len(read_zener_cal(cal_dir / "Z11.txt")), 6)
            self.assertEqual(list(cal_dir.glob("*.tmp")), [], "Atomic writes must not leave temp files behind")

            # Row-count validation rejects truncated writes before touching existing files.
            with self.assertRaises(ValueError):
                write_resistor_cal(cal_dir / "R9.txt", self.dmm_res["r9"][:10])
            with self.assertRaises(ValueError):
                write_zener_cal(cal_dir / "Z11.txt", self.dmm_res["z11"][:3])
            with self.assertRaises(ValueError):
                write_c11(cal_dir / "C11.txt", [1.5, 3.0])
            with self.assertRaises(ValueError):
                write_l11(cal_dir / "L11.txt", [56, 100])

            # Repeated overwrites produce distinct, collision-safe backup files.
            b1 = write_resistor_cal(cal_dir / "R9.txt", self.dmm_res["r9"])
            b2 = write_resistor_cal(cal_dir / "R9.txt", self.dmm_res["r9"])
            self.assertIsNotNone(b1)
            self.assertIsNotNone(b2)
            self.assertNotEqual(b1, b2)
            self.assertTrue(b1.exists() and b2.exists())

            v_res = run_verification(
                self.scu, self.dmm, target="R9", ref_rows=read_resistor_cal(cal_dir / "R9.txt"), tol_pct=5.0,
                sim_step_delay_ms=2,
            )
            xlsx = generate_excel_report(
                output_dir=rep_dir,
                config=self.cfg,
                r9_values=self.dmm_res["r9"],
                r11_values=self.dmm_res["r11"],
                z11_rows=self.dmm_res["z11"],
                c11_rows=self.lcr_res["c11"],
                l11_rows=self.lcr_res["l11"],
                verify_result=v_res,
            )
            wb = load_workbook(xlsx)
            for sh in ("Summary", "R9_Cal", "R11_Cal", "Z11_Cal", "C11_L11", "Verify"):
                self.assertIn(sh, wb.sheetnames, f"Missing Excel sheet: {sh}")
            self.assertEqual(len(wb["R9_Cal"]._charts), 1)
            self.assertEqual(len(wb["R11_Cal"]._charts), 1)
            self.assertEqual(len(wb["Z11_Cal"]._charts), 1)
            self.assertEqual(len(wb["C11_L11"]._charts), 2, "C11_L11 should contain both C11 and L11 BarCharts")
            self.assertEqual(len(wb["Verify"]._charts), 1)

    def test_6_cancel_mid_z11_and_mid_l11(self) -> None:
        cancel_z11 = threading.Event()

        def _cancel_on_z11(stage: str, cur: int, tot: int) -> None:
            if stage == "Z11" and cur >= 2:
                cancel_z11.set()

        dmm_cancelled = run_dmm_all_calibration(
            self.scu, self.dmm, self.cfg, cancel_event=cancel_z11, stage_cb=_cancel_on_z11
        )
        self.assertTrue(dmm_cancelled["cancelled"], "Mid-Z11 cancel must return cancelled=True")
        self.assertFalse(dmm_cancelled["all_passed"], "Mid-Z11 cancel must return all_passed=False")
        self.assertLess(len(dmm_cancelled["z11"]), 6, "Expected truncated Z11 rows")

        cancel_l11 = threading.Event()

        def _cancel_on_l11(stage: str, cur: int, tot: int) -> None:
            if stage == "L11" and cur >= 1:
                cancel_l11.set()

        lcr_cancelled = run_lcr_all_calibration(
            self.scu, self.lcr, self.cfg, cancel_event=cancel_l11, stage_cb=_cancel_on_l11
        )
        self.assertTrue(lcr_cancelled["cancelled"], "Mid-L11 cancel must return cancelled=True")
        self.assertFalse(lcr_cancelled["all_passed"], "Mid-L11 cancel must return all_passed=False")
        self.assertLess(len(lcr_cancelled["l11"]), 3, "Expected truncated L11 rows")

    def test_7_partial_row_counts_never_pass(self) -> None:
        ev_partial_r9 = evaluate_resistor_sweep(self.dmm_res["r9"][:10])
        self.assertNotEqual(ev_partial_r9["status"], "PASS", "Partial R9 (<64) must NOT pass")
        ev_partial_z11 = evaluate_zener_sweep(self.dmm_res["z11"][:3])
        self.assertEqual(ev_partial_z11["status"], "FAIL", "Partial Z11 (<6) must FAIL")
        ev_partial_c11 = evaluate_cl_sweep("C11", self.lcr_res["c11"][:2])
        self.assertEqual(ev_partial_c11["status"], "FAIL", "Partial C11 (<3) must FAIL")
        ev_partial_l11 = evaluate_cl_sweep("L11", self.lcr_res["l11"][:1])
        self.assertEqual(ev_partial_l11["status"], "FAIL", "Partial L11 (<3) must FAIL")

    def test_8_safe_reset_continues_after_failure(self) -> None:
        scu_fault = SCU3499A(
            simulate=True,
            ports=self.cfg["ports"],
            r11_switch_cfg=self.cfg["r11_switch"],
            zener_cfg=self.cfg["zener"],
            relays_cfg=self.cfg["relays"],
        )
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
        self.assertEqual(attempted, ["r9", "r11", "z11", "c11", "l11"], "Not all reset steps attempted")
        self.assertEqual(scu_fault._sim_state["r11"], 255)
        self.assertEqual(scu_fault._sim_state["z11"], 0)
        self.assertEqual(scu_fault._sim_state["c11"], "OPEN")
        self.assertEqual(scu_fault._sim_state["l11"], "OPEN")

    def test_9_l11_only_excel_header_and_chart_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rep_dir = Path(tmp) / "Reports"
            xlsx = generate_excel_report(output_dir=rep_dir, config=self.cfg, l11_rows=self.lcr_res["l11"])
            xlsx_second = generate_excel_report(output_dir=rep_dir, config=self.cfg, l11_rows=self.lcr_res["l11"])
            self.assertNotEqual(xlsx, xlsx_second, "Report filenames must be collision-safe")
            self.assertTrue(xlsx.exists() and xlsx_second.exists())

            wb = load_workbook(xlsx)
            self.assertIn("C11_L11", wb.sheetnames)
            ws = wb["C11_L11"]
            expected_header = ["L11 Slot", "Nominal (uH)", "Measured (uH)", "Err %", "E4980A Status", "Check"]
            self.assertEqual(
                [ws.cell(row=1, column=col).value for col in range(1, 7)],
                expected_header,
            )
            self.assertEqual(ws.max_row, 4)
            self.assertEqual(len(ws._charts), 1, "L11-only C11_L11 sheet must contain its BarChart")
            chart = ws._charts[0]
            series = chart.series[0]
            val_ref = series.val.numRef.f
            cat_ref = series.cat.strRef.f if series.cat is not None and series.cat.strRef is not None else series.cat.numRef.f
            self.assertIn("$B$2", val_ref)
            self.assertIn("$B$4", val_ref)
            self.assertNotIn("$B$5", val_ref)
            self.assertIn("$A$2", cat_ref)
            self.assertIn("$A$4", cat_ref)

    def test_10_2w_verification_preserves_null_active(self) -> None:
        scu, dmm, _lcr = _make_drivers(self.cfg)
        dmm.perform_2w_null()
        self.assertTrue(dmm._null_active)
        configure_calls: list[str] = []
        original_configure = dmm.configure_resistance

        def _record_configure(wire_mode: str = "4W") -> None:
            configure_calls.append(wire_mode)
            original_configure(wire_mode)

        dmm.configure_resistance = _record_configure  # type: ignore[method-assign]
        ref_rows = list(enumerate(self.dmm_res["r9"]))
        run_verification(
            scu, dmm, target="R9", ref_rows=ref_rows, wire_mode="2W", settling_delay_ms=0,
            sim_step_delay_ms=2,
        )
        self.assertTrue(dmm._null_active, "2W verification must preserve dmm._null_active")
        self.assertEqual(configure_calls, [], "Run verification must not re-send CONF:RES while NULL is active")

    def test_11_cancelled_and_truncated_verification_never_pass(self) -> None:
        scu, dmm, _lcr = _make_drivers(self.cfg)
        ref_rows = list(enumerate(self.dmm_res["r9"]))
        cancel = threading.Event()

        def _progress(idx: int, _total: int, _row: dict) -> None:
            if idx >= 5:
                cancel.set()

        cancelled = run_verification(
            scu, dmm, target="R9", ref_rows=ref_rows, cancel_event=cancel, progress_cb=_progress,
            sim_step_delay_ms=2,
        )
        self.assertTrue(cancelled["cancelled"])
        self.assertEqual(cancelled["status"], "FAIL")
        self.assertLess(len(cancelled["rows"]), len(ref_rows))

        truncated = run_verification(
            scu, dmm, target="R9", ref_rows=ref_rows[:10], sim_step_delay_ms=2,
        )
        self.assertEqual(truncated["status"], "FAIL")
        self.assertEqual(truncated["rows"], [])

    def test_12_malformed_reference_file_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ref_file = Path(tmp) / "R9.txt"
            cases = [
                (b"0.000\r\n", "line 1"),
                (b"0.000\tabc\r\n", "line 1"),
                (b"0.000\tnan\r\n", "line 1"),
                (b"0.000\t0.278\r\n1.000\tinf\r\n", "line 2"),
                (b"0.000\t0.278\r\n1.000\t0.278\r\n2.000\tbad\r\n", "line 3"),
            ]
            for payload, expected_line in cases:
                ref_file.write_bytes(payload)
                for reader in (read_resistor_cal, read_zener_cal):
                    with self.assertRaises(ValueError) as ctx:
                        reader(ref_file)
                    self.assertIn(expected_line, str(ctx.exception))


    def test_13_safe_reset_aborts_on_connection_failure(self) -> None:
        scu = SCU3499A(
            simulate=False,
            ports=self.cfg["ports"],
            r11_switch_cfg=self.cfg["r11_switch"],
            zener_cfg=self.cfg["zener"],
            relays_cfg=self.cfg["relays"],
        )
        connect_calls: list[str] = []

        def _fail_connect() -> str:
            connect_calls.append("connect")
            raise RuntimeError("Simulated GPIB connection failure")

        scu.connect = _fail_connect  # type: ignore[method-assign]
        failed = scu.safe_reset_all()
        self.assertEqual(connect_calls, ["connect"], "Only one reconnect attempt allowed")
        self.assertEqual(len(failed), 6, f"Expected all reset steps reported failed: {failed}")

    def test_14_non_finite_file_io_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with self.assertRaises(ValueError):
                write_resistor_cal(base / "R9.txt", [0.1] * 63 + [float("nan")])
            with self.assertRaises(ValueError):
                write_zener_cal(
                    base / "Z11.txt",
                    [(6, 8.2), (5, 7.5), (4, 6.2), (3, 5.1), (2, 4.7), (1, float("inf"))],
                )
            with self.assertRaises(ValueError):
                write_c11(base / "C11.txt", [1.5, 3.0, float("nan")])
            with self.assertRaises(ValueError):
                write_l11(base / "L11.txt", [56, 100, float("inf")])
            self.assertFalse((base / "R9.txt").exists(), "Non-finite data must not create output files")

    def test_15_unsupported_verification_target_rejected(self) -> None:
        before = dict(self.scu._sim_state)
        with self.assertRaises(ValueError):
            run_verification(
                self.scu, self.dmm, target="C11", ref_rows=[(1, 1.5), (2, 3.0), (3, 4.5)],
                sim_step_delay_ms=2,
            )
        self.assertEqual(self.scu._sim_state, before, "Unsupported target must not touch hardware state")


def run_all_tests() -> None:
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SimulationTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise AssertionError("Simulation regression tests failed.")
    print(
        "ALL V6 TESTS PASSED (DMM All, LCR E4980A All, Bit-Fault Detection, Status Guard, "
        "6-Chart Excel, Atomic/Validated File I/O, Verify Safety)."
    )


if __name__ == "__main__":
    run_all_tests()
