"""Raw OBS minutes, split on the server (since 2026-12-08).

Until 0.2.4 the app split every minute OBS wrote into screen, camera and program mix itself and
uploaded the three tracks. On a laptop without NVIDIA that cost so much CPU that OBS reported an
overloaded encoder (first external test, 2026-12-08). Since then the app may upload the minute as
OBS wrote it, a "canvas" part: 3840x1200, the screen field left, the camera field right. The header
X-Canvas carries what the split needs:

    {"screen_size": [w, h], "camera": true, "freeze": [[a, b], ...]}

screen_size is the screen image top left in its field, freeze the spans in seconds of this minute
where the screen track stands still (Alt+Tab, privacy key). The app sends a minute only once no
span into it is open any more, so a minute is final when it arrives and is split right away.

A thread splits each minute into parts/screen, parts/camera and parts/mix, the parts older apps
upload themselves, so completing and joining stay the same for both kinds. It survives a restart:
a minute counts as split once NNNN.done next to it holds the hash of the minute it was split from.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Callable

from .worker import ROOT  # noqa: F401  (puts the repository root on sys.path)

import split  # noqa: E402

logger = logging.getLogger(__name__)

TRACK = "canvas"
MAX_FREEZE = 200
FIELD_W, FIELD_H = split.FIELD_W, split.FIELD_H


def layout(header: str) -> dict:
    """The X-Canvas header, checked; ValueError if it is missing or wrong."""
    try:
        data = json.loads(header)
    except ValueError:
        raise ValueError("X-Canvas is not JSON") from None
    if not isinstance(data, dict):
        raise ValueError("X-Canvas is not an object")
    size, camera, freeze = data.get("screen_size"), data.get("camera"), data.get("freeze", [])
    if not (isinstance(size, list) and len(size) == 2 and all(isinstance(v, int) and not isinstance(v, bool)
                                                                for v in size)
            and 2 <= size[0] <= FIELD_W and 2 <= size[1] <= FIELD_H):
        raise ValueError("screen_size must be [width, height] within the screen field")
    if not isinstance(camera, bool):
        raise ValueError("camera must be true or false")
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
    if not isinstance(freeze, list) or len(freeze) > MAX_FREEZE or any(
            not (isinstance(s, list) and len(s) == 2 and num(s[0]) and num(s[1]) and 0 <= s[0] < s[1])
            for s in freeze):
        raise ValueError("freeze must be a list of [start, end] spans in seconds")
    return {"screen_size": size, "camera": camera, "freeze": [[float(a), float(b)] for a, b in freeze]}


def minute(parts: Path, index: int) -> Path:
    return parts / TRACK / f"{index:04d}.mkv"


def store(parts: Path, index: int, tmp: Path, digest: str, meta: dict) -> None:
    """Put a received minute in place: the file first, then its layout with the hash. The splitter waits
    for the layout, and a minute sent again with other content is split anew, because the hash in its
    .done no longer matches."""
    target = minute(parts, index)
    target.parent.mkdir(parents=True, exist_ok=True)
    side = target.with_suffix(".json")
    tmp_side = side.with_name(side.name + f".{threading.get_ident()}.tmp")
    tmp_side.write_text(json.dumps({**meta, "sha256": digest}), encoding="utf-8")
    os.replace(tmp, target)
    os.replace(tmp_side, side)


def received(parts: Path) -> list[int]:
    d = parts / TRACK
    return sorted(int(p.stem) for p in d.glob("*.mkv")) if d.exists() else []


def camera_of(parts: Path) -> bool:
    """Whether the recording has a camera, after the layout of its first minute."""
    return bool(json.loads(minute(parts, 0).with_suffix(".json").read_text(encoding="utf-8"))["camera"])


def _sha(f: Path) -> str | None:
    try:
        return json.loads(f.with_suffix(".json").read_text(encoding="utf-8"))["sha256"]
    except (OSError, ValueError, KeyError):
        return None


def is_split(f: Path) -> bool:
    done = f.with_suffix(".done")
    try:
        return done.read_text(encoding="utf-8").strip() == _sha(f)
    except OSError:
        return False


class Splitter:
    """One thread that splits the minutes of all open sessions in the order they arrived."""

    def __init__(self, incoming: Path, split_fn: Callable | None = None):
        self.incoming = Path(incoming)
        self.split_fn = split_fn
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.failed: dict[tuple[Path, str | None], str] = {}   # (minute, hash) -> error, until sent anew
        self.active: Path | None = None

    def start(self) -> "Splitter":
        threading.Thread(target=self._loop, name="canvas-splitter", daemon=True).start()
        return self

    def pending(self) -> list[Path]:
        """Minutes waiting to be split, oldest first; failed ones are left out."""
        found = []
        for f in self.incoming.glob(f"*/parts/{TRACK}/*.mkv"):
            try:
                sha = _sha(f)
                if sha and not is_split(f) and (f, sha) not in self.failed:
                    found.append((f.stat().st_mtime, f))
            except OSError:
                pass                                  # the session was deleted meanwhile
        return [f for _, f in sorted(found)]

    def error(self, parts: Path, index: int) -> str | None:
        f = minute(parts, index)
        with self.lock:
            return self.failed.get((f, _sha(f)))

    def step(self) -> bool:
        todo = self.pending()
        if not todo:
            return False
        f = todo[0]
        digest = _sha(f)
        with self.lock:
            self.active = f
        try:
            self._split(f, digest)
        except Exception as e:                        # a damaged minute: the session reports it on completion
            if f.exists():
                logger.error("Splitting %s failed: %s", f, e)
                with self.lock:
                    self.failed[(f, digest)] = str(e)[-400:] or repr(e)
        finally:
            with self.lock:
                self.active = None
        return True

    def _split(self, f: Path, digest: str | None) -> None:
        meta = json.loads(f.with_suffix(".json").read_text(encoding="utf-8"))
        parts, n = f.parent.parent, f.stem
        tmp = parts / ".split" / n
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        out = {"screen": tmp / "screen.mp4", "camera": tmp / "camera.mp4" if meta["camera"] else None,
               "mix": tmp / "mix.mp4"}
        (self.split_fn or split.split_recording)(f, out["screen"], out["camera"], freeze=[tuple(s) for s in meta["freeze"]],
                      screen_size=tuple(meta["screen_size"]), mix_out=out["mix"], low_priority=True)
        for track in ("screen", "camera", "mix"):    # the mix last: with it the minute counts as there
            if out[track]:
                (parts / track).mkdir(exist_ok=True)
                os.replace(out[track], parts / track / f"{n}.mp4")
        shutil.rmtree(tmp, ignore_errors=True)
        f.with_suffix(".done").write_text(digest or "", encoding="utf-8")

    def _loop(self) -> None:
        while True:
            try:
                worked = self.step()
            except Exception:
                logger.exception("Splitter")
                worked = False
            if not worked:
                self.wake.wait(5)
                self.wake.clear()
