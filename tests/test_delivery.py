"""End-to-end test of the delivery without OBS: synthetic segments in, archive and server session folder out."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))
import delivery  # noqa: E402
import split  # noqa: E402
from flex3_light_server.app import create_app  # noqa: E402
from server_client import ServerClient  # noqa: E402

TOKEN = "test-token"


def wide_segment(path: Path, seconds: float = 3) -> Path:
    """A raw OBS-like segment: 3840x1200 canvas, 30 fps, AAC 48 kHz."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=3840x1200:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(path)], check=True)
    old = time.time() - 10                     # finished long enough ago
    os.utime(path, (old, old))
    return path


@pytest.fixture(scope="module")
def segments(tmp_path_factory):
    d = tmp_path_factory.mktemp("segments")
    return [wide_segment(d / f"2026-10-26 14-0{i}-00.mkv") for i in range(3)]


@pytest.fixture
def server(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    data = tmp_path / "server"
    config = uvicorn.Config(create_app(data, {TOKEN: "flex3-light-test"}), host="127.0.0.1", port=port,
                            log_level="warning")
    srv = uvicorn.Server(config)
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", data
    srv.should_exit = True


@pytest.fixture(autouse=True)
def no_recycle_bin(monkeypatch):
    monkeypatch.setattr(delivery, "recycle", lambda p: p.unlink())


def wait_for(cond, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.2)
    raise TimeoutError


def begin(d: delivery.Delivery, archive: Path, camera=True):
    return d.begin({"name": "Digitalisierung und Programmierung", "language": "de"}, "Schleifen", camera,
                   (1920, 1152), True, archive, {"device_id": "flex3-light-test"})


class RecordingClient(ServerClient):
    """A client that notes every part it sends, with a hash of what it read from disk; `fail` makes every call
    after the first canvas minute fail as if the app had crashed."""

    def __init__(self, *args, about: dict | None = None, fail_after_first: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.sent, self._about, self.fail_after_first = [], about, fail_after_first

    def about(self):
        return self._about if self._about is not None else super().about()

    def _call(self, *args, **kwargs):
        if self.fail_after_first and any(p[0] == "canvas" for p in self.sent):
            raise OSError("the app ended")
        return super()._call(*args, **kwargs)

    def put_part(self, sid, track, index, path, sha256, canvas=None):
        super().put_part(sid, track, index, path, sha256, canvas)
        self.sent.append((track, index, delivery.sha256(path), sha256, canvas))


def put(s: delivery.Session, segment: Path) -> None:
    """OBS has written and closed a segment."""
    (s.raw_dir / segment.name).write_bytes(segment.read_bytes())
    os.utime(s.raw_dir / segment.name, (time.time() - 10,) * 2)


def test_session_is_archived_and_delivered(tmp_path, server, segments):
    """With a server that splits (since 2026-12-08), every minute goes up as OBS wrote it, with its freeze spans,
    nothing is encoded here, and the archive holds the minutes joined as a backup."""
    url, data = server
    client = RecordingClient(url, TOKEN)
    d = delivery.Delivery(tmp_path / "raw", client).start()
    s = begin(d, tmp_path / "archive")
    assert s.id.startswith("20") and "_digitalisierung-und-programmierung_" in s.id
    # OBS writes the first two segments; the second is still open, so only the first is processed
    for f in segments[:2]:
        put(s, f)
    s.add_span(1.0, 1.5)
    s.add_private(2.5, 4.0)                          # over the border of the first two minutes
    wait_for(lambda: s.data["segments"] and s.data["segments"][0]["processed"])
    time.sleep(1)
    assert len(s.data["segments"]) == 1 and s.data["mode"] == "canvas"
    assert not s.parts_dir.exists()                  # nothing split on this computer
    wait_for(lambda: s.data["segments"][0]["uploaded"] == ["canvas"])   # uploaded while still recording
    put(s, segments[2])
    d.stop(s, save=True)
    wait_for(lambda: s.data["state"] == "done")
    a = s.data["archive"]
    local = Path(a["session_folder"])                # one folder per recording in the archive
    assert local == tmp_path / "archive" / f"{s.id[:10]} - Schleifen"
    wait_for(lambda: (local / delivery.CONFIRMED).exists())   # the server holds it: the local copy may go in 7 days
    assert sorted(p.name for p in local.iterdir()) == ["canvas.mkv", "confirmed.json", "session.json"]
    assert json.loads((local / delivery.CONFIRMED).read_text(encoding="utf-8"))["server"] == url
    assert abs(split.duration(local / "canvas.mkv") - 9) < 0.5   # as long as the minutes together
    local_meta = json.loads((local / "session.json").read_text(encoding="utf-8"))
    assert local_meta["session_id"] == s.id and local_meta["duration_sec"] == 9 and "tracks" not in local_meta
    assert local_meta["canvas"]["file"] == "canvas.mkv" and local_meta["canvas"]["camera"] is True
    assert local_meta["canvas"]["freeze"] == [[1.0, 1.5], [2.5, 4.0]]
    # every minute went up unchanged, once, with the spans that fall into it
    assert [(t, i) for t, i, *_ in client.sent] == [("canvas", 0), ("canvas", 1), ("canvas", 2)]
    for (_, i, read, declared, layout), f in zip(client.sent, segments):
        assert read == declared == delivery.sha256(f)
        assert layout["screen_size"] == [1920, 1152] and layout["camera"] is True
    first, second, third = (c[4]["freeze"] for c in client.sent)
    d0 = s.data["segments"][0]["duration"]
    assert first == [[1.0, 1.5], [2.5, round(d0, 3)]]
    assert second == [[0.0, round(4.0 - d0, 3)]] and third == []
    folder = data / "sessions" / s.id               # activity.json: the privacy span, for the cut
    assert sorted(p.name for p in folder.iterdir()) == ["activity.json", "camera.mp4", "recording.mp4", "screen.mp4",
                                                        "session.json"]
    meta = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    assert meta["status"] == "unassigned" and meta["duration_sec"] == 9 and meta["course_name"].startswith("Digital")
    assert abs(split.duration(folder / "recording.mp4") - 9) < 0.5
    assert not s.folder.exists()                    # nothing left locally but the archive


def test_discard_deletes_on_the_server(tmp_path, server, segments):
    url, data = server
    d = delivery.Delivery(tmp_path / "raw", ServerClient(url, TOKEN)).start()
    s = begin(d, tmp_path / "archive", camera=False)
    for f in segments[:2]:
        (s.raw_dir / f.name).write_bytes(f.read_bytes())
        os.utime(s.raw_dir / f.name, (time.time() - 10,) * 2)
    wait_for(lambda: s.data["segments"] and s.data["segments"][0]["uploaded"] == ["canvas"])
    assert (data / "incoming" / s.id).exists()
    d.stop(s, save=False)
    wait_for(lambda: s.data["state"] == "done")
    assert not (data / "incoming" / s.id).exists()
    assert not s.folder.exists()
    assert not (tmp_path / "archive").exists()


def test_without_server_only_archives(tmp_path, segments):
    d = delivery.Delivery(tmp_path / "raw").start()
    s = begin(d, tmp_path / "archive", camera=False)
    (s.raw_dir / segments[0].name).write_bytes(segments[0].read_bytes())
    os.utime(s.raw_dir / segments[0].name, (time.time() - 10,) * 2)
    s.add_private(1.0, 2.0)
    s.add_activity(0.0, 1.0, "OUTLOOK.EXE", "Posteingang")
    s.add_activity(1.0, 3.0, "POWERPNT.EXE", "Folien")
    d.stop(s, save=True)
    wait_for(lambda: s.data["state"] == "done")
    local = tmp_path / "archive" / f"{s.id[:10]} - Schleifen"
    assert [p.name for p in (tmp_path / "archive").iterdir()] == [local.name]
    assert sorted(p.name for p in local.iterdir()) == ["activity.json", "recording.mp4", "screen.mp4", "session.json"]
    # never confirmed by a server: the local copy stays
    assert json.loads((local / "session.json").read_text(encoding="utf-8"))["tracks"] == [
        {"file": "screen.mp4", "kind": "screen"}]
    activity = json.loads((local / "activity.json").read_text(encoding="utf-8"))
    assert activity["activity"][0][2] == "OUTLOOK.EXE" and activity["private"] == [[1.0, 2.0]]


def test_privacy_freezes_the_screen(tmp_path, segments):
    """Within a span frozen with the privacy key, the screen track shows one still picture."""
    d = delivery.Delivery(tmp_path / "raw").start()
    s = begin(d, tmp_path / "archive", camera=False)
    (s.raw_dir / segments[0].name).write_bytes(segments[0].read_bytes())
    os.utime(s.raw_dir / segments[0].name, (time.time() - 10,) * 2)
    s.add_private(1.0, 2.5)
    d.stop(s, save=True)
    wait_for(lambda: s.data["state"] == "done")
    screen = Path(s.data["archive"]["screen"])

    def frame(t):
        return subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(screen), "-frames:v", "1",
                               "-f", "rawvideo", "-pix_fmt", "gray", "-s", "64x36", "-"],
                              stdin=subprocess.DEVNULL, capture_output=True).stdout

    assert frame(1.3) == frame(2.2)               # frozen: the test picture moves everywhere else
    assert frame(0.3) != frame(0.6)


def test_stop_right_after_the_last_segment_was_written(tmp_path, segments):
    """The last segment is fresh when the user stops; it must not be left out of the archive."""
    d = delivery.Delivery(tmp_path / "raw").start()
    s = begin(d, tmp_path / "archive", camera=False)
    for f in segments[:2]:
        (s.raw_dir / f.name).write_bytes(f.read_bytes())
        os.utime(s.raw_dir / f.name, (time.time() - 10,) * 2)
    wait_for(lambda: s.data["segments"] and s.data["segments"][0]["processed"])
    last = s.raw_dir / segments[2].name
    last.write_bytes(segments[2].read_bytes())
    wait_for(lambda: len(s.data["segments"]) == 2 and s.data["segments"][1]["processed"])
    os.utime(last)                     # OBS has just closed the last segment when the user stops
    d.stop(s, save=True)
    wait_for(lambda: s.data["state"] == "done")
    assert len(s.data["segments"]) == 3
    assert abs(split.duration(Path(s.data["archive"]["screen"])) - 9) < 0.5
    assert abs(split.duration(Path(s.data["archive"]["session_folder"]) / "recording.mp4") - 9) < 0.5


def test_unreachable_server_keeps_everything_and_resumes(tmp_path, server, segments):
    url, data = server
    d = delivery.Delivery(tmp_path / "raw", ServerClient("http://127.0.0.1:9", TOKEN, timeout=2)).start()
    s = begin(d, tmp_path / "archive", camera=False)
    (s.raw_dir / segments[0].name).write_bytes(segments[0].read_bytes())
    os.utime(s.raw_dir / segments[0].name, (time.time() - 10,) * 2)
    d.stop(s, save=True)
    wait_for(lambda: s.data["state"] == "archived")
    time.sleep(3)
    # which server it is was never known: nothing split, the minutes joined into the archive and kept for later
    assert d.server_error and s.data["mode"] is None and not s.parts_dir.exists()
    assert (s.raw_dir / segments[0].name).exists()
    assert Path(s.data["archive"]["screen"]).name == "canvas.mkv"
    # next start of the app, now with the server reachable
    d2 = delivery.Delivery(tmp_path / "raw", ServerClient(url, TOKEN)).start()
    wait_for(lambda: (data / "sessions" / s.id / "session.json").exists())
    wait_for(lambda: not s.folder.exists())


def test_an_older_server_is_not_compatible(tmp_path, server, segments, monkeypatch):
    """A server from before 2026-12-08 does not list "canvas": the window says it is not compatible, nothing is
    split or sent (Nicolas, 2026-12-09), the recording stays here, and it goes up once the server is updated."""
    url, data = server
    monkeypatch.setattr(delivery, "RECHECK", 1)
    client = RecordingClient(url, TOKEN, about={"name": "flex3", "version": "0.2.3"})
    d = delivery.Delivery(tmp_path / "raw", client).start()
    wait_for(lambda: d.connection() == "incompatible")
    s = begin(d, tmp_path / "archive", camera=False)
    for f in segments[:2]:
        put(s, f)
    d.stop(s, save=True)
    wait_for(lambda: s.data["state"] == "archived")
    time.sleep(3)
    assert s.data["mode"] is None and client.sent == [] and not s.parts_dir.exists()
    assert not (data / "incoming" / s.id).exists()
    assert d.summary(s)["incompatible"] and d.connection() == "incompatible"
    local = Path(s.data["archive"]["session_folder"])
    assert sorted(p.name for p in local.iterdir()) == ["canvas.mkv", "session.json"]
    client._about = None                             # the server has been updated
    wait_for(lambda: s.data["state"] == "done")
    assert d.connection() == "online" and [t for t, *_ in client.sent] == ["canvas", "canvas"]
    assert (data / "sessions" / s.id / "recording.mp4").exists()


def test_upload_resumes_after_a_crash(tmp_path, server, segments):
    """The app ends after the first minute went up: the next start sends the others and completes."""
    url, data = server
    client = RecordingClient(url, TOKEN, fail_after_first=True)
    d = delivery.Delivery(tmp_path / "raw", client).start()
    s = begin(d, tmp_path / "archive", camera=False)
    for f in segments:
        put(s, f)
    d.stop(s, save=True)
    wait_for(lambda: s.data["state"] == "archived" and all(x["processed"] for x in s.data["segments"]))
    wait_for(lambda: d.server_error)
    assert [x["uploaded"] for x in s.data["segments"]] == [["canvas"], [], []]
    again = RecordingClient(url, TOKEN)
    delivery.Delivery(tmp_path / "raw", again).start()
    wait_for(lambda: not s.folder.exists())
    assert [(t, i) for t, i, *_ in again.sent] == [("canvas", 1), ("canvas", 2)]
    folder = data / "sessions" / s.id
    assert abs(split.duration(folder / "recording.mp4") - 9) < 0.5
    local = Path(s.data["archive"]["session_folder"])
    assert abs(split.duration(local / "canvas.mkv") - 9) < 0.5


def test_a_recording_starts_unreleased():
    import datetime as dt
    started = dt.datetime(2026, 11, 17, 10, 0, tzinfo=dt.timezone.utc)
    user = {"user_id": "lecturer1", "user_name": "Lecturer One"}
    meta = delivery.session_metadata("s1", {"name": "DuP", "publication": True}, "", started, {}, user)
    assert meta["consent"] == {"recording": True, "publication": False, "voice_clone": False}
    assert meta["consent_source"] == "register"


def test_the_local_copy_can_go_right_after_the_server_confirmed(tmp_path, server, segments, monkeypatch):
    """With "Nach der Übertragung löschen" (2026-12-09) the archive folder goes to the recycle bin at once."""
    import shutil
    url, data = server
    recycled = []
    monkeypatch.setattr(delivery, "recycle", lambda p: (recycled.append(p), shutil.rmtree(p)))
    d = delivery.Delivery(tmp_path / "raw", ServerClient(url, TOKEN)).start()
    d.delete_after_upload = lambda: True
    s = begin(d, tmp_path / "archive", camera=False)
    put(s, segments[0])
    d.stop(s, save=True)
    wait_for(lambda: s.data["state"] == "done")
    local = tmp_path / "archive" / f"{s.id[:10]} - Schleifen"
    assert recycled == [local] and not local.exists()
    assert d.summary(s)["recycled"] and d.summary(s)["completed"]
    assert (data / "sessions" / s.id / "recording.mp4").exists()     # the server holds it
