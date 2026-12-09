"""Whether a newer FLEX3 Light has been released, and putting it in place with one click.

Decided on 2026-12-06 (Nicolas): FLEX3 Light is handed out and updated the way Markwise is. The app comes as a ZIP
with a folder "FLEX3 Light" (the program and its libraries, no setup, no administrator rights), and at start it asks
the public GitHub API for the releases of winf-hsos/flex3-light, at most every six hours. The request carries
nothing about the lecturer or their recordings, only what every web request carries (the address of the computer)
and a User-Agent naming FLEX3 Light and its version. Pre-releases count; drafts do not.

"Jetzt aktualisieren" works without a helper script, since a script writing into a program folder is what endpoint
protection quarantines (SentinelOne at the university, 2026-11-16); only FLEX3 Light.exe is ever started:

1. `fetch` saves the release's ZIP into the temporary folder and checks its size and SHA-256 (GitHub's "digest").
2. `stage` unpacks it next to the program folder, as `<folder>.neu`; nothing of the running program is touched.
   Unpacked by Python, the files carry no mark of the web, so Windows asks nothing when they start.
3. `check_staged` runs the new exe with `--selftest`: a version that cannot split a recording or load its window
   never takes the place of one that can.
4. `hand_over` starts the new exe with `--finish-update`, and the running app ends.
5. `finish`, in the new program, waits until the old one has ended, moves the contents of the program folder to
   `<folder>.alt`, copies itself into the program folder, deletes `<folder>.alt` and starts the program again. If
   anything fails, the old contents are put back and started. Where a `<folder>.alt` of an earlier update is still
   held by some program, the next free `<folder>.altN` is used instead. The folder itself is never renamed, since Windows
   refuses that while a console or Explorer has it open, so a FLEX3 Light pinned to the taskbar starts the new one.
6. At the next start `clean_up` removes `<folder>.neu`, and `take_report` says how it went.

Settings, the profile, the log and the recordings are not in the program folder and are not touched. Where the
folder cannot be written to, `download` saves the ZIP into the Downloads folder with a text file of the steps to do
it by hand. Adapted from Markwise's src/markwise/updates.py.
"""
from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from version import __version__

logger = logging.getLogger(__name__)

NAME = "FLEX3 Light"
EXE = f"{NAME}.exe"
REPOSITORY = "winf-hsos/flex3-light"
RELEASES = f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=20"
RELEASE_PAGES = f"https://github.com/{REPOSITORY}/releases"
ZIP = re.compile(r"^FLEX3-Light-[\w.\-]+\.zip$", re.IGNORECASE)
TIMEOUT = 10                # seconds; without a connection the check simply finds nothing
CHUNK = 1 << 20
CHECK_EVERY = 6 * 3600      # seconds between two checks at start
REPORT = "update-report.json"
SELFTEST_TIMEOUT = 300      # seconds; the self-test needs well under a minute
WAIT_TIMEOUT = 120          # seconds the new program waits for the old one to end


class UpdateError(Exception):
    def __init__(self, code: str, message: str, **params):
        super().__init__(message)
        self.code, self.params = code, params


@dataclass
class Release:
    version: str
    tag: str
    name: str
    notes: str
    url: str                # the release page
    published: str
    prerelease: bool
    asset: str              # the file name of the ZIP
    asset_url: str
    size: int
    digest: str = ""        # "sha256:<hex>" where GitHub gives one

    def to_dict(self) -> dict:
        return asdict(self)


def parse_version(text: str) -> tuple[int, ...] | None:
    """(0, 2, 0) for "v0.2.0" or "0.2.0"; None for anything else. A suffix such as "-beta" is left out."""
    found = re.match(r"^v?(\d+(?:\.\d+)*)", (text or "").strip())
    return tuple(int(n) for n in found.group(1).split(".")) if found else None


def _request(url: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": f"FLEX3-Light/{__version__} (update check)",
                                                "Accept": "application/vnd.github+json"})


def fetch_releases() -> list[dict]:
    with urllib.request.urlopen(_request(RELEASES), timeout=TIMEOUT) as response:  # noqa: S310 (fixed https URL)
        return json.loads(response.read().decode("utf-8"))


def latest(releases: list[dict]) -> Release | None:
    """The release with the highest version that offers a FLEX3 Light ZIP; drafts are left out."""
    best: tuple[tuple[int, ...], Release] | None = None
    for raw in releases:
        version = parse_version(raw.get("tag_name", ""))
        asset = next((a for a in raw.get("assets", []) if ZIP.match(a.get("name", ""))), None)
        if raw.get("draft") or version is None or asset is None:
            continue
        release = Release(".".join(map(str, version)), raw.get("tag_name", ""), raw.get("name") or raw.get("tag_name", ""),
                          raw.get("body") or "", raw.get("html_url") or RELEASE_PAGES, raw.get("published_at") or "",
                          bool(raw.get("prerelease")), asset["name"], asset["browser_download_url"],
                          int(asset.get("size") or 0), str(asset.get("digest") or ""))
        if best is None or version > best[0]:
            best = (version, release)
    return best[1] if best else None


def check(current: str = __version__, fetch: Callable[[], list[dict]] | None = None) -> dict:
    """{current, latest, newer, error, checked}: `error` is "offline" when GitHub could not be reached."""
    checked = time.time()
    try:
        found = latest((fetch or fetch_releases)())
    except (OSError, ValueError) as exc:          # no connection, a proxy that refuses, an answer that is not JSON
        return {"current": current, "latest": None, "newer": False, "error": "offline", "detail": str(exc)[:200],
                "checked": checked}
    mine = parse_version(current) or (0,)
    newer = bool(found and (parse_version(found.version) or (0,)) > mine)
    return {"current": current, "latest": found.to_dict() if found else None, "newer": newer, "error": None,
            "checked": checked}


# --- where things are ----------------------------------------------------------------------------

def home() -> Path:
    """%APPDATA%\\flex3-light, where settings and log live; FLEX3_LIGHT_HOME for the release build's test."""
    override = os.environ.get("FLEX3_LIGHT_HOME")
    return Path(override) if override else Path(os.environ.get("APPDATA", Path.home())) / "flex3-light"


def program_folder() -> Path | None:
    """The folder of FLEX3 Light.exe when it runs as the built program; None when it runs from source."""
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None


def downloads_folder() -> Path:
    """The person's Downloads folder, wherever Windows keeps it."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                            ("Data4", ctypes.c_ubyte * 8)]

            downloads = GUID(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            path = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(downloads), 0, None, ctypes.byref(path)) == 0:
                try:
                    return Path(path.value)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(path)
        except (OSError, AttributeError):
            pass
    return Path.home() / "Downloads"


def staged_folder(program: Path) -> Path:
    return program.with_name(program.name + ".neu")


def old_folder(program: Path) -> Path:
    return program.with_name(program.name + ".alt")


def old_folders(program: Path) -> list[Path]:
    """`<folder>.alt` and the `<folder>.alt2`, `.alt3` … an update falls back to while an earlier one cannot go."""
    name = program.name + ".alt"
    return sorted(p for p in program.parent.glob(glob.escape(name) + "*")
                  if p.is_dir() and (p.name == name or p.name[len(name):].isdigit()))


def _free_old_folder(program: Path, tries: int = 6) -> Path:
    """An empty, new `<folder>.alt` to move the old contents into. A leftover of an earlier update is removed; where
    that fails, because a program still holds one of its files (OBS, started by the old FLEX3 Light, had loaded
    msvcp140.dll from it on 2026-12-08), the next free `<folder>.altN` is taken and `clean_up` tries again later."""
    old = old_folder(program)
    if old.exists():
        try:
            _retry(lambda: shutil.rmtree(old), tries=tries)
        except OSError as exc:
            logger.warning("update: %s cannot be removed yet (%s), using another folder", old, exc)
            n = 2
            while (candidate := old.with_name(f"{old.name}{n}")).exists():
                n += 1
            old = candidate
    old.mkdir()
    return old


# --- fetching ------------------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _save(release: dict, target: Path, progress: Callable[[int, int], None] | None, opener: Callable) -> None:
    """Download the release's ZIP to `target`, checked against its size and, where GitHub gives one, its SHA-256."""
    size = int(release.get("size") or 0)
    part = target.with_name(target.name + ".part")
    try:
        with opener(_request(release["asset_url"]), timeout=TIMEOUT) as response, open(part, "wb") as out:
            total = int(response.headers.get("Content-Length") or size or 0)
            done = 0
            while chunk := response.read(CHUNK):
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        if size and part.stat().st_size != size:
            raise UpdateError("update_incomplete", f"{part.name} hat {part.stat().st_size} Bytes statt {size}")
        digest = str(release.get("digest") or "")
        if digest.startswith("sha256:") and _sha256(part) != digest.split(":", 1)[1].lower():
            raise UpdateError("update_incomplete", f"{part.name} stimmt nicht mit der Prüfsumme auf GitHub überein")
        os.replace(part, target)
    except OSError as exc:
        part.unlink(missing_ok=True)
        raise UpdateError("update_download", f"Herunterladen von {release['asset']} fehlgeschlagen: {exc}") from None
    except UpdateError:
        part.unlink(missing_ok=True)
        raise


def fetch(release: dict, progress: Callable[[int, int], None] | None = None,
          opener: Callable = urllib.request.urlopen, folder: Path | None = None) -> Path:
    """Save the release's ZIP into the temporary folder."""
    folder = folder or Path(tempfile.gettempdir()) / "FLEX3-Light-update"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / release["asset"]
    _save(release, target, progress, opener)
    return target


def download(release: dict, folder: Path | None = None, progress: Callable[[int, int], None] | None = None,
             opener: Callable = urllib.request.urlopen) -> Path:
    """Save the release's ZIP into `folder` (the Downloads folder by default) and the steps next to it; the path of
    the ZIP. A ZIP that is there already with the right size is kept."""
    folder = folder or downloads_folder()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / release["asset"]
    size = int(release.get("size") or 0)
    if not (target.exists() and size and target.stat().st_size == size):
        _save(release, target, progress, opener)
    steps_file(release, target).write_text(steps(release, target), encoding="utf-8-sig")
    return target


# --- replacing the program folder (see the module's docstring) -------------------------------------

def stage(zip_path: Path, program: Path) -> Path:
    """Unpack the ZIP of a release next to the program folder, as `<folder>.neu` with the exe at its top."""
    staged = staged_folder(program)
    unpacked = program.with_name(program.name + ".neu-entpacken")
    try:
        for folder in (staged, unpacked):
            if folder.exists():
                shutil.rmtree(folder)
        with zipfile.ZipFile(zip_path) as archive:   # extractall keeps every name inside `unpacked`
            archive.extractall(unpacked)
        top = next((p.parent for p in sorted(unpacked.rglob(EXE), key=lambda p: len(p.parts))), None)
        if top is None:
            raise UpdateError("update_broken", f"In {zip_path.name} ist kein {EXE}")
        os.replace(top, staged)
    except (OSError, zipfile.BadZipFile) as exc:
        shutil.rmtree(staged, ignore_errors=True)
        raise UpdateError("update_place", f"Entpacken neben {program} fehlgeschlagen: {exc}", folder=str(program.parent)) from None
    finally:
        shutil.rmtree(unpacked, ignore_errors=True)
    return staged


def check_staged(staged: Path, run: Callable = subprocess.run) -> str:
    """Run the new program's self-test; its first line, which starts with "ok". Raises when it does not."""
    with tempfile.TemporaryDirectory(prefix="flex3-light-selftest-") as folder:
        try:
            run([str(staged / EXE), "--selftest", folder], timeout=SELFTEST_TIMEOUT, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            report = (Path(folder) / "selftest.txt").read_text(encoding="utf-8")
        except (OSError, subprocess.SubprocessError) as exc:
            raise UpdateError("update_selftest", f"Der Selbsttest der neuen Fassung lief nicht: {exc}") from None
    if not report.startswith("ok"):
        raise UpdateError("update_selftest", "Der Selbsttest der neuen Fassung ist fehlgeschlagen:\n" + report[:2000])
    return report.splitlines()[0]


def hand_over(staged: Path, program: Path, current: str = __version__, pid: int | None = None,
              start: Callable = subprocess.Popen) -> None:
    """Start the new program to put itself in place of `program` once this process (`pid`) has ended."""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    start([str(staged / EXE), "--finish-update", str(program), "--after", str(pid or os.getpid()), "--from", current],
          cwd=str(staged.parent), creationflags=flags, close_fds=True)


def install(zip_path: Path, program: Path, current: str = __version__, pid: int | None = None,
            phase: Callable[[str], None] | None = None, run: Callable = subprocess.run,
            start: Callable = subprocess.Popen) -> Path:
    """Unpack, test and hand over: everything the running program does. It should end right afterwards."""
    phase = phase or (lambda name: None)
    phase("unpack")
    staged = stage(zip_path, program)
    phase("check")
    try:
        check_staged(staged, run)
    except UpdateError:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    phase("restart")
    hand_over(staged, program, current, pid, start)
    return staged


def _wait_for_end(pid: int, timeout: float) -> bool:
    """Whether the process `pid` has ended within `timeout` seconds."""
    if sys.platform == "win32":
        import ctypes
        synchronize = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            return True                           # gone already
        try:
            return ctypes.windll.kernel32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.2)
    return False


def _retry(action: Callable[[], object], tries: int = 20, pause: float = 0.5) -> None:
    """Virus scanners and the search index hold files open for a moment after a program ends."""
    for attempt in range(tries):
        try:
            action()
            return
        except OSError:
            if attempt == tries - 1:
                raise
            time.sleep(pause)


def write_report(report: dict, folder: Path | None = None) -> None:
    folder = folder or home()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / REPORT).write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")


def take_report(folder: Path | None = None) -> dict | None:
    """How the last update went, once: {from, to, ok, error}; None when there was none."""
    path = (folder or home()) / REPORT
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    path.unlink(missing_ok=True)
    return report


def finish(program: Path, after: int, previous: str, me: Path | None = None, start: Callable | None = None,
           folder: Path | None = None, wait: float = WAIT_TIMEOUT) -> dict:
    """Put this program (the folder `me`, normally `<program>.neu`) in place of the contents of `program` once the
    process `after` has ended, and start it; on failure put the old contents back and start them. Returns the report
    it leaves in `folder` (the app's folder in %APPDATA%)."""
    me = me or Path(sys.executable).resolve().parent
    old: Path | None = None
    start = start or (lambda exe: subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True,
                                                   creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)))
    report = {"from": previous, "to": __version__, "ok": False, "error": ""}
    ended, moved, copying = False, [], False
    try:
        if not _wait_for_end(after, wait):
            raise UpdateError("update_busy", f"{NAME} {previous} hat sich nicht binnen {wait:.0f} Sekunden beendet")
        ended = True
        old = _free_old_folder(program)
        for child in sorted(program.iterdir()):
            _retry(lambda child=child: os.rename(child, old / child.name))
            moved.append(child.name)
        copying = True
        shutil.copytree(me, program, dirs_exist_ok=True)
        report["ok"] = True
    except (OSError, UpdateError) as exc:
        report["error"] = str(exc)
        try:
            if copying:   # everything old has moved out, so what is in the folder now is a part of the new version
                for child in list(program.iterdir()):
                    shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
            for name in moved:
                _retry(lambda name=name: os.rename(old / name, program / name))
            if old is not None and old.exists():
                old.rmdir()                       # made by this update, so empty once everything is back
        except OSError as again:
            report["error"] += f"; die alte Fassung zurückzulegen ist ebenfalls fehlgeschlagen: {again}"
    if report["ok"] and old is not None:
        shutil.rmtree(old, ignore_errors=True)    # what a program still holds stays for `clean_up`
    write_report(report, folder)
    # Started again, the new version or the old one put back, only once the old program has ended: with it still
    # running, a second window would only confuse.
    if ended and (program / EXE).exists() and not os.environ.get("FLEX3_LIGHT_UPDATE_NO_START"):
        start(program / EXE)
    return report


def command(argv: list[str]) -> int | None:
    """Carry out the update's own start parameters of FLEX3 Light.exe, as `hand_over` passes them; the exit code, or
    None when `argv` holds none of them.

    `--install-zip <zip>` puts the release in the ZIP in place of this program, as "Jetzt aktualisieren" does after
    the download; `--finish-update <program folder> --after <pid> --from <version>` is how the new program, started
    from `<folder>.neu`, takes the place of the old one."""
    args = argv[1:]
    if args[:1] == ["--finish-update"] and len(args) == 6 and args[2] == "--after" and args[4] == "--from":
        finish(Path(args[1]), int(args[3]), args[5])
        return 0
    if args[:1] == ["--install-zip"] and len(args) == 2:
        program = program_folder()
        try:
            if program is None:
                raise UpdateError("update_source", "--install-zip geht nur im gebauten Programm")
            install(Path(args[1]).resolve(), program)
        except UpdateError as exc:
            write_report({"from": __version__, "to": "", "ok": False, "error": str(exc)})
            return 1
        return 0
    return None


def clean_up(program: Path | None = None, tries: int = 30) -> None:
    """Remove what an update left next to the program folder; the program it came from may still be ending."""
    program = program or program_folder()
    if program is None:
        return
    for folder in (staged_folder(program), *old_folders(program)):
        if folder.exists():
            try:
                _retry(lambda folder=folder: shutil.rmtree(folder), tries=tries, pause=1.0)
            except OSError:
                pass                              # the next start tries again


def steps_file(release: dict, zip_path: Path) -> Path:
    return zip_path.with_name(f"{NAME} {release['version']} - so aktualisieren.txt")


def steps(release: dict, zip_path: Path) -> str:
    """The steps to replace the program folder by hand, with this computer's folders filled in."""
    program = program_folder()
    place = program.parent if program else None
    old = program.with_name(program.name + " alt") if program else None
    where = (f"Dein {NAME} liegt in:\n   {program}\n" if program
             else f"{NAME} läuft hier aus dem Quellcode; dort wird mit git pull aktualisiert.\n")
    return "\n".join([
        f"{NAME} {release['version']} installieren", "",
        where,
        f"1. {NAME} schließen. Eine laufende Aufnahme vorher beenden.", "",
        f"2. Den bisherigen Programmordner umbenennen, zum Beispiel in\n   {old or NAME + ' alt'}\n"
        "   (im Explorer: Rechtsklick auf den Ordner, „Umbenennen“).", "",
        f"3. Die heruntergeladene Datei\n   {zip_path}\n   mit Rechtsklick und „Alle extrahieren …“ entpacken. "
        f"Als Ziel\n   {place or f'(den Ordner, in dem {NAME} bisher lag)'}\n   eintragen. Dort entsteht wieder ein "
        f"Ordner „{NAME}“ mit {EXE}.", "",
        f"4. {EXE} im neuen Ordner starten. Ein an die Taskleiste angeheftetes {NAME} startet die neue Fassung, "
        "weil der Ordner gleich heißt. Meldet Windows „Der Computer wurde durch Windows geschützt“, auf "
        "„Weitere Informationen“ und dann „Trotzdem ausführen“ klicken.", "",
        "5. Läuft alles, den alten Ordner aus Schritt 2 löschen.", "",
        "Einstellungen, Module und Aufnahmen bleiben dabei unberührt: sie liegen nicht im Programmordner, sondern "
        "in %APPDATA%\\flex3-light, in deinem Aufnahmeordner und auf dem Server.", "",
        f"Was neu ist: {release['url']}", ""])


# --- what the window asks for ------------------------------------------------------------------------

class Updater:
    """The update as the window sees it: the last check, and an update in progress with its phase.

    `may_update()` is asked before anything is replaced; it returns a reason why not (a recording runs) or "".
    `quit()` ends the app once the new program has been started."""

    def __init__(self, settings: dict, save: Callable[[], None], may_update: Callable[[], str],
                 quit: Callable[[], None], enabled: Callable[[], bool]):
        self.settings, self._save, self._may, self._quit, self._enabled = settings, save, may_update, quit, enabled
        self.lock = threading.Lock()
        last = settings.get("update_last")
        self.result: dict | None = last if isinstance(last, dict) and last.get("current") == __version__ else None
        self.checking = False
        self.phase = ""                           # "", download, unpack, check, restart, failed
        self.progress = 0.0
        self.error = ""
        self.manual = ""                          # the ZIP saved for updating by hand
        self.report = take_report()
        threading.Thread(target=clean_up, daemon=True, name="update-clean-up").start()

    def state(self) -> dict:
        with self.lock:
            return {"current": __version__, "frozen": program_folder() is not None, "enabled": self._enabled(),
                    "result": self.result, "checking": self.checking, "phase": self.phase,
                    "progress": round(self.progress, 3), "error": self.error, "manual": self.manual,
                    "report": self.report}

    def start_check(self, force: bool = False) -> None:
        """Check in a thread of its own; at start (force False) only when switched on and the last check is old."""
        with self.lock:
            if self.checking:
                return
            if not force:
                checked = (self.result or {}).get("checked") or 0
                if not self._enabled() or time.time() - checked < CHECK_EVERY:
                    return
            self.checking = True
        threading.Thread(target=self._check, daemon=True, name="update-check").start()

    def _check(self) -> None:
        result = check()
        if result["error"]:
            logger.info("update check: GitHub not reachable (%s)", result.get("detail", ""))
        with self.lock:
            # an offline answer does not hide a newer version found before
            if not (result["error"] and self.result and self.result.get("newer")):
                self.result = result
            self.checking = False
            self.settings["update_last"] = self.result
        self._save()

    def report_seen(self) -> None:
        with self.lock:
            self.report = None

    def start_update(self) -> str:
        """Fetch, unpack, test and hand over, in a thread; returns why it cannot start, or ""."""
        with self.lock:
            release = (self.result or {}).get("latest")
            if not (self.result or {}).get("newer") or not release:
                return "Es gibt keine neuere Fassung."
            if program_folder() is None:
                return "FLEX3 Light läuft hier aus dem Quellcode; aktualisiert wird dort mit git pull."
            if self.phase and self.phase != "failed":
                return ""
        reason = self._may()
        if reason:
            return reason
        with self.lock:
            self.phase, self.progress, self.error, self.manual = "download", 0.0, "", ""
        threading.Thread(target=self._update, args=(release,), daemon=True, name="update").start()
        return ""

    def _set(self, **values) -> None:
        with self.lock:
            for k, v in values.items():
                setattr(self, k, v)

    def _update(self, release: dict) -> None:
        try:
            zip_path = fetch(release, progress=lambda done, total: self._set(progress=done / total if total else 0.0))
            reason = self._may()                  # a recording may have started meanwhile
            if reason:
                raise UpdateError("update_busy", reason)
            install(zip_path, program_folder(), phase=lambda name: self._set(phase=name, progress=0.0))
        except UpdateError as exc:
            logger.warning("update to %s failed: %s", release.get("version"), exc)
            self._set(phase="failed", error=str(exc))
            return
        except Exception as exc:                  # noqa: BLE001 - the window has to hear about it
            logger.exception("update to %s failed", release.get("version"))
            self._set(phase="failed", error=str(exc))
            return
        logger.warning("update to %s handed over, the app ends", release.get("version"))
        self._quit()

    def download_manual(self) -> str:
        """Save the ZIP and the steps into the Downloads folder and show them in Explorer; an error or ""."""
        release = (self.result or {}).get("latest")
        if not release:
            return "Es gibt keine neuere Fassung."
        try:
            target = download(release, progress=lambda done, total: self._set(progress=done / total if total else 0.0))
        except UpdateError as exc:
            return str(exc)
        self._set(manual=str(target))
        try:
            subprocess.Popen(["explorer", "/select,", str(steps_file(release, target))])
        except OSError:
            pass
        return ""
