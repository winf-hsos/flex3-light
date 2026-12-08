"""Step "publish", first part: the finished files leave the session folder for the folder from
which the lecturer uploads them (decision of 2026-11-05). Since 2026-12-08 each video has a folder of
its own that carries the name, and the files in it have short names:

  <root>\\<term>\\<module>\\<date> - <title>\\Video.mp4           the long version
                                                   Video.<language>.vtt  its subtitles
                                                   Video (Untertitel EN).mp4
                                                   Zusammenfassung.pdf
  <root>\\<term>\\<module>\\<date> - <clip or topic>\\Video.mp4    each clip and topic video
                                                   Video.<language>.vtt
                                                   Vorschaubild.jpg, Beschreibung.txt (a topic video)

The first version of the folders (also 2026-12-08) repeated the long Opencast name
"<date> - <module> - <title> - <topic>" in the folder and in every file; with the folder for uploads,
term and module in front, a path passed the 260 characters Windows allows, and Edge and Chrome
cannot write such a file (they report it as not found). The module is the folder above, so the names
leave it out, and a folder's name is cut to FOLDER_LENGTH characters. The title for Opencast is the
folder's name; a topic video's Beschreibung.txt has title and description. What languages.py made
(since 2026-11-13) lies with its video. In a package the videos carry their subtitles as tracks too.

The files are moved, not copied. publish.json in the session folder records where each one
went, so that the window still plays them and the next publication of a new render replaces
them instead of leaving old ones behind.
"""
from __future__ import annotations

import datetime as dt
import re
import shutil
from pathlib import Path
from typing import Callable

from . import files

SUMMARY_NAME = "Zusammenfassung"
FOLDER_LENGTH = 80                                        # characters of a video's folder name at most
_FORBIDDEN = re.compile(r'[<>"|?*\x00-\x1f]')


def clean(text: str) -> str:
    """Text as part of a Windows file name: no reserved characters, no ' - ' inside, which separates
    the parts, and no dot or space at the end."""
    t = (text or "").replace(":", " –").replace("/", "-").replace("\\", "-")
    t = _FORBIDDEN.sub("", t).replace(" - ", " – ")
    return re.sub(r"\s+", " ", t).strip().rstrip(". ")


def _render_signature(folder: Path) -> str | None:
    return files.read_json(folder / "render.json").get("signature")


def _parts(folder: Path) -> tuple[str, str, str]:
    """(date, module, title) of a session folder, cleaned for file names."""
    meta = files.read_json(folder / "session.json")
    e = files.read_json(folder / "edit.json")
    date = (meta.get("recorded_at") or "")[:10] or folder.name[:10]
    module = meta.get("course_name") or folder.parent.name
    topic = folder.name.split(" - ", 1)[1] if " - " in folder.name else folder.name
    title = ((e.get("cards") or {}).get("title") or {}).get("title") or meta.get("topic") or topic
    return clean(date), clean(module), clean(title)


def stem(folder: Path) -> str:
    """'<date> - <module> - <title>' of a session folder: the name of its package."""
    return " - ".join(x for x in _parts(Path(folder)) if x)


def _folder_name(date: str, title: str) -> str:
    """'<date> - <title>', the title cut at a word so the whole stays within FOLDER_LENGTH."""
    room = FOLDER_LENGTH - len(date) - 3
    if len(title) > room:
        title = title[:room].rsplit(" ", 1)[0] if " " in title[:room] else title[:room]
        title = title.rstrip(" .,;–-")
    return " - ".join(x for x in (date, title) if x)


def target_dir(folder: Path, root: Path) -> Path:
    """<root>\\<term>\\<module>, with term and module from the archive's own layout."""
    meta = files.read_json(folder / "session.json")
    return Path(root) / folder.parent.parent.name / clean(meta.get("course_name") or folder.parent.name)


def plan(folder: Path, root: Path) -> list[tuple[str, Path]]:
    """(file in the session folder, where it goes) for everything the last render made, plus the
    summary if it belongs to that render. Files already moved are planned from their old place."""
    folder = Path(folder)
    made = files.read_json(folder / "render.json")
    if not made:
        return []
    out_dir = target_dir(folder, root)
    date, _, title = _parts(folder)
    base = _folder_name(date, title)                       # the long version's folder
    moves: list[tuple[str, Path]] = []
    dirs = {"edited": base}                                # video -> its folder, for languages.py
    languages = []
    for name in made.get("files", []):
        m = re.fullmatch(r"edited(\.([a-z]{2})\.vtt|\.mp4)", name)
        if m:
            moves.append((name, out_dir / base / f"Video{m.group(1)}"))
            if m.group(2):
                languages.append(m.group(2))
    used: set[str] = {base.lower()}

    def own(wanted: str) -> str:
        """A folder for a clip or topic video that no other video of the recording has."""
        first = _folder_name(date, wanted)
        name, k = first, 2
        while name.lower() in used:                        # two videos with the same title
            name, k = f"{first} ({k})", k + 1
        used.add(name.lower())
        return name

    for clip in files.read_json(folder / "clips.json").get("clips", []):
        video = own(clean(clip.get("title", "")) or Path(clip["file"]).stem)
        moves.append((clip["file"], out_dir / video / "Video.mp4"))
        for lang in languages:
            vtt = f"{Path(clip['file']).stem}.{lang}.vtt"
            if locate(folder, vtt):
                moves.append((vtt, out_dir / video / f"Video.{lang}.vtt"))
    from . import products                                # it needs render, which needs this module
    short = {".jpg": "Vorschaubild.jpg", ".txt": "Beschreibung.txt"}
    for video in products.finished(folder):              # the approved topic videos of this render
        dirs[video["name"]] = here = own(clean(video.get("title", "")) or video["name"])
        for file in video.get("files", []):
            suffix = file[len(video["name"]):]
            moves.append((file, out_dir / here / short.get(suffix, f"Video{suffix}")))
    from . import languages
    for x in languages.finished(folder):                 # subtitles in more languages, captions in the picture
        if x["video"] in dirs:
            target = f"Video.{x['language']}.vtt" if x["kind"] == "vtt" else \
                f"Video (Untertitel {x['language'].upper()}).mp4"
            moves.append((x["file"], out_dir / dirs[x["video"]] / target))
    s = files.read_json(folder / "summary.json")
    if s.get("signature") and s.get("signature") == made.get("signature") and locate(folder, "summary.pdf"):
        moves.append(("summary.pdf", out_dir / base / f"{SUMMARY_NAME}.pdf"))
    return moves


def published(folder: Path) -> dict:
    return files.read_json(Path(folder) / "publish.json")


def locate(folder: Path, name: str) -> Path | None:
    """Where a file of the session folder is now: still there, or where publishing moved it."""
    here = Path(folder) / name
    if here.exists():
        return here
    if published(folder).get("package"):               # a package leaves the files where they are
        return None
    gone = published(folder).get("files", {}).get(name)
    return Path(gone) if gone and Path(gone).exists() else None


def current(folder: Path) -> bool:
    """True if the video rendered last is published with everything that belongs to it and nothing
    else (a summary finished after publishing, a topic video approved or dropped since, makes it open
    again) and all files are where publish.json says."""
    p = published(folder)
    done = p.get("files", {})
    names = [name for name, _ in plan(Path(folder), Path(p.get("folder") or "."))]
    if p.get("package"):                               # downloaded from the server: the same files, nothing moved
        packed = dict(package_names(folder))           # a package of before 2026-12-08 has no folders: packed again
        return p.get("signature") == _render_signature(Path(folder)) and done == packed
    return bool(p) and p.get("signature") == _render_signature(Path(folder)) and \
        all(Path(t).exists() for t in done.values()) and set(names) == set(done) and \
        not any((Path(folder) / name).exists() for name in names)    # rendered again into the folder


def run(folder: Path, root: Path, discard: Callable[[Path], None] | None = None) -> dict:
    """Move the files of the last render into the publish folder; returns publish.json.

    A file of an earlier publication that is no longer wanted (a clip that is gone) is given to
    discard (the app sends it to the recycle bin). A file at the target that FLEX3 Light did not
    put there is never overwritten."""
    folder = Path(folder)
    moves = plan(folder, root)
    if not any(name == "edited.mp4" for name, _ in moves):
        raise ValueError("Es gibt noch kein geschnittenes Video zum Veröffentlichen.")
    before = published(folder).get("files", {})
    ours = {str(Path(t)).lower() for t in before.values()}
    for name, target in moves:
        source = folder / name
        if not source.exists() and not locate(folder, name):
            raise FileNotFoundError(f"{name} fehlt im Ordner der Aufnahme.")
        if target.exists() and str(target).lower() not in ours and source.exists():
            raise FileExistsError(f"Im Ziel liegt schon eine andere Datei „{target.name}“. "
                                  "Benenne sie um oder lösche sie, dann veröffentliche erneut.")
    discard = discard or (lambda p: p.unlink(missing_ok=True))
    moved: dict[str, str] = {}

    def record() -> dict:
        keep = {k: v for k, v in before.items() if Path(v).exists() and v not in moved.values()}
        report = {"published": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                  "signature": _render_signature(folder), "folder": str(target_dir(folder, root)),
                  "files": {**keep, **moved}}
        files.write_json(folder / "publish.json", report)
        return report

    try:
        for name, target in moves:
            source = folder / name
            if source.exists():                       # new from the last render: replaces the old one
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    discard(target)
                files.retry(lambda: shutil.move(str(source), str(target)))
            else:                                     # moved before; follows a changed name
                where = locate(folder, name)
                if where != target:                   # e.g. into the video's own folder (2026-12-08)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    files.retry(lambda: shutil.move(str(where), str(target)))
            moved[name] = str(target)
    except Exception:
        record()                                      # the window still finds what moved so far
        raise
    out_dir = target_dir(folder, root)
    for old in before.values():                       # files of an earlier render that are not wanted now
        if old not in moved.values() and Path(old).exists():
            discard(Path(old))
    for old in before.values():                       # the folder of a clip that is gone or was renamed
        _drop_if_empty(Path(old).parent, out_dir)
    before = {}
    return record()


def _drop_if_empty(directory: Path, out_dir: Path) -> None:
    """Remove a video's folder below out_dir once nothing is left in it; never out_dir itself."""
    try:
        if directory.parent == out_dir and directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    except OSError:
        pass


# ---------------------------------------------------------------- the server: a package to download
# On the server the files stay in the session folder; the lecturer downloads them as one zip
# file with the names above and uploads them to Opencast by hand, until FLEX3 talks to
# Opencast itself (plan of 2026-11-06, phase 4). publish.json then says "package": true and
# lists the names in the package instead of where files went. Like the upload folder, the package
# has a folder for each video (since 2026-12-08), so a name in it is "<date> - <title>/Video.mp4".

def package_names(folder: Path) -> list[tuple[str, str]]:
    """(file in the session folder, its name in the package) for everything plan() would move."""
    return [(name, target.relative_to(target.parent.parent).as_posix())
            for name, target in plan(Path(folder), Path("."))]


def tracks(name: str, names: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """(subtitle file, language) of a video in the package, in the order of the package; none for a video
    with captions in the picture."""
    m = re.fullmatch(r"(edited|topic-\d{2})\.mp4", name)
    if not m:
        return []
    return [(n, n.split(".")[1]) for n, _ in names if re.fullmatch(m.group(1) + r"\.[a-z]{2}\.vtt", n)]


def with_tracks(video: Path, vtts: list[tuple[Path, str]], out: Path) -> None:
    """The video with its subtitles as tracks (mov_text), picture and sound copied as they are."""
    import subprocess
    from . import binaries, languages
    args = [binaries.ffmpeg(), "-hide_banner", "-v", "error", "-y", "-i", str(video)]
    for path, _ in vtts:
        args += ["-i", str(path)]
    args += ["-map", "0:v", "-map", "0:a?"] + [x for k in range(len(vtts)) for x in ("-map", f"{k + 1}:0")]
    args += ["-c", "copy", "-c:s", "mov_text"]
    for k, (_, lang) in enumerate(vtts):
        args += [f"-metadata:s:s:{k}", f"language={languages.ISO3.get(lang, 'und')}",
                 f"-metadata:s:s:{k}", f"title={languages.NAMES.get(lang, lang)}"]
    args += ["-f", "mp4", str(out)]
    r = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=binaries.flags())
    if r.returncode != 0:
        raise OSError("Untertitel ließen sich nicht ins Video legen: " + r.stderr[:300])


def make_package(folder: Path, target: Path) -> dict:
    """Write the zip file of a recording's finished files to target and record it in publish.json."""
    import zipfile
    folder, target = Path(folder), Path(target)
    names = package_names(folder)
    if not any(name == "edited.mp4" for name, _ in names):
        raise ValueError("Es gibt noch kein geschnittenes Video zum Veröffentlichen.")
    for name, _ in names:
        if not (folder / name).exists():
            raise FileNotFoundError(f"{name} fehlt im Ordner der Aufnahme.")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tracked = target.with_name(target.name + ".video.tmp")
    untracked = []                                        # videos whose subtitles are only beside them
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as z:   # videos do not shrink
            for name, packed in names:
                vtts = tracks(name, names)
                if vtts:                                  # the subtitles inside the video too, to switch on
                    try:
                        with_tracks(folder / name, [(folder / n, lang) for n, lang in vtts], tracked)
                    except OSError:                       # the .vtt files are in the package all the same
                        untracked.append(name)
                    else:
                        z.write(tracked, packed)
                        tracked.unlink()
                        continue
                z.write(folder / name, packed)
        tmp.replace(target)
    finally:
        tracked.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)
    report = {"published": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
              "signature": _render_signature(folder), "package": True, "folder": "",
              "files": {name: packed for name, packed in names}}
    if untracked:
        report["untracked"] = untracked
    files.write_json(folder / "publish.json", report)
    return report
