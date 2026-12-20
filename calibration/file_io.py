"""Calibration file I/O with exact LabVIEW LoadChangeTransientV210 format compatibility."""

from __future__ import annotations

import math
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import List, Tuple

_EXPECTED_COUNTS = {"R9": 64, "R11": 64, "Z11": 6, "C11": 3, "L11": 3}


def _require_finite(file_path: Path, value: object, label: str) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{file_path.name}: invalid {label} value {value!r}") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{file_path.name}: non-finite {label} value {value!r}")
    return numeric


def _backup_if_exists(file_path: Path) -> Path | None:
    """Copy an existing calibration file into Backup/ with a collision-safe timestamp."""
    if not file_path.exists():
        return None
    backup_dir = file_path.parent / "Backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup_path = backup_dir / f"{file_path.stem}_{stamp}{file_path.suffix}"
    counter = 1
    while backup_path.exists():
        backup_path = backup_dir / f"{file_path.stem}_{stamp}_{counter}{file_path.suffix}"
        counter += 1
    shutil.copy2(file_path, backup_path)
    return backup_path


def _atomic_write_bytes(file_path: Path, payload: bytes) -> None:
    """Write bytes via a temp file in the same directory, then atomically replace."""
    fd, tmp_name = tempfile.mkstemp(prefix=f".{file_path.name}.", suffix=".tmp", dir=str(file_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, file_path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _validate_row_count(bank: str, file_path: Path, count: int) -> None:
    expected = _EXPECTED_COUNTS[bank]
    if count != expected:
        raise ValueError(f"{file_path.name}: expected {expected} rows for {bank}, got {count}")


def _read_numeric_rows(file_path: Path) -> List[Tuple[int, float]]:
    rows: List[Tuple[int, float]] = []
    for lineno, raw in enumerate(file_path.read_text(encoding="ascii").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            raise ValueError(
                f"{file_path.name}: line {lineno}: expected at least 2 tab-separated columns, got {len(parts)}"
            )
        try:
            pos = float(parts[0])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{file_path.name}: line {lineno}: invalid position value {parts[0]!r}") from exc
        try:
            val = float(parts[1])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{file_path.name}: line {lineno}: invalid numeric value {parts[1]!r}") from exc
        if not math.isfinite(pos) or not math.isfinite(val):
            raise ValueError(
                f"{file_path.name}: line {lineno}: non-finite numeric value "
                f"(position={parts[0]!r}, value={parts[1]!r})"
            )
        rows.append((int(round(pos)), val))
    return rows


def write_resistor_cal(file_path: Path, values: List[float]) -> Path | None:
    """Write R9.txt or R11.txt in exact LabVIEW format: 0.000\\t0.278\\r\\n (64 rows)."""
    bank = "R11" if file_path.stem.upper() == "R11" else "R9"
    _validate_row_count(bank, file_path, len(values))
    for val in values:
        _require_finite(file_path, val, "resistor value")
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    lines = [f"{float(idx):.3f}\t{float(val):.3f}" for idx, val in enumerate(values)]
    _atomic_write_bytes(file_path, ("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup


def read_resistor_cal(file_path: Path) -> List[Tuple[int, float]]:
    """Read R9.txt or R11.txt returning list of (position, ohms)."""
    return _read_numeric_rows(file_path)


def write_zener_cal(file_path: Path, rows: List[Tuple[int, float]]) -> Path | None:
    """Write Z11.txt in exact LabVIEW descending format: 6.000000\\t8.200000\\r\\n."""
    _validate_row_count("Z11", file_path, len(rows))
    for idx, val in rows:
        _require_finite(file_path, idx, "zener position")
        _require_finite(file_path, val, "zener voltage")
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    ordered = sorted(rows, key=lambda item: item[0], reverse=True)
    lines = [f"{float(idx):.6f}\t{float(val):.6f}" for idx, val in ordered]
    _atomic_write_bytes(file_path, ("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup


def read_zener_cal(file_path: Path) -> List[Tuple[int, float]]:
    """Read Z11.txt preserving stored order (descending 6..1)."""
    return _read_numeric_rows(file_path)


def write_c11(file_path: Path, values: List[float]) -> Path | None:
    """Write C11.txt: 1\\t1.5\\r\\n."""
    _validate_row_count("C11", file_path, len(values))
    for val in values:
        _require_finite(file_path, val, "capacitance value")
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    lines = [f"{idx}\t{float(val):.1f}" for idx, val in enumerate(values, start=1)]
    _atomic_write_bytes(file_path, ("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup


def write_l11(file_path: Path, values: List[int]) -> Path | None:
    """Write L11.txt: 1\\t56\\r\\n."""
    _validate_row_count("L11", file_path, len(values))
    for val in values:
        _require_finite(file_path, val, "inductance value")
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    lines = [f"{idx}\t{int(round(val))}" for idx, val in enumerate(values, start=1)]
    _atomic_write_bytes(file_path, ("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup


def write_verify_dump(file_path: Path, rows: List[dict]) -> Path | None:
    """Write verification dump file (e.g. R9 dump.txt)."""
    for r in rows:
        for key in ("pos", "ref", "meas", "err", "err_pct"):
            _require_finite(file_path, r[key], key)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(file_path)
    lines = ["pos\tref\tmeas\terr\terr%\tstatus"]
    for r in rows:
        lines.append(
            f"{r['pos']}\t{r['ref']:.4f}\t{r['meas']:.4f}\t{r['err']:.4f}\t{r['err_pct']:.3f}\t{r['status']}"
        )
    _atomic_write_bytes(file_path, ("\r\n".join(lines) + "\r\n").encode("ascii"))
    return backup
