"""The page "Meine Aufnahmen" on the server: what a lecturer may do with their recordings.

Phase 4 of the separation of app and server (plan of 2026-11-06): the review, the approval of
the cut and the publishing run on the server, on the same page the app shows (ui.html at the
repository root, served by the server in its server mode). The actions are the app's
(recordings.py), here on the session folders of whoever asks, with the pipeline of the
server's worker and the settings of their profile. Publishing makes a zip file with the
Opencast names, which the lecturer downloads, until FLEX3 talks to Opencast itself.

The look of all videos (pipeline/style.py) belongs to the server, not to one lecturer: since
2026-11-13 the app's settings change its name, colors, captions and logo through the calls
video_style, set_video_style and set_video_logo, but only for whoever runs the server. That is
everyone listed in admins.txt in the data folder (one user id per line), and without that file
the only lecturer of a server with one, as on the lecturer's own computer.

The page signs in without a password: the app asks for a one-time ticket with its device
token and opens the page with it; the page trades the ticket for a session of a few hours
(Sessions). Videos are fetched by the <video> element, which sends no header, so their
address carries the session.
"""
from __future__ import annotations

import base64
import io
import re
import secrets
import shutil
import uuid
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from . import consent, profiles
from .worker import Worker               # puts the repository root on sys.path

import library  # noqa: E402
from lecturer_profile import code_for  # noqa: E402
from pipeline import cards, cut_rules, publish, sounds  # noqa: E402
from pipeline import style as styles  # noqa: E402
from recordings import Recordings  # noqa: E402

TICKET_SECONDS = 120
SESSION_SECONDS = 12 * 3600

# what the page may call, by the names ui.html uses with the app (api().<name>(...))
CALLS = ("data", "recordings", "recording", "start_transcription", "redo_transcription", "review_word",
         "redo_cut", "change_cut_item", "decide_cut_items", "add_cut_item", "remove_cut_item", "cover_lock", "lift_lock", "set_program_rule",
         "set_cut_metadata",
         "set_cut_cards", "set_cut_settings", "set_after_recording", "approve_cut", "recheck", "rerender", "make_summary", "publish_plan", "publish",
         "propose_topics", "change_topic", "choose_topics", "add_topic", "approve_topics", "redo_outline", "revise_topics",
         "set_languages", "set_lecturers", "delete_recording", "video_style", "set_video_style", "set_video_logo",
         "save_module", "delete_module")
ADMINS = "admins.txt"


def _norm(name: str) -> str:
    return " ".join(name.casefold().split())


class Sessions:
    """One-time tickets and the page sessions made from them, in memory: a restarted server only
    means the page asks the app for a new ticket."""

    def __init__(self):
        self.lock = threading.Lock()
        self.tickets: dict[str, tuple[dict, float]] = {}
        self.sessions: dict[str, tuple[dict, float]] = {}

    @staticmethod
    def _who(who: dict) -> dict:
        return {k: who.get(k, "") for k in ("user_id", "user_name", "device_id")}

    def ticket(self, who: dict) -> str:
        t = secrets.token_urlsafe(24)
        with self.lock:
            self._expire()
            self.tickets[t] = (self._who(who), time.time() + TICKET_SECONDS)
        return t

    def open(self, ticket: str) -> tuple[str, dict] | None:
        """A session for a valid ticket, which is used up; None otherwise."""
        with self.lock:
            self._expire()
            found = self.tickets.pop(ticket, None)
            if found is None:
                return None
            token = secrets.token_urlsafe(32)
            self.sessions[token] = (found[0], time.time() + SESSION_SECONDS)
            return token, found[0]

    def identity(self, token: str) -> dict | None:
        with self.lock:
            found = self.sessions.get(token)
            return found[0] if found and found[1] > time.time() else None

    def _expire(self) -> None:
        now = time.time()
        for store in (self.tickets, self.sessions):
            for k in [k for k, (_, until) in store.items() if until <= now]:
                del store[k]


class MyRecordings(Recordings):
    """The recordings of one lecturer on the server; made for each request."""

    def __init__(self, data_dir: Path, user_id: str, worker: Worker, store: profiles.Store,
                 lock: Callable[[str], threading.Lock]):
        self.data_dir, self.user_id = Path(data_dir), user_id
        self.worker, self.pipeline, self.store, self.lock = worker, worker.runner, store, lock
        self._library = self._scan()

    # ---------------------------------------------------------- what Recordings needs

    def _scan(self) -> dict[str, Path]:
        sessions = self.data_dir / "sessions"
        found = {}
        for f in sorted(sessions.iterdir()) if sessions.exists() else []:
            if f.is_dir() and not f.name.startswith(".") and (f / "session.json").exists() \
                    and Worker.owner(f) == self.user_id:
                found[f.name] = f
        return found

    def cut_settings(self) -> dict:
        return {**cut_rules.settings_from(self.store.values(self.user_id)),
                "sounds": sorted(sounds.available(self.data_dir / "sounds"))}

    def set_cut_settings(self, values: dict) -> None:
        with self.lock("profile:" + self.user_id):
            modules, prefs = self.store.load(self.user_id)
            current = {k[4:]: v["value"] for k, v in prefs.items() if k.startswith("cut.")}
            prefs, changed = profiles.stamp(prefs, cut_rules.cut_preferences(current, values or {}))
            if changed:
                self.store.save(self.user_id, modules, prefs)

    def set_after_recording(self, value: str) -> None:
        """What the server starts by itself once a recording of this lecturer is here; since 2026-11-25
        set on this page, no longer in the app."""
        if value not in cut_rules.AFTER_RECORDING:
            raise ValueError(f"unknown value {value!r}")
        with self.lock("profile:" + self.user_id):
            modules, prefs = self.store.load(self.user_id)
            prefs, changed = profiles.stamp(prefs, {"after_recording": value})
            if changed:
                self.store.save(self.user_id, modules, prefs)

    def _find_module(self, name: str) -> dict | None:
        return self.store.module(self.user_id, name)

    def _add_term(self, module: dict, term: str) -> None:
        with self.lock("profile:" + self.user_id):
            modules, prefs = self.store.load(self.user_id)
            m = modules.get(module["id"])
            if m is None or term in m.get("terms", []):
                return
            changed = {**m, "terms": (m.get("terms", []) + [term])[:profiles.MAX_TERMS],
                       "updated_at": max(time.time(), m["updated_at"] + 0.001)}
            try:
                modules[m["id"]] = profiles.clean(changed)
            except ValueError:
                return                               # e.g. a term longer than the profile allows
            self.store.save(self.user_id, modules, prefs)

    def _discard(self, folder: Path) -> None:
        """Into the server's trash for thirty days (retention.py); nothing is lost by a wrong click."""
        trash = self.data_dir / "trash"
        trash.mkdir(exist_ok=True)
        shutil.move(str(folder), str(trash / f"{folder.name}-{time.strftime('%Y%m%d-%H%M%S')}"))
        Path(self.package_file(folder.name)).unlink(missing_ok=True)

    # ---------------------------------------------------------- the page

    def data(self) -> dict:
        modules = self.modules()
        return {"cut": self.cut_settings(), "after_recording": cut_rules.after_recording(self.store.values(self.user_id)),
                "profile": modules, "modules": [m["name"] for m in modules]}

    # ---------------------------------------------------------- the lecturer's modules
    # Since 2026-11-25 the modules are kept on this page (Nicolas): the server has the profile, and the
    # app takes the changes over on its next sync, as from another of the lecturer's computers.

    def modules(self) -> list[dict]:
        modules, _ = self.store.load(self.user_id)
        return sorted((m for m in modules.values() if not m["deleted"]), key=lambda m: _norm(m["name"]))

    def save_module(self, entry: dict) -> str:
        """Add or change a module, with the app's rules (core.save_module); returns an error or ''."""
        entry = entry if isinstance(entry, dict) else {}
        # the name is also a folder in the lecturer's filing: without the characters Windows forbids, as in the app
        name = " ".join(re.sub(r'[<>:"/\\|?*]', "", str(entry.get("name") or "")).split()).rstrip(".")[:200]
        if not name:
            return "Ein Modul braucht einen Namen."
        eid = str(entry.get("id") or "")
        raw = entry.get("terms", "")             # one per line or separated by commas, from the editor
        terms = raw if isinstance(raw, list) else re.split(r"[,;\n]", str(raw or ""))
        language = str(entry.get("language") or "")
        fields = {"name": name,
                  "code": re.sub(r"[^a-z0-9-]+", "-", str(entry.get("code") or "").lower()).strip("-")[:40] or code_for(name),
                  "language": language if re.fullmatch(r"[a-z]{2}", language) else "de",
                  "ilias_course_id": str(entry.get("ilias_course_id") or "").strip()[:100],
                  "opencast_series_id": str(entry.get("opencast_series_id") or "").strip()[:100],
                  "terms": list(dict.fromkeys(str(t).strip()[:profiles.TERM_LIMIT] for t in terms if str(t).strip()))[:profiles.MAX_TERMS]}
        with self.lock("profile:" + self.user_id):
            modules, prefs = self.store.load(self.user_id)
            if any(_norm(m["name"]) == _norm(name) and m["id"] != eid for m in modules.values() if not m["deleted"]):
                return "Ein Modul mit diesem Namen gibt es schon."
            old = modules.get(eid) if eid else None
            if eid and (old is None or old["deleted"]):
                return "Dieses Modul gibt es nicht mehr."
            new = {**(old or {"id": uuid.uuid4().hex, "updated_at": 0.0}), **fields, "deleted": False}
            new["updated_at"] = max(time.time(), new["updated_at"] + 0.001)
            modules[new["id"]] = profiles.clean(new)
            self.store.save(self.user_id, modules, prefs)
        return ""

    def delete_module(self, eid: str) -> None:
        """A tombstone, so a computer that still has the module does not bring it back."""
        with self.lock("profile:" + self.user_id):
            modules, prefs = self.store.load(self.user_id)
            old = modules.get(str(eid))
            if old is None or old["deleted"]:
                return
            modules[old["id"]] = {**old, "deleted": True, "updated_at": max(time.time(), old["updated_at"] + 0.001)}
            self.store.save(self.user_id, modules, prefs)

    # ---------------------------------------------------------- the look of all videos

    def _style_dir(self) -> Path:
        return Path(getattr(self.pipeline, "style_dir", None) or self.data_dir / "style")

    def may_style(self) -> bool:
        """Whether this lecturer may change the look of all videos (see the module's docstring)."""
        listed = self.data_dir / ADMINS
        if listed.exists():
            ids = {x.strip() for x in listed.read_text(encoding="utf-8-sig").splitlines()}
            return self.user_id in ids
        db = self.data_dir / "accounts.sqlite"
        if not db.exists():
            return True                              # a server with tokens and no accounts: a test or one person
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return con.execute("SELECT count(*) FROM users").fetchone()[0] <= 1
        finally:
            con.close()

    @staticmethod
    def _picture(img) -> str:
        out = io.BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=88)
        return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()

    def video_style(self) -> dict:
        """The look of all videos for the settings: name, colors, captions, whether there is a logo, and
        a title card and a burned-in caption as pictures."""
        from PIL import Image, ImageDraw
        s = styles.load(self._style_dir())
        with tempfile.TemporaryDirectory() as work:
            png = cards.card(Path(work) / "title.png", 1280, 720, "Schleifen und Bedingungen", "Modul",
                             "13. November 2026   Name", style=s)
            with Image.open(png) as img:
                title = self._picture(img.resize((640, 360)))
        # a caption as languages.py burns it in, on a grey screen
        pic = Image.new("RGB", (640, 120), (58, 62, 68))
        draw = ImageDraw.Draw(pic, "RGBA")
        font = cards._font(s, int(360 * s["captions"]["size"] / 100), "semibold")
        words = ["Das", "ist", "eine", "Untertitelzeile."]
        widths = [draw.textlength(w + " ", font=font) for w in words]
        x0 = (640 - sum(widths)) / 2
        pad = font.size * 0.25
        draw.rectangle((x0 - pad, 60 - font.size * 0.7, x0 + sum(widths) + pad, 60 + font.size * 0.7),
                       fill=(0, 0, 0, int(255 * s["captions"]["box"])))
        h = s["captions"]["highlight"]
        lit = (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16))
        x = x0
        for k, w in enumerate(words):
            draw.text((x, 60), w, font=font, anchor="lm", fill=lit if k == 2 else (255, 255, 255))
            x += widths[k]
        return {"may_edit": self.may_style(), "name": s["name"], "colors": s["colors"], "captions": s["captions"],
                "logo": bool(styles.asset(s, "logo")), "problems": s["problems"],
                "preview": title, "caption_preview": self._picture(pic)}

    def set_video_style(self, changes: dict) -> dict:
        if not self.may_style():
            raise ValueError("Das Aussehen der Videos legt fest, wer den Server betreibt.")
        with self.lock("style"):
            styles.save(self._style_dir(), changes or {})
        return self.video_style()

    def set_video_logo(self, data: str, kind: str = "png") -> dict:
        """The logo as base64 (empty: remove it)."""
        if not self.may_style():
            raise ValueError("Das Aussehen der Videos legt fest, wer den Server betreibt.")
        try:
            raw = base64.b64decode(data or "", validate=True)
        except ValueError:
            raise ValueError("Das Logo kam nicht vollständig an.") from None
        with self.lock("style"):
            styles.set_logo(self._style_dir(), raw or None, "jpg" if kind in ("jpg", "jpeg") else "png")
        return self.video_style()

    # ---------------------------------------------------------- publishing: a package to download

    def package_file(self, sid: str) -> Path:
        return self.data_dir / "packages" / f"{sid}.zip"

    def package_name(self, sid: str) -> str:
        folder = self._library.get(sid)
        return f"{publish.stem(folder)}.zip" if folder else "recording.zip"

    def publish_plan(self, sid: str) -> dict:
        folder = self._library.get(sid)
        if folder is None:
            return {"folder": "", "files": [], "package": True}
        meta = library.summary(folder)
        names = publish.package_names(folder)
        # the folder of the long version, so the page can tell it from topic videos when it lets the
        # lecturer choose what to download (2026-12-15)
        main = next((packed.split("/")[0] for name, packed in names if name == "edited.mp4"), "")
        return {"folder": "", "files": [packed for _, packed in names], "main": main, "package": True,
                "term": meta["term"], "module": publish.clean(meta["module"]), "name": self.package_name(sid)}

    def publish(self, sid: str) -> str:
        """Pack the finished files into the zip file the page then downloads, and release the recording
        for publication in its session.json; returns an error or ''."""
        folder = self._library.get(sid)
        if folder is None or not folder.exists():
            return "Die Aufnahme ist nicht mehr in der Ablage."
        if library.stations(folder)["cut"] != "done":
            return "Veröffentlichen geht erst, wenn das geschnittene Video fertig ist."
        with self.pipeline.lock:
            if self.pipeline.active == str(folder):
                return "An dieser Aufnahme wird gerade gearbeitet. Versuch es gleich noch einmal."
            try:
                publish.make_package(folder, self.package_file(sid))
            except (OSError, ValueError) as e:
                return str(e) if isinstance(e, (FileNotFoundError, ValueError)) else f"Packen fehlgeschlagen: {e}"
            consent.release(folder)               # publishing is the lecturer's release of this recording
        return ""

    def package(self, sid: str) -> Path | None:
        """The zip file of a recording if it holds what is published now."""
        folder = self._library.get(sid)
        f = self.package_file(sid)
        return f if folder and f.exists() and publish.current(folder) else None
