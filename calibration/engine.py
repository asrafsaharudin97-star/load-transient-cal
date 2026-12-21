"""Calibration & verification engine (v6): 5-bank sweeps, 1x auto-retry, bit-fault diagnostics, DMM/LCR groups."""

from __future__ import annotations

import inspect
import logging
import threading
import time
from typing import Callable, List, Optional, Tuple

from drivers.dmm import DMMDriver
from drivers.lcr_e4980a import LCRE4980A
from drivers.scu_3499a import SCU3499A

_logger = logging.getLogger(__name__)
_logger.addHandler(logging.NullHandler())

NOMINAL_Z11 = {6: 8.2, 5: 7.5, 4: 6.2, 3: 5.1, 2: 4.7, 1: 4.1}
NOMINAL_C11 = [("1.5", 1.5), ("3.0", 3.0), ("4.5", 4.5)]
NOMINAL_L11 = [("56", 56.0), ("100", 100.0), ("220", 220.0)]
BIT_WEIGHTS_OHM = [(0, 1, 0.5), (1, 2, 1.0), (2, 4, 2.0), (3, 8, 4.0), (4, 16, 8.0), (5, 32, 16.0)]
EXPECTED_REF_COUNTS = {"R9": 64, "R11": 64, "Z11": 6}
SUPPORTED_VERIFY_TARGETS = tuple(EXPECTED_REF_COUNTS)


def _require_safe_reset(scu: SCU3499A, context: str) -> None:
    failed = scu.safe_reset_all()
    if failed:
        raise RuntimeError(f"Safe reset failed before {context}: {', '.join(failed)}")


def _make_stage_cb(stage_cb):
    """Normalize stage callbacks: pass live value when accepted, else legacy 3-arg form."""
    if stage_cb is None:
        return None
    try:
        params = inspect.signature(stage_cb).parameters.values()
        positional = [
            p for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        accepts_value = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params) or len(positional) >= 4
    except (TypeError, ValueError):
        accepts_value = True
    if accepts_value:
        return lambda name, cur, tot, value: stage_cb(name, cur, tot, value)
    return lambda name, cur, tot, value: stage_cb(name, cur, tot)


def evaluate_resistor_sweep(
    values: List[float],
    pos0_max: float = 0.25,
    step_min: float = 0.15,
    expected_count: int = 64,
) -> dict:
    """Evaluate 64-step resistor ladder for Pos 0, monotonicity, and specific faulty binary bits."""
    if not values:
        return {
            "status": "EMPTY",
            "pos0": 0.0,
            "max_val": 0.0,
            "avg_step": 0.0,
            "stuck_count": 0,
            "faulty_bits": [],
            "rows": [],
        }

    rows = []
    stuck_count = 0
    deltas = []
    for i, val in enumerate(values):
        delta = None if i == 0 else round(val - values[i - 1], 4)
        if delta is not None:
            deltas.append(delta)
        if i == 0:
            ok = val < pos0_max
            flag = "OK" if ok else "WARN_POS0"
        else:
            ok = delta >= step_min
            flag = "OK" if ok else "WARN_STEP"
            if not ok:
                stuck_count += 1
        rows.append({"pos": i, "ohms": val, "delta": delta, "status": flag})

    # Specific 6-bit relay diagnostic: compare Pos(2^b) - Pos(0) against expected weight
    faulty_bits: List[str] = []
    pos0 = values[0]
    for bit_idx, pos_idx, expected_ohm in BIT_WEIGHTS_OHM:
        if pos_idx < len(values):
            measured_weight = values[pos_idx] - pos0
            if abs(measured_weight - expected_ohm) > max(0.30, expected_ohm * 0.25):
                faulty_bits.append(
                    f"Bit {bit_idx} ({expected_ohm:.1f} Ω @ Pos {pos_idx}): measured {measured_weight:.3f} Ω"
                )

    avg_step = sum(deltas) / len(deltas) if deltas else 0.0
    if len(values) != expected_count:
        faulty_bits.append(f"Incomplete sweep: got {len(values)}/{expected_count} rows")
    overall = (
        "PASS"
        if (len(values) == expected_count and pos0 < pos0_max and stuck_count == 0 and not faulty_bits)
        else "WARN"
    )
    return {
        "status": overall,
        "pos0": pos0,
        "max_val": values[-1],
        "avg_step": round(avg_step, 4),
        "stuck_count": stuck_count,
        "faulty_bits": faulty_bits,
        "rows": rows,
    }


def evaluate_zener_sweep(
    rows: List[Tuple[int, float]],
    tol_pct: float = 10.0,
    expected_count: int = 6,
) -> dict:
    """Check Z11 descending monotonicity (Z6 > Z5 > ... > Z1) and nominal voltage window."""
    if not rows:
        return {"status": "EMPTY", "issues": ["No Z11 readings"], "rows": []}
    ordered = sorted(rows, key=lambda x: x[0], reverse=True)
    issues: List[str] = []
    if len(rows) != expected_count:
        issues.append(f"Incomplete Z11 sweep: got {len(rows)}/{expected_count} rows")
    eval_rows = []
    prev_v = None
    for idx, v in ordered:
        nom = NOMINAL_Z11.get(idx, 5.0)
        err_pct = ((v - nom) / nom) * 100.0 if nom else 0.0
        ok = abs(err_pct) <= tol_pct
        if prev_v is not None and v >= prev_v:
            ok = False
            issues.append(f"Z{idx} ({v:.3f}V) did not decrease compared to previous step ({prev_v:.3f}V)")
        elif abs(err_pct) > tol_pct:
            issues.append(f"Z{idx} ({v:.3f}V) out of ±{tol_pct:.0f}% tolerance from nominal {nom:.1f}V")
        prev_v = v
        eval_rows.append({"idx": idx, "volts": v, "nominal": nom, "err_pct": round(err_pct, 2), "status": "OK" if ok else "FAIL"})
    return {"status": "PASS" if not issues else "FAIL", "issues": issues, "rows": eval_rows}


def evaluate_cl_sweep(
    component: str,
    measurements: List[dict],
    tol_pct: float = 10.0,
    expected_count: int = 3,
) -> dict:
    """Validate C11 (uF) or L11 (uH) measurements including E4980A status==0 check."""
    if not measurements:
        return {"status": "EMPTY", "issues": [f"No {component} readings"], "rows": []}
    issues: List[str] = []
    if len(measurements) != expected_count:
        issues.append(f"Incomplete {component} sweep: got {len(measurements)}/{expected_count} rows")
    out_rows = []
    for item in measurements:
        nom = float(item["nominal"])
        val = float(item["measured"])
        st = int(item.get("lcr_status", 0))
        err_pct = ((val - nom) / nom) * 100.0 if nom else 0.0
        ok = (st == 0) and (abs(err_pct) <= tol_pct)
        if st != 0:
            issues.append(f"{component} Slot {item['slot']}: E4980A status error ({st})")
        elif abs(err_pct) > tol_pct:
            issues.append(f"{component} Slot {item['slot']} ({val:.3f}) out of ±{tol_pct:.0f}% from nominal {nom}")
        out_rows.append({**item, "err_pct": round(err_pct, 2), "status": "OK" if ok else "FAIL"})
    return {"status": "PASS" if not issues else "FAIL", "issues": issues, "rows": out_rows}


def run_resistor_calibration(
    scu: SCU3499A,
    dmm: DMMDriver,
    bank: str = "R9",
    wire_mode: str = "4W",
    settling_delay_ms: int = 100,
    steps: int = 64,
    pos0_max: float = 0.25,
    step_min: float = 0.15,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[int, int, float], None]] = None,
    sim_step_delay_ms: int = 80,
) -> List[float]:
    """Sweep R9/R11 (0..63) with mutual-exclusion reset, 1x auto-retry on glitch, and 255 OFF failsafe."""
    if bank not in ("R9", "R11"):
        raise ValueError(f"Unsupported resistor bank: {bank}")

    values: List[float] = []
    delay_sec = max(0.0, sim_step_delay_ms / 1000.0) if scu.simulate else max(0.01, settling_delay_ms / 1000.0)
    retry_delay = 0.005 if scu.simulate else 0.15
    setter = scu.set_r9 if bank == "R9" else scu.set_r11

    try:
        _require_safe_reset(scu, f"{bank} calibration sweep")
        if bank == "R11":
            scu.engage_r11_switch()
        if not (wire_mode == "2W" and getattr(dmm, "_null_active", False)):
            dmm.configure_resistance(wire_mode)

        for pos in range(steps):
            if cancel_event and cancel_event.is_set():
                break
            setter(pos)
            time.sleep(delay_sec)
            reading = dmm.read_resistance(sim_position=pos, bank=bank)

            # 1x auto-retry on suspicious glitch / contact bounce
            is_outlier = (pos == 0 and reading >= pos0_max) or (pos > 0 and (reading - values[-1]) < step_min)
            if is_outlier:
                time.sleep(retry_delay)
                reading = dmm.read_resistance(sim_position=pos, bank=bank)

            values.append(reading)
            if progress_cb:
                progress_cb(pos + 1, steps, reading)
    finally:
        for desc, fn in (
            (f"{bank}=255", lambda: setter(255)),
            ("disengage_r11_switch", scu.disengage_r11_switch if bank == "R11" else (lambda: None)),
            ("dmm.to_local", dmm.to_local),
        ):
            try:
                fn()
            except Exception as exc:
                _logger.warning("Cleanup error in run_resistor_calibration (%s): %s", desc, exc)

    return values


def run_zener_calibration(
    scu: SCU3499A,
    dmm: DMMDriver,
    settling_delay_ms: int = 100,
    tol_pct: float = 10.0,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[int, int, float], None]] = None,
    sim_step_delay_ms: int = 80,
) -> List[Tuple[int, float]]:
    """Sweep Z11 (6 down to 1) with mutual-exclusion reset, 1x retry, and 0 OFF failsafe."""
    results: List[Tuple[int, float]] = []
    delay_sec = max(0.0, sim_step_delay_ms / 1000.0) if scu.simulate else max(0.02, settling_delay_ms / 1000.0)
    retry_delay = 0.005 if scu.simulate else 0.15

    try:
        _require_safe_reset(scu, "Z11 calibration sweep")
        dmm.configure_dc_voltage()
        stages = [6, 5, 4, 3, 2, 1]
        for step_idx, z_num in enumerate(stages, start=1):
            if cancel_event and cancel_event.is_set():
                break
            scu.set_zener_biased(z_num)
            time.sleep(delay_sec)
            volts = dmm.read_dc_voltage(sim_zener_idx=z_num)

            nom = NOMINAL_Z11[z_num]
            if abs((volts - nom) / nom) * 100.0 > tol_pct:
                time.sleep(retry_delay)
                volts = dmm.read_dc_voltage(sim_zener_idx=z_num)

            results.append((z_num, volts))
            if progress_cb:
                progress_cb(step_idx, len(stages), volts)
    finally:
        for desc, fn in (
            ("z11=0", lambda: scu.set_zener_biased(0)),
            ("dmm.to_local", dmm.to_local),
        ):
            try:
                fn()
            except Exception as exc:
                _logger.warning("Cleanup error in run_zener_calibration (%s): %s", desc, exc)

    return results


def run_c11_calibration(
    scu: SCU3499A,
    lcr: LCRE4980A,
    settling_delay_ms: int = 150,
    tol_pct: float = 10.0,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[int, int, dict], None]] = None,
    sim_step_delay_ms: int = 80,
) -> List[dict]:
    """Sweep C11 (1.5, 3.0, 4.5 uF) using E4980A with Break-Before-Make and 1x retry."""
    results: List[dict] = []
    delay_sec = max(0.0, sim_step_delay_ms / 1000.0) if scu.simulate else max(0.05, settling_delay_ms / 1000.0)
    retry_delay = 0.01 if scu.simulate else 0.15

    try:
        _require_safe_reset(scu, "C11 calibration sweep")
        lcr.configure_capacitance()
        for slot, (key, nom) in enumerate(NOMINAL_C11, start=1):
            if cancel_event and cancel_event.is_set():
                break
            scu.select_c11(key)
            time.sleep(delay_sec)
            val, st = lcr.measure_primary(unit_scale=1e6, sim_nominal=nom)
            if st != 0 or abs((val - nom) / nom) * 100.0 > tol_pct:
                time.sleep(retry_delay)
                val, st = lcr.measure_primary(unit_scale=1e6, sim_nominal=nom)

            item = {"slot": slot, "key": key, "nominal": nom, "measured": round(val, 3), "unit": "uF", "lcr_status": st}
            results.append(item)
            if progress_cb:
                progress_cb(slot, len(NOMINAL_C11), item)
    finally:
        try:
            scu.select_c11("OPEN")
        except Exception as exc:
            _logger.warning("Cleanup error in run_c11_calibration (C11=OPEN): %s", exc)

    return results


def run_l11_calibration(
    scu: SCU3499A,
    lcr: LCRE4980A,
    settling_delay_ms: int = 150,
    tol_pct: float = 10.0,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[int, int, dict], None]] = None,
    sim_step_delay_ms: int = 80,
) -> List[dict]:
    """Sweep L11 (56, 100, 220 uH) using E4980A with Break-Before-Make and 1x retry."""
    results: List[dict] = []
    delay_sec = max(0.0, sim_step_delay_ms / 1000.0) if scu.simulate else max(0.05, settling_delay_ms / 1000.0)
    retry_delay = 0.01 if scu.simulate else 0.15

    try:
        _require_safe_reset(scu, "L11 calibration sweep")
        lcr.configure_inductance()
        for slot, (key, nom) in enumerate(NOMINAL_L11, start=1):
            if cancel_event and cancel_event.is_set():
                break
            scu.select_l11(key)
            time.sleep(delay_sec)
            val, st = lcr.measure_primary(unit_scale=1e6, sim_nominal=nom)
            if st != 0 or abs((val - nom) / nom) * 100.0 > tol_pct:
                time.sleep(retry_delay)
                val, st = lcr.measure_primary(unit_scale=1e6, sim_nominal=nom)

            item = {"slot": slot, "key": key, "nominal": nom, "measured": round(val, 2), "unit": "uH", "lcr_status": st}
            results.append(item)
            if progress_cb:
                progress_cb(slot, len(NOMINAL_L11), item)
    finally:
        try:
            scu.select_l11("OPEN")
        except Exception as exc:
            _logger.warning("Cleanup error in run_l11_calibration (L11=OPEN): %s", exc)

    return results


def run_dmm_all_calibration(
    scu: SCU3499A,
    dmm: DMMDriver,
    cfg: dict,
    cancel_event: Optional[threading.Event] = None,
    stage_cb: Optional[Callable[..., None]] = None,
    before_z11_cb: Optional[Callable[[], bool]] = None,
) -> dict:
    """1-click DMM group calibration (static probe): R9 -> R11 -> Z11 with Pass/Fail evaluation."""
    wire = cfg.get("wire_mode", "4W")
    delay_ms = int(cfg.get("settling_delay_ms", 100))
    sim_delay_ms = int(cfg.get("sim_step_delay_ms", 80))
    lim = cfg.get("limits", {})
    pos0_max = float(lim.get("pos0_max_ohm", 0.25))
    step_min = float(lim.get("step_min_ohm", 0.15))
    z_tol = float(lim.get("zener_tol_pct", 10.0))
    stage = _make_stage_cb(stage_cb)

    r9 = run_resistor_calibration(
        scu, dmm, bank="R9", wire_mode=wire, settling_delay_ms=delay_ms,
        pos0_max=pos0_max, step_min=step_min, cancel_event=cancel_event,
        progress_cb=(lambda c, t, v: stage("R9", c, t, v)) if stage else None,
        sim_step_delay_ms=sim_delay_ms,
    )
    if cancel_event and cancel_event.is_set():
        return {"cancelled": True, "all_passed": False, "r9": r9, "r11": [], "z11": [], "issues": ["Cancelled by operator"]}

    r11 = run_resistor_calibration(
        scu, dmm, bank="R11", wire_mode=wire, settling_delay_ms=delay_ms,
        pos0_max=pos0_max, step_min=step_min, cancel_event=cancel_event,
        progress_cb=(lambda c, t, v: stage("R11", c, t, v)) if stage else None,
        sim_step_delay_ms=sim_delay_ms,
    )
    if cancel_event and cancel_event.is_set():
        return {"cancelled": True, "all_passed": False, "r9": r9, "r11": r11, "z11": [], "issues": ["Cancelled by operator"]}

    if before_z11_cb is not None and not before_z11_cb():
        try:
            scu.safe_reset_all()
        except Exception as exc:
            _logger.warning("Cleanup error before Z11 cancel: %s", exc)
        return {"cancelled": True, "all_passed": False, "r9": r9, "r11": r11, "z11": [], "issues": ["Cancelled by operator"]}

    z11 = run_zener_calibration(
        scu, dmm, settling_delay_ms=delay_ms, tol_pct=z_tol, cancel_event=cancel_event,
        progress_cb=(lambda c, t, v: stage("Z11", c, t, v)) if stage else None,
        sim_step_delay_ms=sim_delay_ms,
    )
    try:
        scu.safe_reset_all()
    except Exception as exc:
        _logger.warning("Cleanup error after Z11: %s", exc)
    if cancel_event and cancel_event.is_set():
        return {"cancelled": True, "all_passed": False, "r9": r9, "r11": r11, "z11": z11, "issues": ["Cancelled by operator"]}

    ev_r9 = evaluate_resistor_sweep(r9, pos0_max=pos0_max, step_min=step_min)
    ev_r11 = evaluate_resistor_sweep(r11, pos0_max=pos0_max, step_min=step_min)
    ev_z11 = evaluate_zener_sweep(z11, tol_pct=z_tol)

    issues: List[str] = []
    if ev_r9["status"] != "PASS":
        issues.append(f"R9 {ev_r9['status']}: Pos0={ev_r9['pos0']:.3f}Ω, stuck={ev_r9['stuck_count']}" + (f" ({'; '.join(ev_r9['faulty_bits'])})" if ev_r9["faulty_bits"] else ""))
    if ev_r11["status"] != "PASS":
        issues.append(f"R11 {ev_r11['status']}: Pos0={ev_r11['pos0']:.3f}Ω, stuck={ev_r11['stuck_count']}" + (f" ({'; '.join(ev_r11['faulty_bits'])})" if ev_r11["faulty_bits"] else ""))
    if ev_z11["status"] != "PASS":
        issues.extend(ev_z11["issues"])

    return {
        "cancelled": False,
        "all_passed": (ev_r9["status"] == "PASS" and ev_r11["status"] == "PASS" and ev_z11["status"] == "PASS"),
        "r9": r9,
        "r11": r11,
        "z11": z11,
        "evals": {"R9": ev_r9, "R11": ev_r11, "Z11": ev_z11},
        "issues": issues,
    }


def run_lcr_all_calibration(
    scu: SCU3499A,
    lcr: LCRE4980A,
    cfg: dict,
    cancel_event: Optional[threading.Event] = None,
    stage_cb: Optional[Callable[..., None]] = None,
) -> dict:
    """1-click LCR E4980A group calibration: C11 -> L11 with Pass/Fail evaluation."""
    delay_ms = int(cfg.get("lcr_settling_delay_ms", 150))
    sim_delay_ms = int(cfg.get("sim_step_delay_ms", 80))
    cl_tol = float(cfg.get("limits", {}).get("cl_tol_pct", 10.0))
    stage = _make_stage_cb(stage_cb)

    c11 = run_c11_calibration(
        scu, lcr, settling_delay_ms=delay_ms, tol_pct=cl_tol, cancel_event=cancel_event,
        progress_cb=(lambda c, t, v: stage("C11", c, t, v)) if stage else None,
        sim_step_delay_ms=sim_delay_ms,
    )
    if cancel_event and cancel_event.is_set():
        return {"cancelled": True, "all_passed": False, "c11": c11, "l11": [], "issues": ["Cancelled by operator"]}

    l11 = run_l11_calibration(
        scu, lcr, settling_delay_ms=delay_ms, tol_pct=cl_tol, cancel_event=cancel_event,
        progress_cb=(lambda c, t, v: stage("L11", c, t, v)) if stage else None,
        sim_step_delay_ms=sim_delay_ms,
    )
    try:
        scu.safe_reset_all()
    except Exception as exc:
        _logger.warning("Cleanup error after L11: %s", exc)
    if cancel_event and cancel_event.is_set():
        return {"cancelled": True, "all_passed": False, "c11": c11, "l11": l11, "issues": ["Cancelled by operator"]}

    ev_c11 = evaluate_cl_sweep("C11", c11, tol_pct=cl_tol)
    ev_l11 = evaluate_cl_sweep("L11", l11, tol_pct=cl_tol)
    issues = ev_c11["issues"] + ev_l11["issues"]

    return {
        "cancelled": False,
        "all_passed": (ev_c11["status"] == "PASS" and ev_l11["status"] == "PASS"),
        "c11": c11,
        "l11": l11,
        "evals": {"C11": ev_c11, "L11": ev_l11},
        "issues": issues,
    }


def run_verification(
    scu: SCU3499A,
    dmm: DMMDriver,
    target: str,
    ref_rows: List[Tuple[int, float]],
    wire_mode: str = "4W",
    settling_delay_ms: int = 100,
    tol_pct: float = 2.0,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[int, int, dict], None]] = None,
    sim_step_delay_ms: int = 80,
) -> dict:
    """Verify R9, R11, or Z11 against stored reference file."""
    if target not in SUPPORTED_VERIFY_TARGETS:
        raise ValueError(f"Unsupported verification target: {target}")
    expected_ref_count = EXPECTED_REF_COUNTS[target]
    if len(ref_rows) != expected_ref_count:
        return {
            "target": target,
            "tol_pct": tol_pct,
            "max_err_pct": 0.0,
            "fail_count": 0,
            "cancelled": bool(cancel_event and cancel_event.is_set()),
            "status": "FAIL",
            "rows": [],
            "issues": [
                f"Invalid reference for {target}: expected {expected_ref_count} rows, got {len(ref_rows)}"
            ],
        }

    rows: List[dict] = []
    delay_sec = max(0.0, sim_step_delay_ms / 1000.0) if scu.simulate else max(0.01, settling_delay_ms / 1000.0)
    max_err_pct = 0.0
    fail_count = 0
    cancelled = bool(cancel_event and cancel_event.is_set())

    try:
        _require_safe_reset(scu, f"{target} verification sweep")
        if target == "Z11":
            dmm.configure_dc_voltage()
        else:
            if target == "R11":
                scu.engage_r11_switch()
            if not (wire_mode == "2W" and getattr(dmm, "_null_active", False)):
                dmm.configure_resistance(wire_mode)

        total = len(ref_rows)
        for idx, (pos, ref_val) in enumerate(ref_rows, start=1):
            if cancel_event and cancel_event.is_set():
                cancelled = True
                break
            if target == "R9":
                scu.set_r9(pos)
                time.sleep(delay_sec)
                meas = dmm.read_resistance(sim_position=pos, bank="R9")
            elif target == "R11":
                scu.set_r11(pos)
                time.sleep(delay_sec)
                meas = dmm.read_resistance(sim_position=pos, bank="R11")
            elif target == "Z11":
                scu.set_zener_biased(pos)
                time.sleep(delay_sec)
                meas = dmm.read_dc_voltage(sim_zener_idx=pos)

            err = round(meas - ref_val, 6)
            if ref_val != 0:
                err_pct = round((err / ref_val) * 100.0, 3)
                passed = abs(err_pct) <= tol_pct
            else:
                passed = abs(meas) <= (0.05 if target in ("R9", "R11") else 1e-6)
                err_pct = 0.0 if passed else 100.0
            if abs(err_pct) > max_err_pct:
                max_err_pct = abs(err_pct)
            if not passed:
                fail_count += 1

            row = {"pos": pos, "ref": ref_val, "meas": meas, "err": err, "err_pct": err_pct, "status": "PASS" if passed else "FAIL"}
            rows.append(row)
            if progress_cb:
                progress_cb(idx, total, row)
    finally:
        for desc, fn in (
            ("scu.safe_reset_all", scu.safe_reset_all),
            ("dmm.to_local", dmm.to_local),
        ):
            try:
                fn()
            except Exception as exc:
                _logger.warning("Cleanup error in run_verification (%s): %s", desc, exc)

    cancelled = cancelled or bool(cancel_event and cancel_event.is_set())
    complete = len(rows) == len(ref_rows)
    issues: List[str] = []
    if cancelled:
        issues.append("Cancelled by operator")
    if not complete:
        issues.append(f"Incomplete verification: measured {len(rows)}/{len(ref_rows)} rows")
    return {
        "target": target,
        "tol_pct": tol_pct,
        "max_err_pct": round(max_err_pct, 3),
        "fail_count": fail_count,
        "cancelled": cancelled,
        "status": "PASS" if (not cancelled and fail_count == 0 and rows and complete) else "FAIL",
        "rows": rows,
        "issues": issues,
    }
