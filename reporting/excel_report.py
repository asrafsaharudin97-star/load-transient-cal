"""Excel (.xlsx) v6 calibration report generator with embedded native charts for all 5 banks."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill

from calibration.engine import evaluate_cl_sweep, evaluate_resistor_sweep, evaluate_zener_sweep
from version import APP_NAME, APP_VERSION, get_version_string

_HEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="0F172A")
_PASS_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_PASS_FONT = Font(name="Calibri", size=10, bold=True, color="166534")
_WARN_FILL = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
_WARN_FONT = Font(name="Calibri", size=10, bold=True, color="92400E")
_FAIL_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
_FAIL_FONT = Font(name="Calibri", size=10, bold=True, color="991B1B")


def _style_headers(ws, row_idx: int, col_count: int) -> None:
    for col in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")


def _style_status(cell, status: str) -> None:
    s = status.upper()
    if s in ("PASS", "OK"):
        cell.fill, cell.font = _PASS_FILL, _PASS_FONT
    elif "WARN" in s:
        cell.fill, cell.font = _WARN_FILL, _WARN_FONT
    else:
        cell.fill, cell.font = _FAIL_FILL, _FAIL_FONT
    cell.alignment = Alignment(horizontal="center")


def _auto_fit(ws, min_width: int = 12, max_width: int = 38) -> None:
    for col in ws.columns:
        max_len = max((len("" if c.value is None else str(c.value)) for c in col), default=0)
        ws.column_dimensions[col[0].column_letter].width = max(min_width, min(max_width, max_len + 3))


def generate_excel_report(
    output_dir: Path,
    config: dict,
    r9_values: Optional[List[float]] = None,
    r11_values: Optional[List[float]] = None,
    z11_rows: Optional[List[Tuple[int, float]]] = None,
    c11_rows: Optional[List[dict]] = None,
    l11_rows: Optional[List[dict]] = None,
    verify_result: Optional[dict] = None,
) -> Path:
    """Create timestamped .xlsx calibration report with embedded charts for all active banks."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = output_dir / f"LoadTransient_CalReport_{stamp}.xlsx"
    counter = 2
    while out_path.exists():
        out_path = output_dir / f"LoadTransient_CalReport_{stamp}_{counter}.xlsx"
        counter += 1

    wb = Workbook()
    ws_sum = wb.active
    ws_sum.title = "Summary"

    ws_sum["A1"] = f"{APP_NAME} — Calibration Report (v{APP_VERSION})"
    ws_sum["A1"].font = _TITLE_FONT
    meta = [
        ("Software Version", get_version_string()),
        ("Generated At", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("Operator / Jig ID", f"{config.get('operator_name', '-')}  |  {config.get('jig_id', '-')}"),
        ("Execution Mode", "SIMULATE" if config.get("simulate", False) else "LIVE BENCH"),
        ("3499A SCU", config.get("scu_address", "GPIB0::9::INSTR")),
        ("DMM", f"{config.get('dmm_address', '')} ({config.get('dmm_model', '34401A')} · {config.get('wire_mode', '4W')})"),
        ("E4980A LCR Meter", f"{config.get('lcr_address', 'GPIB0::17::INSTR')} (C11={config.get('lcr_c11_freq_hz', 1000)}Hz, L11={config.get('lcr_l11_freq_hz', 10000)}Hz)"),
    ]
    for idx, (k, v) in enumerate(meta, start=3):
        ws_sum.cell(row=idx, column=1, value=k).font = Font(bold=True)
        ws_sum.cell(row=idx, column=2, value=v)

    sum_row = 11
    for col, hdr in enumerate(["Module", "Points", "Key Metric / Diagnostics", "Status"], start=1):
        ws_sum.cell(row=sum_row, column=col, value=hdr)
    _style_headers(ws_sum, sum_row, 4)

    lim = config.get("limits", {})
    pos0_max = float(lim.get("pos0_max_ohm", 0.25))
    step_min = float(lim.get("step_min_ohm", 0.15))
    z_tol = float(lim.get("zener_tol_pct", 10.0))
    cl_tol = float(lim.get("cl_tol_pct", 10.0))

    def _add_resistor(sheet_name: str, title: str, values: List[float]) -> None:
        nonlocal sum_row
        ev = evaluate_resistor_sweep(values, pos0_max=pos0_max, step_min=step_min)
        diag = f"Pos0={ev['pos0']:.3f} Ω | Avg Δ={ev['avg_step']:.3f} Ω"
        if ev["faulty_bits"]:
            diag += " | Fault: " + "; ".join(ev["faulty_bits"])
        sum_row += 1
        ws_sum.cell(row=sum_row, column=1, value=title)
        ws_sum.cell(row=sum_row, column=2, value=len(values))
        ws_sum.cell(row=sum_row, column=3, value=diag)
        st_c = ws_sum.cell(row=sum_row, column=4, value=ev["status"])
        _style_status(st_c, ev["status"])

        ws = wb.create_sheet(title=sheet_name)
        ws.append(["Position", "Resistance (Ohm)", "Step Delta (Ohm)", "Check"])
        _style_headers(ws, 1, 4)
        for r in ev["rows"]:
            ws.append([r["pos"], r["ohms"], r["delta"], r["status"]])
            _style_status(ws.cell(row=ws.max_row, column=4), r["status"])

        chart = LineChart()
        chart.title = f"{title} — Resistance vs Position"
        chart.y_axis.title = "Resistance (Ohm)"
        chart.x_axis.title = "Position (0-63)"
        chart.style = 10
        chart.width, chart.height = 18, 10
        chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=len(values) + 1), titles_from_data=True)
        chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=len(values) + 1))
        ws.add_chart(chart, "F2")
        _auto_fit(ws)

    if r9_values:
        _add_resistor("R9_Cal", "R9 Permanent Load", r9_values)
    if r11_values:
        _add_resistor("R11_Cal", "R11 Switched Load", r11_values)

    if z11_rows:
        ev_z = evaluate_zener_sweep(z11_rows, tol_pct=z_tol)
        ordered = sorted(z11_rows, key=lambda x: x[0], reverse=True)
        sum_row += 1
        ws_sum.cell(row=sum_row, column=1, value="Z11 Zener Bank")
        ws_sum.cell(row=sum_row, column=2, value=len(ordered))
        ws_sum.cell(row=sum_row, column=3, value=f"Z6={ordered[0][1]:.3f} V -> Z1={ordered[-1][1]:.3f} V")
        st_c = ws_sum.cell(row=sum_row, column=4, value=ev_z["status"])
        _style_status(st_c, ev_z["status"])

        ws_z = wb.create_sheet(title="Z11_Cal")
        ws_z.append(["Zener No.", "Measured (V)", "Nominal (V)", "Err %", "Status"])
        _style_headers(ws_z, 1, 5)
        for r in ev_z["rows"]:
            ws_z.append([r["idx"], round(r["volts"], 6), r["nominal"], r["err_pct"], r["status"]])
            _style_status(ws_z.cell(row=ws_z.max_row, column=5), r["status"])

        chart = BarChart()
        chart.title = "Z11 Zener Bank Voltage Profile"
        chart.y_axis.title = "Voltage (V)"
        chart.x_axis.title = "Zener Stage (6 -> 1)"
        chart.style = 11
        chart.width, chart.height = 16, 10
        chart.add_data(Reference(ws_z, min_col=2, min_row=1, max_row=len(ordered) + 1), titles_from_data=True)
        chart.set_categories(Reference(ws_z, min_col=1, min_row=2, max_row=len(ordered) + 1))
        ws_z.add_chart(chart, "G2")
        _auto_fit(ws_z)

    if c11_rows or l11_rows:
        ws_cl = wb.create_sheet(title="C11_L11")
        if c11_rows:
            ev_c = evaluate_cl_sweep("C11", c11_rows, tol_pct=cl_tol)
            sum_row += 1
            ws_sum.cell(row=sum_row, column=1, value="C11 Capacitor Bank (E4980A)")
            ws_sum.cell(row=sum_row, column=2, value=len(ev_c["rows"]))
            ws_sum.cell(row=sum_row, column=3, value=", ".join(f"{r['measured']}uF" for r in ev_c["rows"]))
            _style_status(ws_sum.cell(row=sum_row, column=4, value=ev_c["status"]), ev_c["status"])

            ws_cl.append(["C11 Slot", "Nominal (uF)", "Measured (uF)", "Err %", "E4980A Status", "Check"])
            _style_headers(ws_cl, 1, 6)
            for r in ev_c["rows"]:
                ws_cl.append([r["slot"], r["nominal"], r["measured"], r["err_pct"], r["lcr_status"], r["status"]])
                _style_status(ws_cl.cell(row=ws_cl.max_row, column=6), r["status"])

            c_chart = BarChart()
            c_chart.title = "C11 Capacitance (Nominal vs Measured uF)"
            c_chart.y_axis.title = "uF"
            c_chart.width, c_chart.height = 14, 8
            c_chart.add_data(Reference(ws_cl, min_col=2, max_col=3, min_row=1, max_row=len(ev_c["rows"]) + 1), titles_from_data=True)
            c_chart.set_categories(Reference(ws_cl, min_col=1, min_row=2, max_row=len(ev_c["rows"]) + 1))
            ws_cl.add_chart(c_chart, "H2")
            ws_cl.append([])

        if l11_rows:
            ev_l = evaluate_cl_sweep("L11", l11_rows, tol_pct=cl_tol)
            sum_row += 1
            ws_sum.cell(row=sum_row, column=1, value="L11 Inductor Bank (E4980A)")
            ws_sum.cell(row=sum_row, column=2, value=len(ev_l["rows"]))
            ws_sum.cell(row=sum_row, column=3, value=", ".join(f"{r['measured']}uH" for r in ev_l["rows"]))
            _style_status(ws_sum.cell(row=sum_row, column=4, value=ev_l["status"]), ev_l["status"])

            ws_cl.append(["L11 Slot", "Nominal (uH)", "Measured (uH)", "Err %", "E4980A Status", "Check"])
            hdr_row = ws_cl.max_row
            _style_headers(ws_cl, hdr_row, 6)
            for r in ev_l["rows"]:
                ws_cl.append([r["slot"], r["nominal"], r["measured"], r["err_pct"], r["lcr_status"], r["status"]])
                _style_status(ws_cl.cell(row=ws_cl.max_row, column=6), r["status"])

            l_chart = BarChart()
            l_chart.title = "L11 Inductance (Nominal vs Measured uH)"
            l_chart.y_axis.title = "uH"
            l_chart.width, l_chart.height = 14, 8
            l_chart.add_data(Reference(ws_cl, min_col=2, max_col=3, min_row=hdr_row, max_row=hdr_row + len(ev_l["rows"])), titles_from_data=True)
            l_chart.set_categories(Reference(ws_cl, min_col=1, min_row=hdr_row + 1, max_row=hdr_row + len(ev_l["rows"])))
            ws_cl.add_chart(l_chart, "H16")
        _auto_fit(ws_cl)

    if verify_result and verify_result.get("rows"):
        v_rows = verify_result["rows"]
        sum_row += 1
        ws_sum.cell(row=sum_row, column=1, value=f"Verify {verify_result['target']}")
        ws_sum.cell(row=sum_row, column=2, value=len(v_rows))
        ws_sum.cell(row=sum_row, column=3, value=f"Max Error = {verify_result['max_err_pct']:.2f}% (Tol ±{verify_result['tol_pct']}%)")
        _style_status(ws_sum.cell(row=sum_row, column=4, value=verify_result["status"]), verify_result["status"])

        ws_v = wb.create_sheet(title="Verify")
        ws_v.append(["Position", "RefVal", "Measured", "Error", "Error %", "Status"])
        _style_headers(ws_v, 1, 6)
        for r in v_rows:
            ws_v.append([r["pos"], r["ref"], r["meas"], r["err"], r["err_pct"], r["status"]])
            _style_status(ws_v.cell(row=ws_v.max_row, column=6), r["status"])

        chart = LineChart()
        chart.title = f"Verify {verify_result['target']} — Error % vs Position"
        chart.y_axis.title = "Error (%)"
        chart.x_axis.title = "Position"
        chart.style = 12
        chart.width, chart.height = 18, 10
        chart.add_data(Reference(ws_v, min_col=5, min_row=1, max_row=len(v_rows) + 1), titles_from_data=True)
        chart.set_categories(Reference(ws_v, min_col=1, min_row=2, max_row=len(v_rows) + 1))
        ws_v.add_chart(chart, "H2")
        _auto_fit(ws_v)

    _auto_fit(ws_sum)
    wb.save(out_path)
    return out_path
