"""Publishing, first part: the finished files move to the upload folder, each video in a folder of
its own that carries its name, the files in it with short names."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import files, publish, summary  # noqa: E402

BASE = "2026-11-04 - Algorithmen"                       # the long version's folder: no module, it is the folder above
INTRO, SORT = "2026-11-04 - Einführung", "2026-11-04 - Sortieren"


def session(tmp_path: Path, signature="r1", clips=("Einführung", "Sortieren"), with_summary=True) -> Path:
    folder = tmp_path / "archive" / "2026-27 - WS" / "Digitalisierung und Programmierung" / "2026-11-04 - Algorithmen"
    folder.mkdir(parents=True, exist_ok=True)
    files.write_json(folder / "session.json", {"recorded_at": "2026-11-04T10:15:00+01:00",
                                               "course_name": "Digitalisierung und Programmierung",
                                               "topic": "Algorithmen"})
    made = ["edited.mp4", "edited.de.vtt", "edited.en.vtt"]
    for name in made:
        (folder / name).write_text(f"{name} {signature}", encoding="utf-8")
    entries = []
    for k, title in enumerate(clips, 1):
        name = f"clip-{k:02d}.mp4"
        (folder / name).write_text(f"{name} {signature}", encoding="utf-8")
        (folder / f"clip-{k:02d}.de.vtt").write_text("WEBVTT", encoding="utf-8")
        entries.append({"file": name, "title": title})
    files.write_json(folder / "clips.json", {"clips": entries})
    files.write_json(folder / "render.json", {"signature": signature, "files": made + [c["file"] for c in entries]})
    if with_summary:
        (folder / "summary.pdf").write_text("pdf", encoding="utf-8")
        files.write_json(folder / "summary.json", {"signature": signature})
    return folder


def test_clean_keeps_the_parts_apart_and_windows_happy():
    assert publish.clean("Teil 1: Sortieren / Suchen?") == "Teil 1 – Sortieren – Suchen"
    assert publish.clean("Bäume - und Graphen. ") == "Bäume – und Graphen"
    assert publish.clean('a<b>"c|d*') == "abcd"


def test_names_are_short_in_named_folders(tmp_path):
    folder = session(tmp_path)
    root = tmp_path / "out"
    names = {n: t for n, t in publish.plan(folder, root)}
    target = root / "2026-27 - WS" / "Digitalisierung und Programmierung"
    assert names["edited.mp4"] == target / BASE / "Video.mp4"
    assert names["edited.en.vtt"] == target / BASE / "Video.en.vtt"
    assert names["clip-01.mp4"] == target / INTRO / "Video.mp4"
    assert names["clip-02.de.vtt"] == target / SORT / "Video.de.vtt"
    assert names["summary.pdf"] == target / BASE / "Zusammenfassung.pdf"   # with the long version
    assert "clip-01.en.vtt" not in names                    # only subtitles that exist


def test_title_card_wins_and_equal_titles_get_a_number(tmp_path):
    folder = session(tmp_path, clips=("Übung", "Übung", "Suchen und Sortieren"))
    files.write_json(folder / "edit.json", {"cards": {"title": {"title": "Suchen und Sortieren"}}})
    dirs = {t.parent.name for _, t in publish.plan(folder, tmp_path / "out")}
    assert dirs == {"2026-11-04 - Suchen und Sortieren", "2026-11-04 - Übung", "2026-11-04 - Übung (2)",
                    "2026-11-04 - Suchen und Sortieren (2)"}     # a clip named like the lecture too


def test_a_long_title_is_cut_at_a_word(tmp_path):
    folder = session(tmp_path, clips=("Unbeantwortbare Fragen, kausale Fehlschlüsse und warum Korrelation "
                                      "allein noch keine Ursache belegt",))
    dirs = [t.parent.name for n, t in publish.plan(folder, tmp_path / "out") if n == "clip-01.mp4"]
    assert dirs == ["2026-11-04 - Unbeantwortbare Fragen, kausale Fehlschlüsse und warum Korrelation"]
    assert len(dirs[0]) <= publish.FOLDER_LENGTH


def test_publishing_moves_and_the_window_still_finds_everything(tmp_path):
    folder = session(tmp_path)
    root = tmp_path / "out"
    report = publish.run(folder, root)
    target = root / "2026-27 - WS" / "Digitalisierung und Programmierung"
    assert not (folder / "edited.mp4").exists() and (target / BASE / "Video.mp4").exists()
    assert report["folder"] == str(target) and len(report["files"]) == 8
    assert publish.locate(folder, "clip-02.mp4") == target / SORT / "Video.mp4"
    assert sorted(p.name for p in target.iterdir()) == [BASE, INTRO, SORT]
    assert publish.current(folder) and summary.current(folder)


def test_a_new_render_replaces_the_old_files_and_drops_lost_clips(tmp_path):
    folder = session(tmp_path)
    root = tmp_path / "out"
    publish.run(folder, root)
    session(tmp_path, signature="r2", clips=("Einführung",), with_summary=False)
    assert not publish.current(folder)
    gone = []
    publish.run(folder, root, discard=lambda p: (gone.append(f"{p.parent.name}/{p.name}"), p.unlink()))
    target = root / "2026-27 - WS" / "Digitalisierung und Programmierung"
    assert (target / BASE / "Video.mp4").read_text(encoding="utf-8") == "edited.mp4 r2"
    assert f"{SORT}/Video.mp4" in gone and f"{BASE}/Zusammenfassung.pdf" in gone
    assert not (target / SORT).exists()                     # its folder goes with it
    assert publish.current(folder)


def test_a_summary_finished_later_reopens_publishing(tmp_path):
    folder = session(tmp_path, with_summary=False)
    publish.run(folder, tmp_path / "out")
    assert publish.current(folder)
    (folder / "summary.pdf").write_text("pdf", encoding="utf-8")
    files.write_json(folder / "summary.json", {"signature": "r1"})
    assert not publish.current(folder)
    publish.run(folder, tmp_path / "out")
    assert publish.current(folder) and not (folder / "summary.pdf").exists()


def test_a_foreign_file_at_the_target_is_never_overwritten(tmp_path):
    folder = session(tmp_path)
    target = tmp_path / "out" / "2026-27 - WS" / "Digitalisierung und Programmierung" / BASE
    target.mkdir(parents=True)
    (target / "Video.mp4").write_text("mine", encoding="utf-8")
    with pytest.raises(FileExistsError):
        publish.run(folder, tmp_path / "out")
    assert (target / "Video.mp4").read_text(encoding="utf-8") == "mine" and (folder / "edited.mp4").exists()
    assert not (folder / "publish.json").exists()


def test_a_missing_file_stops_before_anything_moves(tmp_path):
    folder = session(tmp_path)
    (folder / "clip-02.mp4").unlink()
    with pytest.raises(FileNotFoundError):
        publish.run(folder, tmp_path / "out")
    assert (folder / "edited.mp4").exists()


def test_rendering_again_into_the_folder_reopens_publishing(tmp_path):
    from pipeline import render
    folder = session(tmp_path)
    publish.run(folder, tmp_path / "out")
    target = tmp_path / "out" / "2026-27 - WS" / "Digitalisierung und Programmierung"
    (target / SORT / "Video.mp4").unlink()                  # deleted by hand
    assert render.missing(folder) == ["clip-02.mp4"] and not publish.current(folder)
    (folder / "clip-02.mp4").write_text("clip-02.mp4 r1", encoding="utf-8")   # what "Neu rendern" brings back
    (folder / "edited.mp4").write_text("edited.mp4 r1", encoding="utf-8")
    assert render.missing(folder) == [] and not publish.current(folder)
    publish.run(folder, tmp_path / "out")
    assert publish.current(folder) and not (folder / "edited.mp4").exists()


def test_files_published_flat_before_move_into_their_folders(tmp_path):
    folder = session(tmp_path)
    root = tmp_path / "out"
    target = root / "2026-27 - WS" / "Digitalisierung und Programmierung"
    target.mkdir(parents=True)
    old = {}
    for name, _ in publish.plan(folder, root):             # the long names of before 2026-12-08, side by side
        (folder / name).replace(target / f"2026-11-04 - Digitalisierung und Programmierung - {name}")
        old[name] = str(target / f"2026-11-04 - Digitalisierung und Programmierung - {name}")
    files.write_json(folder / "publish.json", {"signature": "r1", "folder": str(target), "files": old})
    assert publish.current(folder)                         # published is published; nothing reopens
    publish.run(folder, root)
    assert sorted(p.name for p in target.iterdir()) == [BASE, INTRO, SORT]
    assert publish.locate(folder, "summary.pdf") == target / BASE / "Zusammenfassung.pdf"
    assert publish.current(folder)


def test_a_package_has_a_folder_for_each_video(tmp_path):
    folder = session(tmp_path)
    names = dict(publish.package_names(folder))
    assert names["edited.mp4"] == f"{BASE}/Video.mp4"
    assert names["clip-01.de.vtt"] == f"{INTRO}/Video.de.vtt"
    assert names["summary.pdf"] == f"{BASE}/Zusammenfassung.pdf"
    report = {"signature": "r1", "package": True, "folder": "",
              "files": {n: f"2026-11-04 - Modul - {n}" for n in names}}
    files.write_json(folder / "publish.json", report)      # a package with the names of before
    assert not publish.current(folder)                     # is packed again
    files.write_json(folder / "publish.json", {**report, "files": names})
    assert publish.current(folder)


def test_the_summary_pdf_is_written_next_to_its_target(tmp_path, monkeypatch):
    """On the server /tmp is another disk than /data; os.replace cannot move across disks (Errno 18,
    2026-12-09). The PDF is therefore set beside summary.pdf, never in the temp folder, and ends in .pdf for Typst."""
    import json, os
    from pipeline import summary
    folder = tmp_path / "session"
    folder.mkdir()
    (folder / "render.json").write_text(json.dumps({"files": ["edited.de.vtt"], "duration": 60}), encoding="utf-8")
    (folder / "edited.de.vtt").write_text("WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nHallo zusammen\n", encoding="utf-8")
    for name in ("session.json", "edit.json", "chapters.json"):
        (folder / name).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(summary, "ask", lambda client, text: {})
    monkeypatch.setattr(summary, "pages", lambda *a: {})
    written = []
    monkeypatch.setattr(summary, "typeset", lambda data, out, work: (written.append(out), out.write_bytes(b"%PDF"), [])[2])
    real = os.replace
    def across_disks(src, dst):
        if Path(src).parent != Path(dst).parent:
            raise OSError(18, "Invalid cross-device link")
        real(src, dst)
    monkeypatch.setattr(summary.os, "replace", across_disks)
    try:
        summary.run(folder, client=None)
    except Exception:
        pass                                   # what comes after the PDF is not this test's matter
    assert written and written[0].parent == folder and written[0].suffix == ".pdf"
    assert (folder / "summary.pdf").read_bytes() == b"%PDF"
    assert not (folder / "summary.part.pdf").exists()
