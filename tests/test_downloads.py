"""Downloads handed to the app by the server's page through flex3light: links (2026-12-15)."""
import os
import sys
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import downloads  # noqa: E402

SID = "2026-12-09_testaufnahmen_0933"
MAIN = "2026-12-09 - Test"
FILES = [f"{MAIN}/Video.mp4", f"{MAIN}/Video.de.vtt", f"{MAIN}/Video.en.vtt", f"{MAIN}/Video (Untertitel DE).mp4",
         f"{MAIN}/Zusammenfassung.pdf", "2026-12-09 - Schleifen/Video.mp4", "2026-12-09 - Schleifen/Video.de.vtt",
         "2026-12-09 - Schleifen/Vorschaubild.jpg"]


class FakeClient:
    """The server's side of a download: the page has packed by the second question."""
    url = "https://flex3.example.org"

    def __init__(self, files=FILES, ready_after=1):
        self.files, self.asked, self.fetched = files, 0, []
        self.ready_after = ready_after

    def library_call(self, call, *args):
        assert args == (SID,)
        if call == "recording":
            self.asked += 1
            return {"stations": {"publish": "done" if self.asked > self.ready_after else "open"}}
        assert call == "publish_plan"
        return {"files": self.files, "main": MAIN, "term": "2026-27 - WS", "module": "Testaufnahmen"}

    def download(self, path, target, progress=None):
        self.fetched.append(path)
        data = b"x" * (3_000_000 if path.endswith(".mp4") else 10)
        Path(target).write_bytes(data)
        if progress:
            progress(len(data), len(data))


def test_a_link_names_a_recording_and_kinds_and_nothing_else():
    assert downloads.parse(f"flex3light://download?id={SID}&kinds=main,vtt") == {"id": SID, "kinds": ["main", "vtt"]}
    assert downloads.parse(f"FLEX3LIGHT:download?id={SID}&kinds=main,evil") == {"id": SID, "kinds": ["main"]}
    assert downloads.parse(f"flex3light://download?id=../../x&kinds=main") is None
    assert downloads.parse(f"flex3light://download?id={SID}&kinds=") is None
    assert downloads.parse(f"flex3light://delete?id={SID}&kinds=main") is None
    assert downloads.parse(f"https://download?id={SID}&kinds=main") is None
    assert downloads.link_in(["FLEX3 Light.exe", f"flex3light://download?id={SID}"]).startswith("flex3light:")
    assert downloads.link_in(["FLEX3 Light.exe"]) is None


def test_the_kinds_choose_the_same_files_as_the_page():
    pick = lambda kinds: [n for n in FILES if downloads.wanted(n, MAIN, kinds)]  # noqa: E731
    assert pick(["main", "vtt"]) == FILES[:3]                       # the usual choice
    assert pick(["summary"]) == [f"{MAIN}/Zusammenfassung.pdf"]
    assert pick(["topics"]) == ["2026-12-09 - Schleifen/Video.mp4", "2026-12-09 - Schleifen/Vorschaubild.jpg"]
    assert pick(["burned"]) == [f"{MAIN}/Video (Untertitel DE).mp4"]


def test_no_name_from_the_server_leaves_the_download_folder(tmp_path):
    assert downloads.target(tmp_path, "2026-27 - WS", "M", "a/Video.mp4") == tmp_path / "2026-27 - WS" / "M" / "a" / "Video.mp4"
    for bad in ("../Video.mp4", "a/../../x", "C:\\x/Video.mp4", "a\\b/Video.mp4"):
        with pytest.raises(ValueError):
            downloads.target(tmp_path, "2026-27 - WS", "M", bad)
    with pytest.raises(ValueError):
        downloads.target(tmp_path, "..", "M", "a/Video.mp4")


def test_fetch_waits_for_the_package_and_saves_the_chosen_files(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads.time, "sleep", lambda s: None)
    client, said = FakeClient(ready_after=2), []
    got = downloads.fetch(client, SID, ["main", "vtt"], tmp_path, said.append)
    folder = tmp_path / "2026-27 - WS" / "Testaufnahmen" / MAIN
    assert got == [folder / "Video.mp4", folder / "Video.de.vtt", folder / "Video.en.vtt"]
    assert all(f.exists() for f in got) and not list(folder.glob("*.part"))
    assert client.asked == 3                                        # it waited for the page's packing
    assert said[0].startswith("Der Server stellt die Dateien zusammen")
    assert any("von 3,0 MB" in s for s in said)                     # progress for the video
    assert client.fetched[0] == f"/library/package/{SID}/2026-12-09%20-%20Test/Video.mp4"


def test_fetch_gives_up_when_the_package_never_comes(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads.time, "sleep", lambda s: None)
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(downloads.time, "monotonic", lambda: next(clock))
    with pytest.raises(ValueError, match="nicht bereitgestellt"):
        downloads.fetch(FakeClient(ready_after=10_000), SID, ["main"], tmp_path, lambda t: None)


def test_a_second_start_hands_its_link_to_the_window(tmp_path):
    downloads.hand_over(tmp_path, "flex3light://download?id=a")
    downloads.hand_over(tmp_path, "flex3light://download?id=b")
    old = tmp_path / "1.link"
    old.write_text("flex3light://download?id=old", encoding="utf-8")
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    assert downloads.take(tmp_path) == ["flex3light://download?id=a", "flex3light://download?id=b"]
    assert downloads.take(tmp_path) == [] and not list(tmp_path.iterdir())


def test_only_the_built_app_takes_the_links():
    assert downloads.command() is None                              # tests run from source


def test_the_app_downloads_and_shows_the_files_in_explorer(tmp_path, monkeypatch):
    import contextlib
    import core
    monkeypatch.setattr(downloads.time, "sleep", lambda s: None)
    opened = []
    monkeypatch.setattr(core.subprocess, "Popen", lambda args: opened.append(args))
    monkeypatch.setattr(core.remote, "_plain_dll_search", contextlib.nullcontext)
    c = core.Core.__new__(core.Core)
    c.session, c.asking, c.download_dir = None, False, tmp_path
    c.delivery = types.SimpleNamespace(client=FakeClient(ready_after=0))
    fronted = []
    c.on_front = lambda: fronted.append(True)
    c.download(f"flex3light://download?id={SID}&kinds=main")
    video = tmp_path / "2026-27 - WS" / "Testaufnahmen" / MAIN / "Video.mp4"
    assert video.exists() and fronted
    assert opened == [["explorer", "/select,", str(video)]]
    assert c.message_kind == "ok" and "1 Datei heruntergeladen" in c.message


def test_without_a_server_the_app_says_so(tmp_path):
    import core
    c = core.Core.__new__(core.Core)
    c.session, c.asking, c.download_dir = None, False, tmp_path
    c.delivery = types.SimpleNamespace(client=None)
    c.on_front = lambda: None
    c.download(f"flex3light://download?id={SID}&kinds=main")
    assert c.message_kind == "error" and "Server" in c.message

