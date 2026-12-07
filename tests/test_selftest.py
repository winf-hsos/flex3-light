"""The self-test of the built app (packaging/launcher.py), run from source: what the update runs on a new version
before it may replace the running one. Needs ffmpeg on the PATH."""
from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg on the PATH")
def test_selftest_splits_a_recording_and_loads_the_window(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEX3_LIGHT_ENCODER", "x264")     # the same on every machine, with or without NVIDIA
    spec = importlib.util.spec_from_file_location("launcher", ROOT / "packaging" / "launcher.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    launcher.selftest(tmp_path)
    report = (tmp_path / "selftest.txt").read_text(encoding="utf-8")
    assert report.startswith("ok flex3-light"), report
    assert "screen.mp4 2.0 s" in report and "camera.mp4 2.0 s" in report and "mix.mp4 2.0 s" in report
