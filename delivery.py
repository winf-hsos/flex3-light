"""Recording sessions that are processed and delivered piece by piece while the lecture runs.

OBS writes a new file every minute into the session's own raw folder. Two background
threads take it from there:

    processor   prepares every finished segment for the way it leaves this computer (the
                session's "mode", below), and after the stop writes the local archive
    uploader    sends every prepared minute to the FLEX3 Light server (server/), and
                after the archive is written completes the session there

The mode of a session (decision of 2026-12-08, Nicolas: as little computing on the
lecturer's computer as possible):

    canvas  the server splits (GET /status lists "canvas" in "parts"): every minute goes up
            as OBS wrote it, with its freeze spans; only its checksum is computed here. The
            archive gets the minutes joined without re-encoding (canvas.mkv) as a backup.
    local   no server: every minute is split here into screen, camera and program mix
            (split.py, at low priority), and the archive holds the three tracks.
    None    a server is set but has not answered yet, or is too old to take raw minutes
            (not compatible, decided 2026-12-09: no splitting here for it): nothing is split
            or sent until it does; a recording stopped meanwhile is archived as canvas.mkv.
    tracks  sessions of a version before 2026-12-09 only, which were split here for the server.

Each session lives in a folder below the raw folder with a manifest.json, so work
that a closed window or a crash interrupted continues at the next start. Nothing is
deleted before it is safe: raw segments only after the archive is written and checked
(and, while the server still needs them, only after it has confirmed the session),
parts only after the server has confirmed the complete session.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import socket
import threading
import time
from pathlib import Path
from typing import Callable

import split
from pipeline import cut_rules
from server_client import ServerClient, ServerError
from version import __version__ as VERSION

SEGMENT_MINUTES = 1         # OBS splits the recording this often
SETTLE = 3.0                # a finished segment must be untouched this long before it is read
RETRY = (5, 15, 30, 60)     # seconds between attempts while the server is unreachable
RECHECK = 60                # seconds before an incompatible server is asked again
# File names in a session folder, as the FLEX3 contract has them.
TRACK_FILES = {"mix": "recording.mp4", "screen": "screen.mp4", "camera": "camera.mp4"}
CANVAS_FILE = "canvas.mkv"  # the archive's backup in mode "canvas": the minutes as OBS wrote them, joined


# ------------------------------------------------------------------ helpers

def free_dir(path: Path) -> Path:
    """path, or "path (2)" and so on if it exists; created empty. A name like "Kapitel 2.4"
    keeps its dot."""
    n, p = 2, path
    while p.exists():
        p = path.with_name(f"{path.name} ({n})")
        n += 1
    p.mkdir(parents=True)
    return p


# ---------------------------------------------------------------- the local copy after delivery
# Since phase 5 (decision of 2026-11-09) the server holds the recordings. Once it has confirmed one
# completely, its session folder in the archive gets confirmed.json, and KEEP_DAYS days later the
# app moves the folder to the recycle bin. A recording the server never confirmed is never touched.

KEEP_DAYS = 7
CONFIRMED = "confirmed.json"


def mark_confirmed(folder: Path, server: str, at: float | None = None) -> None:
    folder = Path(folder)
    if (folder / "session.json").exists() and not (folder / CONFIRMED).exists():
        (folder / CONFIRMED).write_text(json.dumps({
            "confirmed_at": dt.datetime.fromtimestamp(at or time.time()).astimezone().isoformat(timespec="seconds"),
            "server": server, "note": f"The server holds this recording; this local copy goes to the recycle "
                                      f"bin {KEEP_DAYS} days after confirmed_at."}, indent=1), encoding="utf-8")


def _sessions(archive: Path) -> list[Path]:
    return [f.parent for f in Path(archive).glob("*/*/*/session.json")]


def unconfirmed(archive: Path) -> list[Path]:
    """Session folders of the archive the server has not confirmed yet (as far as the app knows)."""
    return [f for f in _sessions(archive) if not (f / CONFIRMED).exists()]


def expired(archive: Path, days: float = KEEP_DAYS, now: float | None = None) -> list[Path]:
    """Session folders whose confirmation is older than days."""
    limit = dt.datetime.fromtimestamp((now or time.time()) - days * 86400).astimezone()
    out = []
    for f in _sessions(archive):
        try:
            at = dt.datetime.fromisoformat(json.loads((f / CONFIRMED).read_text(encoding="utf-8"))["confirmed_at"])
        except (OSError, ValueError, KeyError):
            continue
        if at <= limit:
            out.append(f)
    return out


def recycle(path: Path) -> None:
    """Move a file or folder to the recycle bin; a file is deleted if Windows refuses, a folder never."""
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p),
                    ("pTo", ctypes.c_wchar_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(wFunc=FO_DELETE, pFrom=str(path) + "\0",
                         fFlags=FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) != 0 and path.exists():
        if path.is_dir():
            raise OSError(f"Windows hat {path.name} nicht in den Papierkorb gelegt.")
        path.unlink()


def slug(text: str, limit: int = 40) -> str:
    t = text.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:limit].strip("-") or "session"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def default_device_id() -> str:
    return "flex3-light-" + slug(os.environ.get("COMPUTERNAME") or socket.gethostname(), 30)


# Every recording starts unreleased (decision of 2026-11-17): the lecturer looks at it after the cut
# and releases it on the server's page, recording by recording. The device never releases anything.
CONSENT = {"consent": {"recording": True, "publication": False, "voice_clone": False}, "consent_source": "register"}


def session_metadata(session_id: str, module: dict, topic: str, started: dt.datetime, settings: dict,
                     user: dict) -> dict:
    """session.json after the FLEX3 contract, without the duration (added at the end).

    The module from the lecturer's profile gives course name and language, and, once
    they are entered there, ILIAS course and Opencast series: then the session arrives
    assigned, otherwise unassigned for the server's queue. Consent: recording is allowed by
    starting it, publication only later on the server's page, a cloned voice never (CONSENT).
    """
    ilias, series = module.get("ilias_course_id", ""), module.get("opencast_series_id", "")
    assigned = bool(ilias and series and user.get("user_id"))
    meta = {"session_id": session_id, "status": "assigned" if assigned else "unassigned",
            "course_name": module["name"], "instructor_id": user.get("user_id", ""),
            "instructor_name": user.get("user_name", ""), "recorded_at": started.isoformat(timespec="seconds"),
            "room": "", "language": module.get("language") or settings.get("language", "de"),
            "ilias_course_id": ilias, "opencast_series_id": series,
            **CONSENT,
            "device_id": settings.get("device_id") or default_device_id(), "software_version": VERSION}
    if topic:
        meta["topic"] = topic             # not in the contract; unknown fields are ignored
    return meta


def session_document(s: "Session") -> dict:
    """The complete session.json of a recording: metadata, net duration and the extra tracks."""
    tracks = [{"file": TRACK_FILES["screen"], "kind": "screen"}]
    if s.data["camera"]:
        tracks.append({"file": TRACK_FILES["camera"], "kind": "camera"})
    return {**s.data["meta"], "duration_sec": round(sum(x["duration"] for x in s.data["segments"])),
            "tracks": tracks}


# ------------------------------------------------------------------ session

class Session:
    """One recording: a folder with raw/ (written by OBS), parts/ and manifest.json."""

    def __init__(self, folder: Path, data: dict):
        self.folder, self.data = folder, data
        self.lock = threading.RLock()
        self.alttab_open = False          # Alt+Tab held right now: wait before cutting a segment
        self.private_open = False         # privacy key pressed and not released: wait as well

    @property
    def id(self) -> str:
        return self.data["session_id"]

    @property
    def raw_dir(self) -> Path:
        return self.folder / "raw"

    @property
    def parts_dir(self) -> Path:
        return self.folder / "parts"

    def part(self, index: int, track: str) -> Path:
        return self.parts_dir / f"{index:04d}-{track}.mp4"

    def tracks(self) -> list[str]:
        """Screen, camera if there is one, and the program mix that the session folder always holds."""
        return ["screen"] + (["camera"] if self.data["camera"] else []) + ["mix"]

    def upload_tracks(self) -> list[str]:
        """What goes to the server per minute: the minute itself in mode "canvas", else its three tracks."""
        return ["canvas"] if self.data.get("mode") == "canvas" else self.tracks()

    def freeze_spans(self) -> list[list[float]]:
        """Spans where the screen track stands still: Alt+Tab (if hidden) and the privacy key."""
        return (self.data["alttab"] if self.data["hide_alttab"] else []) + self.data.get("private", [])

    def minute_spans(self, seg: dict) -> list[list[float]]:
        """The freeze spans that fall into a segment, in seconds of that segment."""
        a0, d = seg["start"], seg["duration"]
        spans = ([round(max(0.0, a - a0), 3), round(min(d, b - a0), 3)] for a, b in self.freeze_spans())
        return [[a, b] for a, b in spans if a < b]     # an empty span would only make the server refuse the minute

    def save(self) -> None:
        with self.lock:
            tmp = self.folder / "manifest.json.tmp"
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            for attempt in range(10):
                try:
                    os.replace(tmp, self.folder / "manifest.json")
                    return
                except PermissionError:            # a virus scanner reads the file it just saw written
                    if attempt == 9:
                        raise
                    time.sleep(0.1)

    def add_span(self, a: float, b: float) -> None:
        with self.lock:
            self.data["alttab"].append([a, b])
            self.save()

    def add_private(self, a: float, b: float) -> None:
        """A span the lecturer froze with the privacy key."""
        with self.lock:
            self.data.setdefault("private", []).append([a, b])
            self.save()

    def add_activity(self, start: float, end: float, process: str, title: str) -> None:
        """Which program was in front from start to end (recording time); for the cut agent."""
        with self.lock:
            self.data.setdefault("activity", []).append([round(start, 2), round(end, 2), process, title])
            self.save()


# ------------------------------------------------------------------ delivery

class Delivery:
    def __init__(self, root: Path, client: ServerClient | None = None, profile=None):
        self.root = Path(root)
        self.client = client
        self.profile = profile          # lecturer_profile.Profile, synced by the uploader thread
        self.reachable: bool | None = None
        self.last_contact = 0.0
        self.sessions: list[Session] = []
        self.guard = threading.RLock()
        self.wake = threading.Event()
        self.server_down_until = 0.0
        self.server_error = ""
        self._retry = 0
        self.last_exception = ""
        self.on_archived: Callable[[Path], None] | None = None   # called with each filed session folder
        # the app's and OBS's logs for the server (app_logs.collect); sent when nothing else waits,
        # after a start and after each recording
        self.log_source: Callable[[], list[tuple[str, bytes]]] | None = None
        self.logs_due = True
        self.incompatible = False       # the server does not take raw minutes (_check_server)
        # whether the local copy goes to the recycle bin as soon as the server has confirmed it (a setting)
        self.delete_after_upload: Callable[[], bool] = lambda: False
        self.checked_at = 0.0

    def start(self, still_recording: Path | None = None) -> "Delivery":
        """Pick up unfinished sessions from earlier runs and start both threads.

        still_recording: the raw folder OBS is still recording into, if the app ended
        without stopping it; that session stays a running recording for the core to take over.
        """
        for manifest in sorted(self.root.glob("*/manifest.json")):
            s = Session(manifest.parent, json.loads(manifest.read_text(encoding="utf-8")))
            # a session from a version before mode "canvas" was split here
            s.data.setdefault("mode", "tracks" if s.data["deliver"] else "local")
            running = still_recording is not None and s.raw_dir.resolve() == Path(still_recording).resolve()
            if running and s.data["state"] in ("recording", "stopped"):
                s.data["state"] = "recording"          # OBS still records it: taken over, not stopped
            elif s.data["state"] == "recording":       # the app ended during a recording: keep it
                s.data["state"] = "stopped"
            s.data["error"] = None                   # try again what failed last time
            s.save()
            self.sessions.append(s)
        threading.Thread(target=self._loop, args=(self._process,), daemon=True).start()
        threading.Thread(target=self._loop, args=(self._upload,), daemon=True).start()
        return self

    # ---------------------------------------------------------- commands from the core

    def begin(self, module: dict, topic: str, camera: bool, screen_size, hide_alttab: bool,
              archive_folder: Path, settings: dict, user: dict | None = None) -> Session:
        """Open a session for a module from the profile (at least {"name": ...})."""
        started = dt.datetime.now().astimezone()
        base = f"{started:%Y-%m-%d}_{slug(module.get('code') or module['name'])}_{started:%H%M}"
        sid, n = base, 2
        while (self.root / sid).exists():
            sid, n = f"{base}-{n}", n + 1
        folder = self.root / sid
        (folder / "raw").mkdir(parents=True)
        stem = f"{started:%Y-%m-%d} - {topic or module['name']}"
        data = {"session_id": sid, "state": "recording", "module": module["name"], "topic": topic,
                "camera": camera, "screen_size": list(screen_size), "hide_alttab": hide_alttab,
                "deliver": self.client is not None, "mode": None if self.client is not None else "local",
                "alttab": [], "segments": [],
                "archive": {"folder": str(archive_folder), "stem": stem, "screen": None, "camera": None},
                "server": {"opened": False, "completed": False}, "error": None,
                "meta": session_metadata(sid, module, topic, started, settings, user or {})}
        s = Session(folder, data)
        s.save()
        with self.guard:
            self.sessions.append(s)
        return s

    def running(self) -> Session | None:
        """The session that is still recording, after start(still_recording=...)."""
        with self.guard:
            return next((s for s in self.sessions if s.data["state"] == "recording"), None)

    def stop(self, s: Session, save: bool) -> None:
        with s.lock:
            s.data["state"] = "stopped" if save else "discarded"
            s.alttab_open = s.private_open = False
            s.save()
        self.logs_due = True
        self.wake.set()

    def forget(self, s: Session) -> None:
        """Remove a session that never started recording."""
        with self.guard:
            self.sessions.remove(s)
        shutil.rmtree(s.folder, ignore_errors=True)

    def latest(self) -> Session | None:
        with self.guard:
            return self.sessions[-1] if self.sessions else None

    def busy(self) -> bool:
        """True while a stopped session is still being processed into the archive."""
        with self.guard:
            return any(s.data["state"] == "stopped" and not s.data["error"] for s in self.sessions)

    def sending(self) -> bool:
        """True while a recording is only partly on the server: it has to arrive there in full before
        the connection may change, or its parts would be split over two servers."""
        with self.guard:
            return any(s.data["server"]["opened"] and not s.data["server"]["completed"]
                       and s.data["state"] != "done" for s in self.sessions)

    def summary(self, s: Session) -> dict:
        with s.lock:
            segs = s.data["segments"]
            total = len(segs) * len(s.upload_tracks())
            uploaded = sum(len(x.get("uploaded", [])) for x in segs)
            return {"state": s.data["state"], "segments": len(segs), "processed": sum(x["processed"] for x in segs),
                    "deliver": s.data["deliver"], "uploaded": uploaded, "parts": total,
                    "completed": s.data["server"]["completed"], "error": s.data["error"],
                    "server_error": self.server_error if s.data["deliver"] else "",
                    "incompatible": bool(s.data["deliver"] and s.data.get("mode") is None and self.incompatible),
                    "screen": s.data["archive"]["screen"], "module": s.data["module"],
                    "session_folder": s.data["archive"].get("session_folder"),
                    "recycled": bool(s.data["archive"].get("recycled")),
                    "alttab": len(s.data["alttab"]) if s.data["hide_alttab"] else 0}

    # ---------------------------------------------------------- threads

    def _loop(self, step) -> None:
        while True:
            try:
                worked = step()
            except Exception as e:            # keep the thread alive; kept for debugging
                self.last_exception = repr(e)
                worked = False
            if not worked:
                self.wake.wait(2)
                self.wake.clear()

    def _active(self) -> list[Session]:
        with self.guard:
            return list(self.sessions)

    def _finish(self, s: Session) -> None:
        with self.guard:
            if s in self.sessions and s is not self.sessions[-1]:
                self.sessions.remove(s)
        with s.lock:
            s.data["state"] = "done"
            s.save()
        shutil.rmtree(s.parts_dir, ignore_errors=True)
        shutil.rmtree(s.raw_dir, ignore_errors=True)
        (s.folder / "manifest.json").unlink(missing_ok=True)
        try:
            s.folder.rmdir()
        except OSError:
            pass

    # ---------------------------------------------------------- processor

    def _process(self) -> bool:
        for s in self._active():
            state = s.data["state"]
            if s.data["error"] or state == "done":
                continue
            if state == "archived":
                # archived as canvas.mkv before the server had answered: its minutes are prepared now
                try:
                    if self._prepare(s):
                        return True
                except Exception as e:
                    with s.lock:
                        s.data["error"] = str(e)
                        s.save()
                continue
            if state == "discarded":
                files = list(s.raw_dir.glob("*.mkv"))
                if not files and not s.parts_dir.exists():
                    continue                  # cleaned up, the uploader still deletes it on the server
                time.sleep(1.5)               # let OBS close the last file
                for f in files:
                    recycle(f)
                shutil.rmtree(s.parts_dir, ignore_errors=True)
                if not s.data["server"]["opened"]:
                    self._finish(s)
                return True
            try:
                if self._next_segment(s):
                    return True
                if state == "stopped" and self._archive(s):
                    return True
            except Exception as e:
                with s.lock:
                    s.data["error"] = str(e)
                    s.save()
        return False

    def _next_segment(self, s: Session) -> bool:
        """Register the next finished segment or prepare the next registered one; False if there is nothing."""
        return self._register(s) or self._prepare(s)

    def _register(self, s: Session) -> bool:
        """Note the next segment OBS has finished: its file, start and length."""
        with s.lock:
            segs = s.data["segments"]
            known = {x["raw"] for x in segs}
        files = sorted(s.raw_dir.glob("*.mkv"))
        new = [f for f in files if f.name not in known]
        if not new:
            return False
        f = new[0]
        last = f == files[-1]
        if (last and s.data["state"] == "recording") or time.time() - f.stat().st_mtime < SETTLE:
            return False                           # OBS is still writing it
        if s.alttab_open or s.private_open:
            return False                           # its freeze span is not known yet
        start, length = sum(x["duration"] for x in segs), split.duration(f)
        with s.lock:
            segs.append({"raw": f.name, "start": start, "duration": length, "processed": False,
                         "sha256": {}, "uploaded": []})
            s.save()
        return True

    def _prepare(self, s: Session) -> bool:
        """Make the next registered segment ready to leave, as the session's mode has it; False if there is none
        or the mode is not known yet."""
        mode = s.data.get("mode")
        if mode is None:
            return False                           # which server, old or new, is not known yet
        with s.lock:
            segs = s.data["segments"]
            pending = next((i for i, x in enumerate(segs) if not x["processed"]), None)
        if pending is None:
            return False
        seg = segs[pending]
        spans = s.minute_spans(seg)
        raw = s.raw_dir / seg["raw"]
        if mode == "canvas":
            digests = {"canvas": sha256(raw)}      # the server splits it; nothing is encoded here
        else:
            tracks = s.tracks()
            s.parts_dir.mkdir(exist_ok=True)
            split.split_recording(raw, s.part(pending, "screen"),
                                  s.part(pending, "camera") if "camera" in tracks else None,
                                  freeze=spans, screen_size=tuple(s.data["screen_size"]),
                                  mix_out=s.part(pending, "mix") if "mix" in tracks else None,
                                  low_priority=True)     # below the window and OBS, also after the stop
            # Hashed before taking the lock: the window's status waits for it, and on a slow disk hashing
            # three tracks of a minute took seconds, in which the window hung (first external test, 2026-12-08).
            digests = {t: sha256(s.part(pending, t)) for t in tracks}
        with s.lock:
            seg["sha256"] = digests
            if mode == "canvas":
                seg["freeze"] = spans              # final: a minute is registered only with no span open
            seg["processed"] = True
            s.save()
        self.wake.set()                            # the uploader has something new
        return True

    def _archive(self, s: Session) -> bool:
        """After the stop: write the session folder in the archive, then drop the raw segments.

        One folder per recording (<archive>\\<term>\\<module>\\<date> - <topic>), with the file
        names of the FLEX3 contract, so the pipeline and later the server work on the same
        kind of folder: recording.mp4 (program mix), screen.mp4, camera.mp4, session.json, and
        activity.json for the cut agent.

        Where the server splits (mode "canvas", or not known yet), the folder holds canvas.mkv instead: the
        minutes as OBS wrote them, joined without re-encoding and checked in their length, with what it takes to
        split them in session.json. It stays until the server has confirmed the recording and KEEP_DAYS have
        passed (decision of 2026-12-08: nothing may be lost). The minutes themselves stay until the server has
        confirmed, since they are what goes there.
        """
        segs = s.data["segments"]
        if {f.name for f in s.raw_dir.glob("*.mkv")} - {x["raw"] for x in segs}:
            return False                           # the last segment is still settling
        raw_copy = s.data["deliver"] and s.data.get("mode") != "tracks"
        if not raw_copy and any(not x["processed"] for x in segs):
            return False
        if not segs:
            raise RuntimeError("OBS hat keine Datei geschrieben")
        a = s.data["archive"]
        folder = free_dir(Path(a["folder"]) / a["stem"])
        document = session_document(s)
        if raw_copy:
            split.join([s.raw_dir / x["raw"] for x in segs], folder / CANVAS_FILE)
            del document["tracks"]                 # those are on the server; here is what they are made from
            document["canvas"] = {
                "file": CANVAS_FILE, "screen_size": s.data["screen_size"], "camera": s.data["camera"],
                "freeze": s.freeze_spans(),
                "note": "The recording as OBS wrote it: the screen at the left in screen_size, the camera (if any) "
                        "at the right. The server splits it and freezes the screen in the spans of freeze "
                        "(seconds of the recording); this copy is not frozen."}
        else:
            for track in s.tracks():
                split.join([s.part(i, track) for i in range(len(segs))], folder / TRACK_FILES[track])
        (folder / "session.json").write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        if s.data.get("activity"):
            (folder / "activity.json").write_text(json.dumps(
                {"note": "Program in front during the recording: [start, end, process, window title], "
                         "seconds of recording time. Local only, for the cut agent.",
                 "activity": s.data["activity"], "private": s.data.get("private", [])},
                ensure_ascii=False, indent=1), encoding="utf-8")
        with s.lock:
            a["session_folder"] = str(folder)
            if raw_copy:
                a["screen"], a["camera"] = str(folder / CANVAS_FILE), None
            else:
                a["screen"] = str(folder / TRACK_FILES["screen"])
                a["camera"] = str(folder / TRACK_FILES["camera"]) if s.data["camera"] else None
            s.data["state"] = "archived"
            s.save()
        if not raw_copy:
            shutil.rmtree(s.raw_dir, ignore_errors=True)
        if self.on_archived:
            self.on_archived(folder)
        if not s.data["deliver"]:
            self._finish(s)
        self.wake.set()
        return True

    def _activity_for_server(self, s: Session) -> dict | None:
        """What the server's cut needs from the activity log: programs, the word of the lecturer's
        title list a window title contained (matched here, the titles stay on this computer) and
        the privacy-key spans."""
        if not s.data.get("activity") and not s.data.get("private"):
            return None
        prefs = self.profile.preferences("cut.") if self.profile is not None else {}
        titles = cut_rules.policy(prefs)["cut_titles"]
        return {"activity": cut_rules.without_titles(s.data.get("activity", []), titles),
                "private": s.data.get("private", [])}

    # ---------------------------------------------------------- uploader

    def connection(self) -> str:
        """"local" without a server, else "online", "offline" or "connecting" before the first contact."""
        if not self.client:
            return "local"
        if self.reachable and self.incompatible:
            return "incompatible"
        return {True: "online", False: "offline", None: "connecting"}[self.reachable]

    def _online(self) -> None:
        self.server_error, self._retry, self.reachable = "", 0, True
        self.last_contact = time.time()

    def _offline(self, e: Exception) -> None:
        self._retry += 1
        self.server_down_until = time.time() + RETRY[min(self._retry, len(RETRY)) - 1]
        self.server_error, self.reachable = str(e), False

    def _upload(self) -> bool:
        if not self.client or time.time() < self.server_down_until:
            return False
        p = self.profile
        if p is not None and p.status != "no-profile" and p.due():
            try:
                p.sync(self.client)
                p.status = "online"
                self._online()
                return True
            except ServerError as e:
                if e.status != 403:
                    self._offline(e)
                    return False
                p.status = "no-profile"            # a device token without a lecturer: no profile on the server
            except OSError as e:
                self._offline(e)
                return False
        for s in self._active():
            if not s.data["deliver"] or s.data["state"] == "done":
                continue
            try:
                if self._upload_step(s):
                    self._online()
                    return True
            except (OSError, ServerError) as e:
                self._offline(e)
                return False
        if self.logs_due and self.log_source is not None:
            # Only a try: a failure never marks the server unreachable and is not repeated until the next
            # start or recording. A server from before 2026-12-08 answers 404 before it has read the log and
            # drops the connection, which looked like a network error and kept the window on "Server nicht
            # erreichbar" (2026-12-08).
            self.logs_due = False
            try:
                for kind, content in self.log_source():
                    self.client.put_log(kind, content)
                self._online()
                return True
            except (OSError, ServerError) as e:
                self.last_exception = f"logs: {e!r}"
        if self.reachable is not True or time.time() - self.last_contact > 60:
            try:                                   # nothing to send: still keep the status in the window right
                self._check_server()
                self._online()
            except (OSError, ServerError) as e:
                self._offline(e)
        return False

    def _check_server(self) -> bool:
        """Whether the server takes the minutes as OBS wrote them (GET /status lists "canvas" in "parts", since
        2026-12-08). One that does not is not compatible (Nicolas, 2026-12-09: no splitting here for old servers):
        the window says so, recordings stay on this computer, and the question is asked again every RECHECK
        seconds, so they go up once the server has been updated."""
        try:
            parts = self.client.about().get("parts") or []
        except ServerError as e:
            if e.status != 404:                    # GET /status came on 2026-11-25
                raise
            parts = []
        self.incompatible, self.checked_at = "canvas" not in parts, time.time()
        return not self.incompatible

    def _upload_step(self, s: Session) -> bool:
        sv = s.data["server"]
        if s.data["state"] == "discarded":
            if sv["opened"]:
                self.client.delete(s.id)
            self._finish(s)
            return True
        if s.data.get("mode") is None:
            if self.incompatible and time.time() - self.checked_at < RECHECK:
                return False
            if not self._check_server():
                return False                       # stays here; archived as canvas.mkv after the stop
            with s.lock:
                s.data["mode"] = "canvas"
                s.save()
            self.wake.set()                        # the processor can prepare the minutes now
            return True
        if not sv["opened"]:
            self.client.open_session(s.id)
            with s.lock:
                sv["opened"] = True
                s.save()
            return True
        for i, seg in enumerate(s.data["segments"]):
            if not seg["processed"]:
                break
            for track, digest in seg["sha256"].items():
                if track not in seg["uploaded"]:
                    if track == "canvas":
                        layout = {"screen_size": s.data["screen_size"], "camera": s.data["camera"],
                                  "freeze": seg.get("freeze", [])}
                        self.client.put_part(s.id, track, i, s.raw_dir / seg["raw"], digest, canvas=layout)
                    else:
                        self.client.put_part(s.id, track, i, s.part(i, track), digest)
                    with s.lock:
                        seg["uploaded"].append(track)
                        s.save()
                    return True
        if s.data["state"] != "archived" or sv["completed"]:
            return False
        segs = s.data["segments"]
        if any(not x["processed"] or set(x["sha256"]) - set(x["uploaded"]) for x in segs):
            return False
        n = len(segs)
        meta = session_document(s)
        state = self.client.complete(s.id, meta, {t: n for t in s.upload_tracks()}, self._activity_for_server(s))
        while state == "assembling":
            time.sleep(2)
            st = self.client.status(s.id)
            state = st["state"]
            if st.get("error"):
                raise ServerError(500, st["error"])
        if state != "complete":
            raise ServerError(500, f"unexpected state {state}")
        with s.lock:
            sv["completed"] = True
            s.save()
        if s.data["archive"].get("session_folder"):
            local = Path(s.data["archive"]["session_folder"])
            mark_confirmed(local, self.client.url)
            if self.delete_after_upload():
                try:
                    recycle(local)                 # the server holds it now; nothing is lost
                    with s.lock:
                        s.data["archive"]["recycled"] = True
                except OSError:
                    pass                           # the app's tidying tries again within the hour
        self._finish(s)
        return True
