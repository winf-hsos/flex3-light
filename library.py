"""The recordings in the archive, for the page "Meine Aufnahmen".

A recording is a session folder <archive>\\<term>\\<module>\\<date> - <topic>\\ with a
session.json; older recordings filed as two loose videos are not listed. On the server a
session folder is named by its session id, so topic and term come from session.json. For
each recording the page shows its way through the pipeline in steps, in order (STEPS):
recorded, transcript, outline, edit (the proposal and its approval), longversion (the
rendered long version), topics (the topic videos), languages (subtitles in more languages and
captions in the picture, since 2026-11-13), content, publish. Since 2026-11-25 the way shows
only the steps the lecturer starts or approves; outline is a stage of the cut proposal and
stands on the page of the cut, so its state is still given here. The station "cut" spans
edit and longversion, as before 2026-11-12, for the badge and older callers.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from pipeline import cut_review, cut_rules, edit, files, languages, locks, outline, products, publish, render, review
from pipeline import screening, usage_log
from pipeline import summary as summary_step     # library.summary() is the list entry of a recording

STATIONS = ("recorded", "transcript", "cut", "content", "publish")
STEPS = ("recorded", "transcript", "outline", "edit", "longversion", "topics", "languages", "content", "publish")
MEDIA = re.compile(r"^(recording|screen|camera|edited|clip-\d{2}|topic-\d{2})\.mp4$|^(edited|topic-\d{2})\.burned\.[a-z]{2}\.mp4$"
                   r"|^(subtitles|edited|clip-\d{2}|topic-\d{2})\.[a-z]{2}\.vtt$|^(thumbnail|topic-\d{2})\.jpg$")


TERM = re.compile(r"^\d{4}(-\d{2})? - (SS|WS)$")


def semester(d: dt.date) -> str:
    """Semester folder name: winter term 1 September to end of February, summer term from 1 March."""
    if d.month >= 9:
        return f"{d.year}-{(d.year + 1) % 100:02d} - WS"
    if d.month <= 2:
        return f"{d.year - 1}-{d.year % 100:02d} - WS"
    return f"{d.year} - SS"


def _read(path: Path) -> dict:
    return files.read_json(path)


def stations(folder: Path, queued: bool | None = None) -> dict[str, str]:
    """State per station and step: done, running, waiting, failed, queued, review (waits for the lecturer),
    open (can be started), missing (files gone) or soon (not yet). queued says whether the recording waits
    in the pipeline's queue; False makes an untouched transcript "open", None leaves it "queued"."""
    steps = _read(folder / "pipeline.json").get("steps", {})
    t, s = steps.get("transcribe", {}).get("state"), steps.get("subtitles", {}).get("state")
    if s == "done":
        transcript = "done"
    elif t in ("running", "waiting", "failed"):
        transcript = t
    elif t == "done" or s == "running":
        transcript = "running"
    else:
        transcript = "open" if queued is False else "queued"
    edit_list = _read(folder / "edit.json")
    c = steps.get("cut", {}).get("state")
    r = steps.get("render", {}).get("state")
    if c == "running" or r == "running":  # the agent saves while it works; rendering follows the approval
        cut = "running"
    elif r == "failed" and edit_list.get("approved"):
        cut = "failed"
    elif edit_list and edit_list.get("approved"):   # approved: done once the video of this very list is there
        made = _read(folder / "render.json").get("signature")
        if made != render.signature(edit_list):
            cut = "queued"
        else:                                       # rendered, unless files of it were deleted since
            cut = "missing" if render.missing(folder) else "done"
    elif edit_list:
        cut = "review"
    elif c in ("waiting", "failed"):
        cut = c
    else:
        cut = "open" if transcript == "done" else "soon"
    sm = steps.get("summary", {}).get("state")
    if sm in ("running", "waiting", "failed"):
        content = sm
    elif summary_step.current(folder):
        content = "done"
    elif cut == "done":                    # follows the render by itself; by hand for older recordings
        content = "open" if queued is False else "queued"
    else:
        content = "soon"
    if cut != "done":
        out = "soon"
    elif publish.current(folder):
        out = "done"
    else:
        out = "open"                       # moving the files is the lecturer's step, never automatic
    g = steps.get("topics", {}).get("state")
    plan = _read(folder / "outline.json")
    asked = _read(folder / "pipeline.json")
    # the outline: the first stage of the cut proposal, or made anew for a recording cut before it existed
    if g == "running" and asked.get("outline_requested"):
        outlined = "running"
    elif plan and not plan.get("error"):
        outlined = "done"
    elif c == "running":
        outlined = "running"
    elif plan:
        outlined = "failed"
    elif edit_list:
        outlined = "open"                  # cut before the outline existed: made anew from the topic videos
    else:
        outlined = "open" if transcript == "done" else "soon"   # starts with the cut proposal
    # the proposal and its approval
    if c == "running":
        proposal = "running"
    elif edit_list and edit_list.get("approved"):
        proposal = "done"
    elif edit_list:
        proposal = "review"
    elif c in ("waiting", "failed"):
        proposal = c
    else:
        proposal = "open" if transcript == "done" else "soon"
    # the long version: rendered after the approval
    if not (edit_list and edit_list.get("approved")):
        longversion = "soon"
    elif r == "running":
        longversion = "running"
    else:
        longversion = cut if cut in ("failed", "queued", "missing", "done") else "queued"
    # the topic videos: proposed after the render, rendered after the second approval
    data = products.load(folder)
    if longversion != "done":
        topics = "soon"
    elif g in ("running", "failed"):
        topics = g
    elif not data:
        topics = "open"
    elif not data.get("approved"):
        topics = "review"
    elif products.due(folder):
        topics = "queued"
    else:
        topics = "done"
    # the languages: subtitles in more languages and captions in the picture, once the videos are there
    lang = steps.get("languages", {}).get("state")
    if longversion != "done":
        spoken_only = "soon"
    elif lang in ("running", "failed"):
        spoken_only = lang
    elif languages.due(folder):
        spoken_only = "queued"
    else:
        spoken_only = "done"
    return {"recorded": "done", "transcript": transcript, "cut": cut, "content": content, "publish": out,
            "outline": outlined, "edit": proposal, "longversion": longversion, "topics": topics,
            "languages": spoken_only}


def scan(archive: Path) -> dict[str, Path]:
    """session_id -> folder for every session folder in the archive."""
    found = {}
    for meta_file in Path(archive).glob("*/*/*/session.json"):
        sid = _read(meta_file).get("session_id")
        if sid:
            found[sid] = meta_file.parent
    return found


def summary(folder: Path, queued: bool | None = None) -> dict:
    meta = _read(folder / "session.json")
    topic = folder.name.split(" - ", 1)[1] if " - " in folder.name else meta.get("topic") or folder.name
    term = folder.parent.parent.name
    if not TERM.match(term):                       # a server folder: the term of the recording's date
        try:
            term = semester(dt.date.fromisoformat((meta.get("recorded_at") or "")[:10]))
        except ValueError:
            term = ""
    return {"id": meta.get("session_id", ""), "title": topic, "module": meta.get("course_name", folder.parent.name),
            "term": term, "recorded_at": meta.get("recorded_at", ""),
            "duration": meta.get("duration_sec", 0), "language": meta.get("language", "de"),
            "camera": any(t.get("kind") == "camera" for t in meta.get("tracks", [])),
            "lecturers": screening.lecturers(meta), "screened_for": screening.screened_for(folder),
            "stations": stations(folder, queued)}


def media(folder: Path) -> list[str]:
    """The video, subtitle and picture files of a recording, also those publishing moved away."""
    found = {p.name for p in folder.iterdir() if MEDIA.match(p.name)} if folder.exists() else set()
    return sorted(found | {n for n in publish.published(folder).get("files", {})     # moved by publishing
                           if MEDIA.match(n) and publish.locate(folder, n)})


def detail(folder: Path, queued: bool | None = None) -> dict:
    """What the detail view needs beyond the summary: the transcript by sentence, and the media."""
    transcript = _read(folder / "transcript.json")
    segments = [{"start": s["start"], "end": s["end"], "text": s["text"]} for s in transcript.get("segments", [])]
    return {**summary(folder, queued), "segments": segments, "media": media(folder),
            "model": transcript.get("model", ""), "terms": transcript.get("terms", []),
            "uncertain": review.uncertain(transcript) if transcript else [],
            "rated": any("confidence" in w for w in transcript.get("words", [])),
            "cut": cut_view(folder), "content": content_view(folder),
            "publish": {**publish.published(folder), "current": publish.current(folder)},
            "message": _read(folder / "pipeline.json").get("steps", {}).get("transcribe", {}).get("message", ""),
            "usage": usage_log.view(folder)}


def content_view(folder: Path) -> dict:
    """What the window shows of the summary: whether there is one for the current video, and the step's message."""
    made = _read(folder / "summary.json")
    step = _read(folder / "pipeline.json").get("steps", {}).get("summary", {})
    return {"file": "summary.pdf" if publish.locate(folder, "summary.pdf") else "", "current": summary_step.current(folder),
            "created": made.get("created", ""), "message": step.get("message", ""),
            "overview": (made.get("de") or {}).get("overview", "")}


def cut_view(folder: Path) -> dict:
    """What the approval of the cut needs: the edit list, its problems, what remains, and the programs."""
    log = _read(folder / "activity.json")
    view = {"programs": cut_rules.program_summary(log.get("activity", [])), "edit": None}
    plan = _read(folder / "outline.json")
    if plan:
        view["outline"] = plan if plan.get("error") else {
            **{k: plan.get(k) for k in ("duration", "summary", "topics", "problems", "created")},
            "pieces": [{**x, "label": outline.PIECE_KINDS.get(x["kind"], x["kind"])} for x in outline.pieces(plan)],
            "blocks": outline.blocks(plan),
            "phases": [{**p, "label": outline.KINDS.get(p["kind"], p["kind"])} for p in plan.get("phases", [])]}
    e = _read(folder / "edit.json")
    if e:
        kept = edit.kept(e, ("accepted",))
        view["edit"] = {k: e.get(k) for k in ("title", "description", "approved", "agent", "duration")}
        view["edit"]["items"] = e.get("items", [])
        view["edit"]["problems"] = edit.problems(e)
        view["edit"]["kept_seconds"] = round(sum(b - a for a, b in kept), 1)
        view["edit"]["summary"] = edit.summary(e)
        view["edit"]["cards"] = e.get("cards") or edit.default_cards(e, _read(folder / "session.json"))
        safety = locks.load(folder)
        view["privacy"] = {"locks": locks.state(folder, e), "checked": safety.get("checked"),
                           "candidates": [{**x, "label": locks.KINDS.get(x["kind"], x["kind"])}
                                          for x in safety.get("candidates", [])]}
        checked = cut_review.view(folder, e)
        if checked:
            view["review"] = checked
        made = _read(folder / "render.json")
        if made:
            view["render"] = {**made, "current": made.get("signature") == render.signature(e),
                              "missing": render.missing(folder),
                              "clips": _read(folder / "clips.json").get("clips", []),
                              "chapters": _read(folder / "chapters.json").get("chapters", [])}
            view["topics"] = products.view(folder)
            view["languages"] = languages.view(folder)
    return view
