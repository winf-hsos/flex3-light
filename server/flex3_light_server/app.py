"""HTTP API that receives a recording piece by piece while the lecture is still running.

    PUT    /sessions/{id}                      open a session (idempotent)
    GET    /sessions/{id}                      state and the parts received so far
    PUT    /sessions/{id}/parts/{track}/{n}    one part of a track, body is the MP4, X-Content-SHA256 its hash
    PUT    /sessions/{id}/parts/canvas/{n}     or one minute as OBS wrote it (Matroska), split here (canvas.py);
                                               X-Canvas: {"screen_size", "camera", "freeze"}
    POST   /sessions/{id}/complete             session.json, the number of parts per track ({"canvas": n} for
                                               minutes), the activity log
    GET    /sessions/{id}/pipeline             where the pipeline stands for a recording of this lecturer
    POST   /sessions/{id}/pipeline             {"action": transcribe|retranscribe|cut|approve|render|summary}
    DELETE /sessions/{id}                      throw away a session that is not complete
    GET    /profile                            the lecturer's profile: who, the modules and the preferences
    POST   /profile/sync                       {"modules": [...], "preferences": {...}}: merge the device's entries, return all
    POST   /devices/register                   {"key", "device_name"}: invitation key -> device token (no token needed)
    GET    /me                                 the device and lecturer of the token
    PUT    /devices/log/{app|obs}              the app's own log or OBS's newest, replaced each time
    GET    /library/                           the page "Meine Aufnahmen" (ui.html in its server mode, no token needed)
    GET    /library/icon.png, /favicon.ico     the app's icon for the browser tab and bookmarks (no token needed)
    POST   /library/ticket                     a one-time ticket that opens the page as this lecturer
    POST   /library/session                    {"ticket"}: a page session of a few hours (no token needed)
    POST   /library/api/{call}                 [arguments]: an action of the page (my_recordings.CALLS)
    GET    /library/media/{id}/{file}          a video, subtitles, thumbnail or the summary, with range requests
    GET    /library/package/{id}               the zip file of a published recording
    GET    /library/package/{id}/{video}/{file} one file of it, for a browser that unpacks it itself
    POST   /library/whoami                     who the page session belongs to, and whether they see "Verwaltung"
    GET    /library/admin/                     the page "Verwaltung" (admin.html, no token needed)
    POST   /library/admin/api/{call}           [arguments]: lecturers, codes, devices and recordings, for admins only
    GET    /library/admin/media/{user}/{id}/{file}  a video of anyone's recording, for admins
    GET    /library/admin/log/{device}/{app|obs}    a device's log, for admins

Every other request carries "Authorization: Bearer <token>"; the page "Meine Aufnahmen"
uses a page session instead (my_recordings.py), which media addresses carry as ?s=. The token decides the
device_id and the lecturer it belongs to (one token per person and device); devices get
it by registering with an invitation key (accounts.py, admin.py). On completion the
parts of each track are joined without re-encoding into a session folder after the
FLEX3 contract (minutes are split first): recording.mp4 (program mix), screen.mp4, camera.mp4, session.json and
activity.json (programs in front and privacy-key spans, no window titles). Nothing is
confirmed before the folder is complete. The pipeline then runs on it (worker.py), by
itself if the lecturer's profile says so, otherwise on request.

Configuration from the environment:
    FLEX3_LIGHT_SERVER_DATA     data folder (incoming/, sessions/, profiles/ and accounts.sqlite below it)
    FLEX3_LIGHT_SERVER_TOKENS   optional, for tests and old setups: JSON file
                                {"<token>": {"device_id": "...", "user_id": "...", "user_name": "..."}}
                                (a plain "<device_id>" as value is a device without a profile)
    FLEX3_LIGHT_SERVER_SECRETS  optional: JSON file {"openai": "...", "assemblyai": "...", "elevenlabs": "..."}
                                with the project's keys for the pipeline; never logged, not in the repository
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import zipfile
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from . import canvas, consent, profiles
from .accounts import Accounts, InvalidKey, connection_code
from .assemble import join
from .my_recordings import CALLS, MyRecordings, Sessions
from .worker import ACTIONS, ROOT, Worker              # puts the repository root on sys.path

import library  # noqa: E402

logger = logging.getLogger(__name__)

SESSION_ID = re.compile(r"^\d{4}-\d{2}-\d{2}_[a-z0-9-]{1,40}_[a-z0-9-]{1,40}$")
# Track names in the API and their file names in the session folder.
TRACK_FILES = {"mix": "recording.mp4", "screen": "screen.mp4", "camera": "camera.mp4"}
TRACK_KINDS = {"screen": "screen", "camera": "camera"}
REQUIRED = ("session_id", "status", "recorded_at", "duration_sec", "language", "consent", "consent_source",
            "software_version")
MAX_PARTS = 10000
LOG_KINDS = ("app", "obs")             # FLEX3 Light's own log and OBS's newest
LOG_MAX = 2_000_000
SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
MAX_ACTIVITY, MAX_PRIVATE = 50000, 5000


def clean_activity(body) -> dict | None:
    """The activity log of an upload, checked: [start, end, program, matched word] spans and
    [start, end] privacy-key spans. The fourth field is a short lower-case word of the title list,
    never a window title: the server cannot tell for sure, but refuses what looks like one."""
    if body is None:
        return None
    if not isinstance(body, dict):
        raise ValueError("activity is not an object")
    spans, private = body.get("activity") or [], body.get("private") or []
    if not isinstance(spans, list) or not isinstance(private, list) or len(spans) > MAX_ACTIVITY \
            or len(private) > MAX_PRIVATE:
        raise ValueError("invalid activity")
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
    out = []
    for s in spans:
        if not (isinstance(s, list) and len(s) == 4 and num(s[0]) and num(s[1]) and isinstance(s[2], str)
                and isinstance(s[3], str) and len(s[2]) <= 100 and len(s[3]) <= 40 and s[3] == s[3].lower()):
            raise ValueError("invalid activity span")
        out.append([float(s[0]), float(s[1]), s[2], s[3]])
    if any(not (isinstance(p, list) and len(p) == 2 and num(p[0]) and num(p[1])) for p in private):
        raise ValueError("invalid privacy span")
    return {"activity": out, "private": [[float(a), float(b)] for a, b in private]}


def code_version(root: Path = ROOT) -> str:
    """The commit the server runs, as git describes it ("unknown" outside a checkout)."""
    try:
        out = subprocess.run(["git", "describe", "--tags", "--always", "--dirty"], cwd=root, capture_output=True,
                             text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def create_app(data_dir: Path, tokens: dict[str, str | dict] | None = None,
               accounts: Accounts | None = None, keys=None, start_worker: bool = True,
               name: str = "", url: str = "") -> FastAPI:
    """keys: the project's key of a service ("openai", "assemblyai", "elevenlabs") or None;
    without keys the pipeline waits for them, like the app does. name: what the app shows as the
    server's name, the computer's name if empty. url: the address lecturers connect to, for the
    connection codes of the page "Verwaltung"; the address of the request if empty."""
    name = (name or socket.gethostname()).strip()[:60]
    data_dir = Path(data_dir)
    accounts = accounts or Accounts(data_dir / "accounts.sqlite")
    incoming, sessions = data_dir / "incoming", data_dir / "sessions"
    for d in (incoming, sessions):
        d.mkdir(parents=True, exist_ok=True)
    store = profiles.Store(data_dir / "profiles")
    worker = Worker(data_dir, store, keys)
    splitter = canvas.Splitter(incoming)
    if start_worker:
        worker.start()
        splitter.start()
    identities = {t: v if isinstance(v, dict) else {"device_id": v} for t, v in (tokens or {}).items()}
    locks: dict[str, threading.Lock] = {}
    locks_guard = threading.Lock()
    app = FastAPI(title="FLEX3 Light server")
    app.state.worker = worker                 # for the tests and tools in the same process
    app.state.splitter = splitter

    def lock(key: str) -> threading.Lock:
        with locks_guard:
            return locks.setdefault(key, threading.Lock())

    def identity(request: Request) -> dict:
        """Device and lecturer that belong to the bearer token; compared in constant time."""
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        for token, who in identities.items():
            if given and hmac.compare_digest(given.encode(), token.encode()):
                return who
        who = accounts.identity(given)
        if who is None:
            raise HTTPException(401, "unknown or revoked token")
        return who

    def device(who: dict = Depends(identity)) -> str:
        return who["device_id"]

    def folder(sid: str) -> Path:
        if not SESSION_ID.match(sid):
            raise HTTPException(400, "invalid session id")
        return incoming / sid

    def read_state(sid: str) -> dict | None:
        try:
            return json.loads((incoming / sid / "state.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"state": "complete"} if (sessions / sid / "session.json").exists() else None

    def write_state(sid: str, state: dict) -> None:
        tmp = incoming / sid / "state.json.tmp"
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(tmp, incoming / sid / "state.json")

    def owned(sid: str, device_id: str) -> dict:
        state = read_state(sid)
        if state is None:
            raise HTTPException(404, "unknown session")
        if state.get("device_id", device_id) != device_id:
            raise HTTPException(409, "session belongs to another device")
        return state

    def parts(sid: str) -> dict[str, list[int]]:
        found = {}
        for track in TRACK_FILES:
            d = incoming / sid / "parts" / track
            found[track] = sorted(int(p.stem) for p in d.glob("*.mp4")) if d.exists() else []
        found[canvas.TRACK] = canvas.received(incoming / sid / "parts")
        return found

    version, started = code_version(), time.strftime("%Y-%m-%dT%H:%M:%S")

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/status")
    def status():
        """Which server this is, which code runs and whether it is busy: for the app, which shows name
        and version under its connection, and for the update script on the workstation
        (tools/workstation/update.ps1), which restarts the server only when nothing would be cut off.
        Counts only, no recording is named."""
        runner = worker.runner
        with runner.lock:
            queued = len([f for f in runner.queue if f not in runner.failed])
            active = runner.active is not None
        assembling = 0
        for f in incoming.glob("*/state.json"):
            try:
                assembling += json.loads(f.read_text(encoding="utf-8")).get("state") == "assembling"
            except (OSError, ValueError):
                pass
        splitting = len(splitter.pending()) + (splitter.active is not None)
        return {"name": name, "version": version, "started": started,
                "busy": active or queued > 0 or assembling > 0 or splitting > 0,
                "active": active, "queued": queued, "assembling": assembling, "splitting": splitting,
                "parts": ["tracks", canvas.TRACK]}      # canvas: this server splits minutes itself

    @app.post("/devices/register")
    def register(body: dict):
        try:
            token, who = accounts.register(str(body.get("key") or ""), str(body.get("device_name") or ""))
        except InvalidKey as e:
            raise HTTPException(403, str(e)) from None
        logger.info("Registered device %s for %s", who["device_id"], who["user_id"])
        return {"token": token, **who}

    @app.get("/me")
    def me(who: dict = Depends(identity)):
        return {"device_id": who["device_id"], "user_id": who.get("user_id", ""), "user_name": who.get("user_name", "")}

    # ---------------------------------------------------------- the app's logs (since 2026-12-08)
    # The app sends its own log and OBS's newest one after a start and after each recording, so a
    # failure on a lecturer's computer can be read here without asking for files. One file per device
    # and kind, replaced each time; admins read them on the page "Verwaltung".

    logs = data_dir / "logs"

    def log_file(device_id: str, kind: str) -> Path:
        if kind not in LOG_KINDS or not SAFE_ID.match(device_id or ""):
            raise HTTPException(404, "no such log")
        return logs / device_id / f"{kind}.log"

    @app.put("/devices/log/{kind}")
    async def put_log(kind: str, request: Request, who: dict = Depends(identity)):
        target = log_file(who["device_id"], kind)
        body = await request.body()
        if len(body) > LOG_MAX:
            body = body[-LOG_MAX:]                 # the end holds the failure
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_bytes(body)
        os.replace(tmp, target)
        return {"stored": len(body)}

    def logs_of(device_id: str) -> dict:
        found = {}
        for kind in LOG_KINDS:
            f = logs / device_id / f"{kind}.log" if SAFE_ID.match(device_id or "") else None
            if f and f.exists():
                st = f.stat()
                found[kind] = {"size": st.st_size,
                               "at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(st.st_mtime))}
        return found

    @app.put("/sessions/{sid}")
    def open_session(sid: str, device_id: str = Depends(device)):
        d = folder(sid)
        with lock(sid):
            state = read_state(sid)
            if state is None:
                (d / "parts").mkdir(parents=True, exist_ok=True)
                state = {"device_id": device_id, "state": "open"}
                write_state(sid, state)
                logger.info("Opened session %s for %s", sid, device_id)
            elif state.get("device_id", device_id) != device_id:
                raise HTTPException(409, "session belongs to another device")
        return {"state": state["state"]}

    @app.get("/sessions/{sid}")
    def get_session(sid: str, device_id: str = Depends(device)):
        folder(sid)
        state = owned(sid, device_id)
        result = {"state": state["state"], "parts": parts(sid) if state["state"] != "complete" else {}}
        if state.get("error"):
            result["error"] = state["error"]
        return result

    @app.put("/sessions/{sid}/parts/{track}/{index}")
    async def put_part(sid: str, track: str, index: int, request: Request, device_id: str = Depends(device)):
        d = folder(sid)
        if track not in (*TRACK_FILES, canvas.TRACK) or not 0 <= index < MAX_PARTS:
            raise HTTPException(400, "invalid track or index")
        expected = request.headers.get("x-content-sha256", "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise HTTPException(400, "X-Content-SHA256 missing")
        meta = None
        if track == canvas.TRACK:
            try:
                meta = canvas.layout(request.headers.get("x-canvas", ""))
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        if owned(sid, device_id)["state"] != "open":
            raise HTTPException(409, "session is no longer open")
        target = d / "parts" / track / f"{index:04d}.mp4"
        if meta is not None:
            target = canvas.minute(d / "parts", index)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{threading.get_ident()}.tmp")
        digest = hashlib.sha256()
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                digest.update(chunk)
                f.write(chunk)
        if digest.hexdigest() != expected:
            tmp.unlink(missing_ok=True)
            raise HTTPException(400, "checksum mismatch")
        if meta is not None:
            canvas.store(d / "parts", index, tmp, expected, meta)
            splitter.wake.set()
        else:
            os.replace(tmp, target)          # sending the same part twice just replaces it
        return {"received": index}

    @app.post("/sessions/{sid}/complete")
    def complete(sid: str, body: dict, who: dict = Depends(identity)):
        device_id = who["device_id"]
        folder(sid)
        with lock(sid):
            state = owned(sid, device_id)
            if state["state"] in ("assembling", "complete"):
                return JSONResponse({"state": state["state"]}, status_code=202 if state["state"] == "assembling" else 200)
            session, counts = body.get("session") or {}, body.get("parts") or {}
            missing = [k for k in REQUIRED if k not in session]
            if missing:
                raise HTTPException(422, f"session.json lacks {', '.join(missing)}")
            if session["session_id"] != sid:
                raise HTTPException(422, "session_id does not match")
            if set(counts) == {canvas.TRACK}:
                if not isinstance(counts[canvas.TRACK], int) or not 0 < counts[canvas.TRACK] <= MAX_PARTS:
                    raise HTTPException(422, "canvas must name the number of minutes")
            elif not counts.get("mix") or any(t not in TRACK_FILES or not isinstance(n, int) or n < 0
                                              for t, n in counts.items()):
                raise HTTPException(422, "parts must name a count per track, mix included")
            have = parts(sid)
            gaps = {t: sorted(set(range(n)) - set(have[t])) for t, n in counts.items() if n}
            gaps = {t: g for t, g in gaps.items() if g}
            if gaps:
                raise HTTPException(409, {"missing": gaps})
            try:
                activity = clean_activity(body.get("activity"))
            except ValueError as e:
                raise HTTPException(422, str(e)) from None
            # kept in the state, so a restart of the server picks the session up again (resume_assembling)
            state.update(state="assembling", error=None,
                         completion={"session": session, "parts": counts, "who": who, "activity": activity})
            write_state(sid, state)
        threading.Thread(target=assemble, args=(sid, session, counts, who, activity), daemon=True).start()
        return JSONResponse({"state": "assembling"}, status_code=202)

    def split_minutes(sid: str, n: int) -> dict:
        """Wait until the splitter has done all n minutes; the counts of the tracks they gave."""
        parts_dir = incoming / sid / "parts"
        while True:
            for i in range(n):
                err = splitter.error(parts_dir, i)
                if err:
                    raise RuntimeError(f"Minute {i + 1} ließ sich nicht aufteilen: {err}")
            if all(canvas.is_split(canvas.minute(parts_dir, i)) for i in range(n)):
                break
            splitter.wake.set()
            time.sleep(1)
        return {"mix": n, "screen": n, "camera": n if canvas.camera_of(parts_dir) else 0}

    def assemble(sid: str, session: dict, counts: dict, who: dict, activity: dict | None = None) -> None:
        device_id = who["device_id"]
        d = incoming / sid
        out = d / "out"
        try:
            if canvas.TRACK in counts:
                counts = split_minutes(sid, counts[canvas.TRACK])
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir()
            tracks = []
            for track, n in counts.items():
                if not n:
                    continue
                join([d / "parts" / track / f"{i:04d}.mp4" for i in range(n)], out / TRACK_FILES[track])
                if track in TRACK_KINDS:
                    tracks.append({"file": TRACK_FILES[track], "kind": TRACK_KINDS[track]})
            session = {**session, "device_id": device_id}
            if who.get("user_id"):        # the server knows who recorded, whatever the device claims
                session.update(instructor_id=who["user_id"], instructor_name=who.get("user_name", ""))
            if tracks:
                session["tracks"] = tracks
            session.update(consent.unreleased())          # only the lecturer releases, on the page
            (out / "session.json").write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")
            if activity:
                (out / "activity.json").write_text(json.dumps(
                    {"note": "Program in front during the recording: [start, end, process, word of the lecturer's "
                             "title list the window title contained, or empty]; the titles stay on the device.",
                     **activity}, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(out, sessions / sid)       # the session folder appears complete or not at all
            shutil.rmtree(d)
            logger.info("Session %s complete", sid)
            try:
                worker.arrived(sessions / sid)
            except Exception:
                logger.exception("Pipeline for %s", sid)
        except Exception as e:
            logger.error("Assembling session %s failed: %s", sid, e)
            with lock(sid):
                write_state(sid, {"device_id": device_id, "state": "open", "error": str(e)})

    def resume_assembling() -> None:
        """Sessions that were being assembled when the server stopped: start again where they were."""
        for f in sorted(incoming.glob("*/state.json")):
            try:
                state = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            c = state.get("completion")
            if state.get("state") == "assembling" and c:
                logger.info("Resuming session %s", f.parent.name)
                threading.Thread(target=assemble, args=(f.parent.name, c["session"], c["parts"], c["who"],
                                                        c.get("activity")), daemon=True).start()

    if start_worker:
        resume_assembling()

    @app.delete("/sessions/{sid}")
    def delete(sid: str, device_id: str = Depends(device)):
        d = folder(sid)
        with lock(sid):
            state = read_state(sid)
            if state is None:
                return {"state": "deleted"}
            if state.get("device_id", device_id) != device_id:
                raise HTTPException(409, "session belongs to another device")
            if state["state"] in ("assembling", "complete"):
                raise HTTPException(409, "session is already complete")
            shutil.rmtree(d)
            logger.info("Deleted session %s", sid)
        return {"state": "deleted"}

    # ---------------------------------------------------------- pipeline

    def recording(sid: str, who: dict) -> Path:
        """The finished session folder of a recording of this lecturer."""
        folder(sid)
        f = sessions / sid
        if not (f / "session.json").exists() or not who.get("user_id") or Worker.owner(f) != who["user_id"]:
            raise HTTPException(404, "no such recording of yours")
        return f

    @app.get("/sessions/{sid}/pipeline")
    def pipeline_state(sid: str, who: dict = Depends(identity)):
        return worker.state(recording(sid, who))

    @app.post("/sessions/{sid}/pipeline")
    def pipeline_action(sid: str, body: dict, who: dict = Depends(identity)):
        f = recording(sid, who)
        action = body.get("action")
        if action not in ACTIONS:
            raise HTTPException(422, f"action must be one of {', '.join(ACTIONS)}")
        error = worker.act(f, action)
        if error:
            raise HTTPException(409, error)
        logger.info("Pipeline %s for %s", action, sid)
        return worker.state(f)

    # ---------------------------------------------------------- profiles

    def lecturer(who: dict = Depends(identity)) -> dict:
        if not who.get("user_id"):
            raise HTTPException(403, "this token belongs to no lecturer")
        return who

    def answer(who: dict, modules: dict[str, dict], preferences: dict[str, dict]) -> dict:
        return {"user_id": who["user_id"], "user_name": who.get("user_name", ""),
                "modules": sorted(modules.values(), key=lambda e: e["id"]),
                "preferences": dict(sorted(preferences.items()))}

    @app.get("/profile")
    def get_profile(who: dict = Depends(lecturer)):
        return answer(who, *store.load(who["user_id"]))

    @app.post("/profile/sync")
    def sync_profile(body: dict, who: dict = Depends(lecturer)):
        try:
            entries = [profiles.clean(e) for e in body.get("modules") or []]
            prefs = profiles.clean_preferences(body.get("preferences"))
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        with lock("profile:" + who["user_id"]):
            modules, preferences = store.load(who["user_id"])
            modules = profiles.merge(modules, entries)
            preferences = profiles.merge_preferences(preferences, prefs)
            store.save(who["user_id"], modules, preferences)
        return answer(who, modules, preferences)

    # ---------------------------------------------------------- the page "Meine Aufnahmen"

    pages = Sessions()
    media_types = {".mp4": "video/mp4", ".vtt": "text/vtt; charset=utf-8", ".jpg": "image/jpeg",
                   ".pdf": "application/pdf"}

    def viewer(request: Request) -> dict:
        """The lecturer of a page session (header or ?s=) or of a device token (header only)."""
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        who = pages.identity(given or request.query_params.get("s", ""))
        if who is None:
            if not given:
                raise HTTPException(401, "not signed in")
            who = identity(request)
        if not who.get("user_id"):
            raise HTTPException(403, "this token belongs to no lecturer")
        return who

    def mine(who: dict) -> MyRecordings:
        return MyRecordings(data_dir, who["user_id"], worker, store, lock)

    @app.get("/library", include_in_schema=False)
    def library_root():
        return RedirectResponse("library/")

    @app.get("/library/", response_class=HTMLResponse)
    def library_page():
        """ui.html with the flag that switches it to its server mode; read anew, it is small."""
        page = (ROOT / "ui.html").read_text(encoding="utf-8")
        head = '<head><script>window.FLEX3_SERVER = {};</script><link rel="icon" type="image/png" href="icon.png">'
        return HTMLResponse(page.replace("<head>", head, 1), headers={"Cache-Control": "no-store"})

    # the app's icon in the browser tab; /favicon.ico for browsers that ask there on their own
    @app.get("/library/icon.png", include_in_schema=False)
    def library_icon():
        return FileResponse(ROOT / "assets" / "icon.png", media_type="image/png",
                            headers={"Cache-Control": "max-age=86400"})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(ROOT / "assets" / "icon.ico", media_type="image/x-icon",
                            headers={"Cache-Control": "max-age=86400"})

    @app.post("/library/ticket")
    def library_ticket(who: dict = Depends(viewer)):
        t = pages.ticket(who)
        return {"ticket": t, "path": f"/library/#ticket={t}"}

    @app.post("/library/session")
    def library_session(body: dict):
        opened = pages.open(str(body.get("ticket") or ""))
        if opened is None:
            raise HTTPException(401, "this ticket is unknown, used or expired")
        token, who = opened
        return {"session": token, "user_name": who.get("user_name", "")}

    @app.post("/library/api/{call}")
    def library_call(call: str, args: list = Body(default=[]), who: dict = Depends(viewer)):
        if call not in CALLS:
            raise HTTPException(404, "unknown call")
        try:
            return getattr(mine(who), call)(*args)
        except (TypeError, ValueError) as e:
            raise HTTPException(422, str(e)) from None

    @app.get("/library/media/{sid}/{name}")
    def library_media(sid: str, name: str, who: dict = Depends(viewer)):
        r = mine(who)
        if name == "summary.pdf":
            path = r._library[sid] / name if sid in r._library else None
        else:
            path = r._media(sid, name)
        if path is None or not path.is_file():
            raise HTTPException(404, "no such file")
        return FileResponse(path, media_type=media_types.get(path.suffix, "application/octet-stream"),
                            headers={"Cache-Control": "no-store"})

    @app.get("/library/package/{sid}")
    def library_package(sid: str, who: dict = Depends(viewer)):
        r = mine(who)
        path = r.package(sid)
        if path is None:
            raise HTTPException(404, "no package of what is published now")
        return FileResponse(path, media_type="application/zip", filename=r.package_name(sid))

    @app.get("/library/package/{sid}/{name:path}")
    def library_package_file(sid: str, name: str, who: dict = Depends(viewer)):
        """One file of the package, for a browser that unpacks it into the lecturer's folder for uploads
        itself (since 2026-11-25); the package is stored, so the file streams out of it as it is. The
        name is the one in the package, with the video's folder ("<video>/<file>", since 2026-12-08);
        only names the package holds are served."""
        path = mine(who).package(sid)
        if path is None:
            raise HTTPException(404, "no package of what is published now")
        z = zipfile.ZipFile(path)
        try:
            info = z.getinfo(name)
        except KeyError:
            z.close()
            raise HTTPException(404, "no such file in the package") from None

        def chunks():
            with z, z.open(info) as f:
                while block := f.read(1 << 20):
                    yield block
        return StreamingResponse(chunks(), media_type="application/octet-stream",
                                 headers={"Content-Length": str(info.file_size)})

    @app.post("/library/whoami")
    def library_whoami(who: dict = Depends(viewer)):
        return {"user_name": who.get("user_name", ""), "admin": accounts.is_admin(who["user_id"])}

    # ---------------------------------------------------------- the page "Verwaltung" (since 2026-12-08)
    # Lecturers, connection codes and devices in the browser, for lecturers marked as admin (admin.py
    # make-admin). It is reached from "Meine Aufnahmen" and signs in with the same page session, so it
    # needs no password of its own; the right is looked up anew on every request.

    def admin(who: dict = Depends(viewer)) -> dict:
        if not accounts.is_admin(who["user_id"]):
            raise HTTPException(403, "Die Verwaltung ist nur für Admins.")
        return who

    def recordings_per_user() -> dict[str, int]:
        counts: dict[str, int] = {}
        for f in sessions.glob("*/session.json"):
            try:
                user = json.loads(f.read_text(encoding="utf-8")).get("instructor_id", "")
            except (OSError, ValueError):
                continue
            counts[user] = counts.get(user, 0) + 1
        return counts

    def code_for(user_id: str, request: Request) -> dict:
        key = accounts.invite(user_id)
        until = accounts.open_invites().get(user_id, {}).get("until", "")
        return {"code": connection_code(key, url or str(request.base_url)), "until": until}

    @app.get("/library/admin", include_in_schema=False)
    def admin_root():
        return RedirectResponse("admin/")

    @app.get("/library/admin/", response_class=HTMLResponse)
    def admin_page():
        page = (Path(__file__).parent / "admin.html").read_text(encoding="utf-8")
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.get("/library/admin/media/{user_id}/{sid}/{name}")
    def admin_media(user_id: str, sid: str, name: str, who: dict = Depends(admin)):
        """A video or subtitle file of anyone's recording; the <video> element sends the session as ?s=."""
        path = MyRecordings(data_dir, user_id, worker, store, lock)._media(sid, name)
        if path is None or not path.is_file():
            raise HTTPException(404, "no such file")
        return FileResponse(path, media_type=media_types.get(path.suffix, "application/octet-stream"),
                            headers={"Cache-Control": "no-store"})

    @app.get("/library/admin/log/{device_id}/{kind}")
    def admin_log(device_id: str, kind: str, who: dict = Depends(admin)):
        path = log_file(device_id, kind)
        if not path.is_file():
            raise HTTPException(404, "no log from this device yet")
        logger.info("Admin %s read the %s log of device %s", who["user_id"], kind, device_id)
        return FileResponse(path, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "no-store"})

    @app.post("/library/admin/api/{call}")
    def admin_call(call: str, request: Request, args: list = Body(default=[]), who: dict = Depends(admin)):
        try:
            if call == "overview":
                devices, invites, counts = accounts.devices(), accounts.open_invites(), recordings_per_user()
                people = [{**u, "admin": bool(u["admin"]), "recordings": counts.get(u["id"], 0),
                           "invites": invites.get(u["id"], {"count": 0, "until": ""}),
                           "devices": [{**d, "logs": logs_of(d["id"])} for d in devices if d["user_id"] == u["id"]]}
                          for u in accounts.users()]
                return {"server": name, "url": url or str(request.base_url).rstrip("/"),
                        "me": {"user_id": who["user_id"], "device_id": who.get("device_id", "")}, "people": people}
            if call == "add_person":
                person = str(args[0] if args else "").strip()
                if accounts.find_user(person):
                    raise ValueError(f"{person} gibt es schon. Ein neuer Code geht über „Neuer Code“ bei der Person.")
                user = accounts.add_user(person)
                logger.info("Admin %s added lecturer %s", who["user_id"], user["id"])
                return {"person": user, **code_for(user["id"], request)}
            if call == "new_code":
                user_id = str(args[0] if args else "")
                logger.info("Admin %s made a code for %s", who["user_id"], user_id)
                return code_for(user_id, request)
            if call == "recordings":
                person = accounts.find_user(str(args[0] if args else ""))
                if person is None:
                    raise ValueError("Diese Person gibt es nicht.")
                theirs = MyRecordings(data_dir, person["id"], worker, store, lock)
                items = [{**library.summary(f, worker.runner.queued(f)), "media": library.media(f)}
                         for f in theirs._scan().values()]
                logger.info("Admin %s listed the recordings of %s", who["user_id"], person["id"])
                return {"person": {"id": person["id"], "name": person["name"]},
                        "recordings": sorted(items, key=lambda r: r["recorded_at"], reverse=True)}
            if call == "revoke_device":
                device_id = str(args[0] if args else "")
                if not accounts.revoke(device_id):
                    raise ValueError("Dieses Gerät ist schon gesperrt oder unbekannt.")
                logger.info("Admin %s revoked device %s", who["user_id"], device_id)
                return {"revoked": device_id}
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        raise HTTPException(404, "unknown call")

    return app


def app_from_env() -> FastAPI:
    data = Path(os.environ.get("FLEX3_LIGHT_SERVER_DATA", "data"))
    tokens_file = os.environ.get("FLEX3_LIGHT_SERVER_TOKENS")
    tokens = json.loads(Path(tokens_file).read_text(encoding="utf-8")) if tokens_file else {}
    secrets_file = os.environ.get("FLEX3_LIGHT_SERVER_SECRETS")
    secrets = json.loads(Path(secrets_file).read_text(encoding="utf-8")) if secrets_file else {}
    return create_app(data, tokens, keys=lambda service: secrets.get(service) or None,
                      name=os.environ.get("FLEX3_LIGHT_SERVER_NAME", ""),
                      url=os.environ.get("FLEX3_LIGHT_SERVER_URL", "").rstrip("/"))
