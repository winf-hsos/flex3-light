"""Build FLEX3 Light for another computer: a folder with FLEX3 Light.exe and its libraries, and the ZIP of a release.

    python tools/build_exe.py [--ffmpeg <ffmpeg.exe>] [--zip]

1. builds the app with PyInstaller into dist/FLEX3 Light (FLEX3 Light.exe, _internal with Python, the libraries,
   ui.html, the icon and ffmpeg) and puts FLEX3 Light.exe.config next to the exe;
2. with --zip, adds "Bitte zuerst lesen.txt" and packs the folder, as "FLEX3 Light/...", into
   dist/FLEX3-Light-<version>.zip: the asset of a release on GitHub that the update check looks for (updates.py).

One folder instead of one file since 2026-12-07: a single exe unpacked itself into a temporary folder at every start,
and the one-click update replaces a folder. Releases are built by .github/workflows/release.yml on a Windows machine
of GitHub, not here. ffmpeg needs libx264 (and h264_nvenc for NVIDIA cards); without --ffmpeg it is taken from the
PATH. Needs `pip install pyinstaller`.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from updates import EXE, NAME  # noqa: E402
from version import __version__  # noqa: E402

VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(filevers=({v}, 0), prodvers=({v}, 0)),
  kids=[
    StringFileInfo([StringTable('040704b0', [
      StringStruct('CompanyName', 'Hochschule Osnabrück'),
      StringStruct('FileDescription', '{name}'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('ProductName', '{name}'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [0x0407, 1200])])
  ]
)
"""


# Left out of the app. The text recognition of the server's pipeline (RapidOCR with OpenCV, onnxruntime and Shapely)
# came along through the lazy import in pipeline/ocr.py, which the app never runs, and made up some 180 of 418 MB in
# 0.2.1; numpy and Pillow stay, since pipeline modules the app imports load them at the top.
EXCLUDED = ("pytest", "matplotlib", "IPython", "rapidocr", "cv2", "onnxruntime", "shapely", "pyclipper", "omegaconf")


def build(ffmpeg: Path) -> Path:
    work = ROOT / "build"
    work.mkdir(exist_ok=True)
    numbers = (__version__.split(".") + ["0", "0"])[:3]
    version_file = work / "version.txt"
    version_file.write_text(VERSION_INFO.format(v=", ".join(numbers), version=__version__, name=NAME), encoding="utf-8")
    data = [(ROOT / "ui.html", "."), (ROOT / "assets" / "icon.ico", "assets"), (ROOT / "LICENSE", "."),
            (ROOT / "pipeline" / "prompts", "pipeline/prompts"), (ROOT / "pipeline" / "templates", "pipeline/templates")]
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed",
               "--name", NAME, "--icon", str(ROOT / "assets" / "icon.ico"), "--version-file", str(version_file),
               "--paths", str(ROOT), "--add-binary", f"{ffmpeg};.", "--collect-all", "webview",
               *[arg for source, target in data for arg in ("--add-data", f"{source};{target}")],
               *[arg for module in EXCLUDED for arg in ("--exclude-module", module)],
               "--distpath", str(ROOT / "dist"), "--workpath", str(work), "--specpath", str(work),
               str(ROOT / "packaging" / "launcher.py")]
    print("+", subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, check=True, cwd=ROOT)
    app = ROOT / "dist" / NAME
    shutil.copy2(ROOT / "packaging" / f"{EXE}.config", app / f"{EXE}.config")
    slipped = [name for name in ("cv2", "onnxruntime", "rapidocr", "shapely") if (app / "_internal" / name).exists()]
    if slipped:
        sys.exit(f"the server's text recognition slipped into the app: {', '.join(slipped)}")
    return app


def pack(app: Path) -> Path:
    """Put the read-me into the app folder and pack the folder into FLEX3-Light-<version>.zip next to it."""
    text = (ROOT / "packaging" / "read-me-first.de.txt").read_text(encoding="utf-8").replace("{version}", __version__)
    (app / "Bitte zuerst lesen.txt").write_text(text, encoding="utf-8-sig")   # with BOM, so Notepad shows the umlauts
    target = app.parent / f"FLEX3-Light-{__version__}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(app.rglob("*")):
            if path.is_file():
                archive.write(path, Path(NAME) / path.relative_to(app))
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ffmpeg", type=Path, help="ffmpeg.exe to bundle (default: the one on the PATH)")
    parser.add_argument("--zip", action="store_true", help="also pack the release ZIP")
    args = parser.parse_args()
    ffmpeg = args.ffmpeg or (Path(found) if (found := shutil.which("ffmpeg")) else None)
    if not ffmpeg or not ffmpeg.exists():
        sys.exit("ffmpeg.exe not found: put it on the PATH or pass --ffmpeg")
    app = build(ffmpeg)
    size = sum(p.stat().st_size for p in app.rglob("*") if p.is_file())
    print(f"{app} ({size / 2**20:.0f} MB)")
    if args.zip:
        target = pack(app)
        print(f"{target} ({target.stat().st_size / 2**20:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
