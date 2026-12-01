"""The computer's sound is mixed into the recording unless the lecturer switches it off."""
from __future__ import annotations

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import core  # noqa: E402

scene = core.scene


class RecordingObs:
    def __init__(self):
        self.calls = []

    def request(self, kind, data=None, check=True):
        self.calls.append((kind, data))
        return {}


def mutes(o):
    return [d["inputMuted"] for k, d in o.calls if k == "SetInputMute" and d["inputName"] == scene.DESKTOP_AUDIO]


def test_the_switch_mutes_the_computers_sound_or_not():
    o = RecordingObs()
    scene.apply(o, desktop_audio=True)
    scene.apply(o, desktop_audio=False)
    scene.apply(o)                                  # other changes leave it as it is
    assert mutes(o) == [False, True]


def test_the_option_reaches_obs_but_never_during_a_recording():
    c = types.SimpleNamespace(session=None, applied=0, options={"desktop_audio": True, "hide_taskbar": True})
    c.apply_devices = lambda: setattr(c, "applied", c.applied + 1)
    core.Core.set_option(c, "desktop_audio", False)
    assert c.options["desktop_audio"] is False and c.applied == 1
    c.session = object()                            # never during a recording
    core.Core.set_option(c, "desktop_audio", True)
    assert c.options["desktop_audio"] is False and c.applied == 1
