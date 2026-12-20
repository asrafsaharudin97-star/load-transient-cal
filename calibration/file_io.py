"""Calibration file I/O with exact LabVIEW LoadChangeTransientV210 format compatibility."""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import List, Tuple


def _backup_if_exists(file_path: Path) -> Path | None:
    """Copy an existing calibration file into Backup/ with a timestamp before overwriting."""
    if not file_path.exists():
        return None
    backup_dir = file_path.parent / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"{file_path.stem}_{stamp}{file_path.suffix}"
    shutil.copy2(file_path, backup_path)
    return backup_path


def write_resistor_cal(file_path: Path, values: List[float]) -> Path | None:
    """Write R9.txt or R11.txt in exact LabVIEW format: 0.000\\t0.278\\r\\n (64 rows)."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    lines = [f"{float(idx):.3f}\t{float(val):.3f}" for idx, val in enumerate(values)]
    file_path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup


def read_resistor_cal(file_path: Path) -> List[Tuple[int, float]]:
    """Read R9.txt or R11.txt returning list of (position, ohms)."""
    rows: List[Tuple[int, float]] = []
    for raw in file_path.read_text(encoding="ascii").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        rows.append((int(round(float(parts[0]))), float(parts[1])))
    return rows


def write_zener_cal(file_path: Path, rows: List[Tuple[int, float]]) -> Path | None:
    """Write Z11.txt in exact LabVIEW descending format: 6.000000\\t8.200000\\r\\n."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    ordered = sorted(rows, key=lambda item: item[0], reverse=True)
    lines = [f"{float(idx):.6f}\t{float(val):.6f}" for idx, val in ordered]
    file_path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup


def read_zener_cal(file_path: Path) -> List[Tuple[int, float]]:
    """Read Z11.txt preserving stored order (descending 6..1)."""
    rows: List[Tuple[int, float]] = []
    for raw in file_path.read_text(encoding="ascii").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        rows.append((int(round(float(parts[0]))), float(parts[1])))
    return rows


def write_c11(file_path: Path, values: List[float]) -> Path | None:
    """Write C11.txt: 1\\t1.5\\r\\n."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    lines = [f"{idx}\t{float(val):.1f}" for idx, val in enumerate(values, start=1)]
    file_path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup


def write_l11(file_path: Path, values: List[int]) -> Path | None:
    """Write L11.txt: 1\\t56\\r\\n."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    lines = [f"{idx}\t{int(round(val))}" for idx, val in enumerate(values, start=1)]
    file_path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup


def write_verify_dump(file_path: Path, rows: List[dict]) -> Path | None:
    """Write verification dump file (e.g. R9 dump.txt)."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    lines = ["pos\tref\tmeas\terr\terr%\tstatus"]
    for r in rows:
        lines.append(
            f"{r['pos']}\t{r['ref']:.4f}\t{r['meas']:.4f}\t{r['err']:.4f}\t{r['err_pct']:.3f}\t{r['status']}"
        )
    file_path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup
