"""Downloads of published recordings, handed to the app by the server's page (Nicolas, 2026-12-15).

A web page cannot open Explorer and learns only the name of a folder the lecturer chose, never its
path. So the page "Meine Aufnahmen" packs a recording on the server and then opens a link

    flex3light://download?id=<session id>&kinds=main,vtt

Windows starts FLEX3 Light with that link (the app registers the scheme for the current user, see
register()). A second start hands the link to the window already open through a small file in the
app's folder (hand_over, take). The app fetches the chosen files with its own device token into its
download folder, under term and module, and then shows them in Explorer.

The link only names a recording and kinds of files. The server is always the one the app is connected
to, and the files land only below the download folder, so a link from any other page can do no more
than download the lecturer's own recordings.
"""
from __future__ import annotations

import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Callable

SCHEME = "flex3light"
# kinds of files, as the page offers them; the page holds the same rules (wantedFile in ui.html)
KINDS = ("main", "vtt", "burned", "summary", "topics")
SESSION_ID = re.compile(r"^\d{4}-\d{2}-\d{2}_[a-z0-9-]{1,40}_[a-z0-9-]{1,40}$")    # as the server's
SUMMARY = "Zusammenfassung.pdf"


def parse(link: str) -> dict | None:
    """{"id", "kinds"} of a download link, or None for anything else."""
    try:
        u = urllib.parse.urlsplit(link.strip())
    except ValueError:
        return None
    if u.scheme.lower() != SCHEME or (u.netloc or u.path.strip("/")).lower() != "download":
        return None
    q = urllib.parse.parse_qs(u.query)
    sid = (q.get("id") or [""])[0]
    kinds = [k for k in (q.get("kinds") or [""])[0].split(",") if k in KINDS]
    if not SESSION_ID.match(sid) or not kinds:
        return None
    return {"id": sid, "kinds": kinds}


def kind(name: str, main: str) -> str:
    """The kind of a file in the package, "<video>/<file>"; main is the long version's folder."""
    folder, _, file = name.rpartition("/")
    if file == SUMMARY:
        return "summary"
    if file.endswith(".vtt"):
        return "vtt"
    if re.fullmatch(r"Video \(Untertitel [A-Z]{2}\)\.mp4", file):
        return "burned"
    return "main" if folder == main else "topics"        # a topic video, its preview image, its text


def wanted(name: str, main: str, kinds: list[str]) -> bool:
    folder = name.rpartition("/")[0]
    k = kind(name, main)
    if folder != main and k != "summary" and "topics" not in kinds:
        return False
    return k in kinds


def _safe(part: str) -> bool:
    return bool(part) and part not in (".", "..") and not re.search(r'[\\/:*?"<>|]', part)


def target(root: Path, term: str, module: str, name: str) -> Path:
    """Where a file of the package goes; refuses names that would leave the download folder."""
    parts = [term, module, *name.split("/")]
    if not all(_safe(p) for p in parts):
        raise ValueError(f"Unzulässiger Dateiname vom Server: {name}")
    return Path(root).joinpath(*parts)


def ready(client, sid: str, say: Callable[[str], None], wait: float = 300, every: float = 2) -> None:
    """Wait until the server holds the package of what is published now. The page packs it right after
    it opened the link (a browser opens an app's link only straight after a click, not after a minute of
    packing), so the app may be there first. Only the page releases a recording; a link never does."""
    until = time.monotonic() + wait
    while client.library_call("recording", sid).get("stations", {}).get("publish") != "done":
        if time.monotonic() > until:
            raise ValueError("Der Server hat die Dateien nicht bereitgestellt. Lade sie auf der Seite "
                             "„Meine Aufnahmen“ noch einmal herunter.")
        say("Der Server stellt die Dateien zusammen. Bei langen Videos dauert das bis zu einer Minute …")
        time.sleep(every)


def fetch(client, sid: str, kinds: list[str], root: Path, say: Callable[[str], None]) -> list[Path]:
    """Download the chosen files of a published recording below root; returns them in package order."""
    ready(client, sid, say)
    plan = client.library_call("publish_plan", sid)
    main = plan.get("main", "")
    chosen = [n for n in plan.get("files", []) if wanted(n, main, kinds)]
    if not chosen:
        raise ValueError("Von dieser Aufnahme ist nichts von dem da, was du ausgewählt hast.")
    done: list[Path] = []
    for k, name in enumerate(chosen, 1):
        out = target(root, plan.get("term", ""), plan.get("module", ""), name)
        out.parent.mkdir(parents=True, exist_ok=True)
        step = f"Download {k} von {len(chosen)}: {out.name}"
        say(step + " …")
        part = out.with_name(out.name + ".part")
        path = f"/library/package/{urllib.parse.quote(sid)}/{urllib.parse.quote(name)}"
        try:
            client.download(path, part, lambda got, size: say(f"{step}, {_mb(got)} von {_mb(size)} MB …")
                            if size > 2_000_000 else None)
            os.replace(part, out)
        finally:
            part.unlink(missing_ok=True)
        done.append(out)
    return done


def _mb(n: int) -> str:
    return f"{n / 1e6:.1f}".replace(".", ",") if n < 1e7 else f"{n / 1e6:.0f}"


# ---------------------------------------------------------------- the link scheme and a second start

def register(command: str) -> None:
    """Let Windows start this app for flex3light: links, for the current user only (no admin)."""
    import winreg
    base = rf"Software\Classes\{SCHEME}"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as k:
        winreg.SetValueEx(k, None, 0, winreg.REG_SZ, "URL:FLEX3 Light")
        winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\shell\open\command") as k:
        winreg.SetValueEx(k, None, 0, winreg.REG_SZ, command)


def command() -> str | None:
    """What the scheme runs: the built app with the link; None when run from source, so a developer's
    copy never takes the links from the installed app."""
    if not getattr(sys, "frozen", False):
        return None
    return f'"{sys.executable}" "%1"'


def link_in(argv: list[str]) -> str | None:
    return next((a for a in argv[1:] if a.lower().startswith(SCHEME + ":")), None)


def hand_over(folder: Path, link: str) -> None:
    """Leave the link for the window that runs (or is about to); take() picks it up."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{time.time_ns()}.tmp"
    tmp.write_text(link, encoding="utf-8")
    os.replace(tmp, tmp.with_suffix(".link"))


def take(folder: Path) -> list[str]:
    """The links left since the last call, oldest first; a link older than ten minutes is dropped."""
    links = []
    for f in sorted(Path(folder).glob("*.link")):
        try:
            text = f.read_text(encoding="utf-8")
            fresh = time.time() - f.stat().st_mtime < 600
            f.unlink()
        except OSError:
            continue
        if fresh:
            links.append(text)
    return links
