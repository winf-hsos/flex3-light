"""Entry point of the built app: FLEX3 Light.exe opens the window (recorder.main).

`FLEX3 Light.exe --selftest <folder>` instead checks, without opening the window, that this copy of the app can do
its work on this computer: the bundled ffmpeg splits a short invented recording into screen, camera and program mix
as after a lecture, and what the window needs (pythonnet under .NET Framework, WinForms and WebView2) loads. It
writes `selftest.txt` into the folder, whose first line starts with "ok" when everything worked. The one-click update
runs it on a new version before that version may replace the running one (updates.py).

Updating itself uses two more parameters, `--install-zip` and `--finish-update`; updates.command reads them.
"""
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):  # run from the repository: the app's modules are in its root
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def window_check() -> str:
    """Load what the window needs, without opening it. This is where an app extracted from a ZIP with the mark of
    the web fails without FLEX3 Light.exe.config (Markwise 0.2.0)."""
    import webview.platforms.winforms as winforms

    if winforms.is_chromium:
        import webview.platforms.edgechromium  # noqa: F401 (loads the WebView2 assemblies)
        return "WebView2"
    return "no WebView2 runtime"


def split_check(folder: Path) -> str:
    """Make two seconds of a recording as OBS writes it (the wide canvas with screen and camera, with sound) and
    split it as after a lecture: screen, camera and program mix, each checked for its length by split itself."""
    import subprocess

    import hardware
    import split

    source = folder / "recording.mkv"
    canvas = f"{2 * split.FIELD_W}x{split.FIELD_H}"
    subprocess.run([hardware.ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={canvas}:r=30:d=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", "-shortest", str(source)],
                   check=True, stdin=subprocess.DEVNULL, capture_output=True, creationflags=hardware.NO_WINDOW)
    tracks = [folder / "screen.mp4", folder / "camera.mp4", folder / "mix.mp4"]
    split.split_recording(source, tracks[0], tracks[1], mix_out=tracks[2])
    encoder = "NVENC" if hardware.nvenc() else "x264"
    return f"split {', '.join(f'{t.name} {split.duration(t):.1f} s' for t in tracks)} with {encoder}"


def selftest(folder: Path) -> None:
    import traceback

    folder.mkdir(parents=True, exist_ok=True)
    report = folder / "selftest.txt"
    try:
        from version import __version__
        import recorder  # noqa: F401 (everything the window imports, OBS's client among it)

        done = split_check(folder)
        window = window_check()
        report.write_text(f"ok flex3-light {__version__}: {done}; window: {window}\n", encoding="utf-8")
    except Exception:  # noqa: BLE001 (the report is the point)
        report.write_text("failed\n" + traceback.format_exc(), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--selftest":
        selftest(Path(sys.argv[2]))
    elif len(sys.argv) > 1 and sys.argv[1] in ("--install-zip", "--finish-update"):
        import updates

        code = updates.command(sys.argv)
        sys.exit(2 if code is None else code)  # 2: the parameters did not fit; no window opens instead
    else:
        import recorder

        recorder.main()
