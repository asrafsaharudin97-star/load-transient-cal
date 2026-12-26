"""Build script to create a standalone one-folder distribution using PyInstaller."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from version import APP_EXE_NAME


def ensure_package(pkg_name: str, import_name: str | None = None) -> None:
    mod_name = import_name or pkg_name
    try:
        __import__(mod_name)
    except ImportError:
        print(f"[build_exe] Installing required package '{pkg_name}'...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", pkg_name])


def ensure_ico(asset_dir: Path) -> Path:
    """Auto-detect logo in asset/. If only PNG/JPG, convert to asset/app_icon.ico."""
    # Look for existing .ico first
    ico_candidates = list(asset_dir.glob("*.ico"))
    if ico_candidates:
        print(f"[build_exe] Found icon: {ico_candidates[0]}")
        return ico_candidates[0]

    # Look for png/jpg to convert
    image_candidates: list[Path] = []
    for ext in ("*.png", "*.jpg", "*.jpeg"):
        image_candidates.extend(asset_dir.glob(ext))

    if not image_candidates:
        raise FileNotFoundError(f"No .ico, .png, or .jpg file found in {asset_dir}")

    source_img = image_candidates[0]
    out_ico = asset_dir / "app_icon.ico"
    print(f"[build_exe] Converting {source_img} to {out_ico} with multiple sizes...")

    from PIL import Image

    img = Image.open(source_img)
    icon_sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(out_ico, format="ICO", sizes=icon_sizes)
    return out_ico


def make_zip(dist_dir: Path) -> Path:
    """Compress the one-folder distribution into dist/<APP_EXE_NAME>.zip."""
    zip_path = dist_dir / f"{APP_EXE_NAME}.zip"
    if zip_path.exists():
        zip_path.unlink()
    archive = shutil.make_archive(str(dist_dir / APP_EXE_NAME), "zip", dist_dir, APP_EXE_NAME)
    print(f"[build_exe] Packed distribution -> {archive}")
    return Path(archive)


def build() -> None:
    base_dir = Path(__file__).resolve().parent
    asset_dir = base_dir / "asset"
    dist_dir = base_dir / "dist"
    build_dir = base_dir / "build"
    app_output_dir = dist_dir / APP_EXE_NAME

    print("[build_exe] Synchronizing version metadata...")
    subprocess.check_call([sys.executable, str(build_dir / "sync_version.py")], cwd=base_dir)

    print("[build_exe] Checking build dependencies...")
    ensure_package("Pillow", "PIL")
    ensure_package("pyinstaller", "PyInstaller")

    ico_path = ensure_ico(asset_dir)
    ver_info_path = build_dir / "file_version_info.txt"
    work_path = build_dir / "pyinstaller_work"

    pyinstaller_cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onedir",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--workpath",
        str(work_path),
        "--name",
        APP_EXE_NAME,
        f"--icon={ico_path}",
        f"--version-file={ver_info_path}",
        f"--add-data={asset_dir};asset",
        "--hidden-import",
        "matplotlib.backends.backend_tkagg",
        "--hidden-import",
        "openpyxl",
        "--hidden-import",
        "pyvisa",
        "--hidden-import",
        "_build_meta",
        str(base_dir / "main.py"),
    ]

    print("[build_exe] Running PyInstaller command:")
    print(" ".join(pyinstaller_cmd))
    subprocess.check_call(pyinstaller_cmd, cwd=base_dir)

    # Copy config.json to dist/<APP_EXE_NAME>/config.json
    src_config = base_dir / "config.json"
    if src_config.exists():
        dest_config = app_output_dir / "config.json"
        print(f"[build_exe] Copying config.json -> {dest_config}")
        shutil.copy2(src_config, dest_config)

    # Ensure calibration/, Reports/, and Logs/ folders exist cleanly in dist/<APP_EXE_NAME>/
    for folder in ("calibration", "Reports", "Logs"):
        folder_path = app_output_dir / folder
        folder_path.mkdir(parents=True, exist_ok=True)
        print(f"[build_exe] Ensuring folder exists: {folder_path}")

    # Copy calibration template files (reference .txt files) if they exist
    src_cal = base_dir / "calibration"
    dest_cal = app_output_dir / "calibration"
    if src_cal.exists():
        for txt_file in src_cal.glob("*.txt"):
            shutil.copy2(txt_file, dest_cal / txt_file.name)
            print(f"[build_exe] Copied reference {txt_file.name} to {dest_cal}")

    exe_file = app_output_dir / f"{APP_EXE_NAME}.exe"
    if exe_file.exists():
        print(f"[build_exe] SUCCESS: Build completed successfully at {exe_file}")
    else:
        print(f"[build_exe] ERROR: Executable not found at expected path: {exe_file}")
        sys.exit(1)

    if "--zip" in sys.argv:
        make_zip(dist_dir)


if __name__ == "__main__":
    build()
