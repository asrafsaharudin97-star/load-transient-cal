"""Single Source of Truth (SSOT) for application metadata, version, and frozen-safe paths."""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path
from typing import Tuple

APP_NAME = "Load Transient Cal"
APP_EXE_NAME = "LoadTransientCal"
APP_VERSION = "1.0.0"
APP_PUBLISHER = "Muhammad Asraf"
APP_DESCRIPTION = "Load Transient Calibration Station"

try:
    from _build_meta import BUILD_DATE as _GENERATED_BUILD_DATE  # type: ignore[import-not-found]
except ImportError:
    _GENERATED_BUILD_DATE = None

BUILD_DATE = str(_GENERATED_BUILD_DATE) if _GENERATED_BUILD_DATE else f"{date.today().isoformat()}-dev"


def get_version_tuple(version: str = APP_VERSION) -> Tuple[int, int, int, int]:
    """Convert a version string (e.g. '1.0.0' or '1.2.3-beta') to a 4-int Windows tuple."""
    core = re.split(r"[-+]", str(version).strip(), maxsplit=1)[0]
    parts: list[int] = []
    for token in core.split("."):
        token = token.strip()
        if not token:
            continue
        match = re.match(r"\d+", token)
        parts.append(int(match.group(0)) if match else 0)
    while len(parts) < 4:
        parts.append(0)
    return (parts[0], parts[1], parts[2], parts[3])


def get_version_string() -> str:
    """Return full human-readable version string including build date."""
    return f"{APP_NAME} v{APP_VERSION} ({BUILD_DATE})"


def get_window_title() -> str:
    """Return window title using the centralized application name and version."""
    return f"{APP_NAME} v{APP_VERSION}"


def resolve_frozen_path(rel_path: str | Path, base_dir: Path) -> Path:
    """Resolve a config/asset path safely in frozen and dev environments.

    Priority order:
      1. Folder beside sys.executable (passed as ``base_dir`` when frozen)
      2. PyInstaller extraction folder (``sys._MEIPASS``)
      3. Development source root (folder containing ``version.py``)
    Falls back to ``base_dir / rel_path`` if none exist.
    """
    rel = Path(rel_path)
    if rel.is_absolute():
        return rel

    candidates: list[Path] = [Path(base_dir) / rel]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / rel)
    candidates.append(Path(__file__).resolve().parent / rel)

    for candidate in candidates:
        if candidate.exists():
            return candidate
    return Path(base_dir) / rel
