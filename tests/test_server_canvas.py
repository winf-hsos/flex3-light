"""Tests for minutes split on the server: the app uploads what OBS wrote, the server makes the tracks."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
from flex3_light_server.app import create_app  # noqa: E402
from flex3_light_server.assemble import duration  # noqa: E402

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SID = "2026-12-08_test-module_1400"
WITH_CAMERA = {"screen_size": [1920, 1140], "camera": True, "freeze": []}


def raw_minute(path: Path, seconds: float = 2) -> Path:
    """Like a minute OBS writes: 3840x1200, 30 fps, AAC 48 kHz, Matroska."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=3840x1200:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(path)], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    return path


@pytest.fixture(scope="module")
def minutes(tmp_path_factory):
    d = tmp_path_factory.mktemp("minutes")
    return [raw_minute(d / f"{i}.mkv") for i in range(2)]


def make(data: Path, start_worker: bool = True) -> TestClient:
    return TestClient(create_app(data, {TOKEN: {"device_id": "flex3-light-test", "user_id": "lecturer1",
                                                 "user_name": "Lecturer One"}}, start_worker=start_worker))


def put(client, index, path, layout=WITH_CAMERA, sid=SID):
    data = path.read_bytes()
    headers = {**AUTH, "X-Content-SHA256": hashlib.sha256(data).hexdigest()}
    if layout is not None:
        headers["X-Canvas"] = json.dumps(layout)
    return client.put(f"/sessions/{sid}/parts/canvas/{index}", content=data, headers=headers)


def session_json(sid=SID):
    return {"session_id": sid, "status": "unassigned", "course_name": "Test", "recorded_at": "2026-12-08T14:00:00+01:00",
            "duration_sec": 4, "language": "de",
            "consent": {"recording": True, "publication": False, "voice_clone": False},
            "consent_source": "restricted_on_device", "software_version": "0.3.0"}


def complete(client, n, sid=SID):
    return client.post(f"/sessions/{sid}/complete", headers=AUTH,
                       json={"session": session_json(sid), "parts": {"canvas": n}})


def wait(client, sid=SID, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        st = client.get(f"/sessions/{sid}", headers=AUTH).json()
        if st["state"] != "assembling":
            return st
        time.sleep(0.3)
    raise TimeoutError


def size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", str(path)], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         check=True).stdout
    w, h = out.strip().split(",")
    return int(w), int(h)


def test_minutes_with_a_camera_become_the_three_tracks(tmp_path, minutes):
    client = make(tmp_path)
    client.put(f"/sessions/{SID}", headers=AUTH)
    for i, m in enumerate(minutes):
        assert put(client, i, m).status_code == 200
    assert client.get(f"/sessions/{SID}", headers=AUTH).json()["parts"]["canvas"] == [0, 1]
    assert complete(client, 2).status_code == 202
    assert wait(client)["state"] == "complete"
    folder = tmp_path / "sessions" / SID
    assert sorted(p.name for p in folder.iterdir()) == ["camera.mp4", "recording.mp4", "screen.mp4", "session.json"]
    meta = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    assert meta["tracks"] == [{"file": "screen.mp4", "kind": "screen"}, {"file": "camera.mp4", "kind": "camera"}]
    assert meta["instructor_id"] == "lecturer1"
    assert size(folder / "screen.mp4") == (1920, 1140)       # the screen image the app named, not the field
    assert size(folder / "camera.mp4") == (1920, 1080)
    assert size(folder / "recording.mp4") == (1920, 1080)
    assert abs(duration(folder / "recording.mp4") - 4) < 0.5
    assert not (tmp_path / "incoming" / SID).exists()          # the minutes are gone with the session


def test_without_a_camera_there_is_no_camera_track(tmp_path, minutes):
    client = make(tmp_path)
    client.put(f"/sessions/{SID}", headers=AUTH)
    put(client, 0, minutes[0], {"screen_size": [1920, 1200], "camera": False})
    complete(client, 1)
    assert wait(client)["state"] == "complete"
    folder = tmp_path / "sessions" / SID
    assert not (folder / "camera.mp4").exists()
    meta = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    assert meta["tracks"] == [{"file": "screen.mp4", "kind": "screen"}]


def test_each_minute_is_frozen_where_the_app_says(tmp_path, minutes):
    client = make(tmp_path)
    calls = []
    import flex3_light_server.canvas as canvas
    real = canvas.split.split_recording
    client.app.state.splitter.split_fn = lambda src, *a, **kw: calls.append((src.stem, kw["freeze"])) or real(src, *a, **kw)
    client.put(f"/sessions/{SID}", headers=AUTH)
    put(client, 0, minutes[0], {**WITH_CAMERA, "freeze": [[1.5, 2.0]]})
    put(client, 1, minutes[1], {**WITH_CAMERA, "freeze": [[0, 0.4], [1, 1.2]]})
    complete(client, 2)
    assert wait(client)["state"] == "complete"
    assert sorted(calls) == [("0000", [(1.5, 2.0)]), ("0001", [(0.0, 0.4), (1.0, 1.2)])]


@pytest.mark.parametrize("layout", [None, {"camera": True}, {"screen_size": [4000, 1200], "camera": True},
                                    {"screen_size": [1920, 1200], "camera": "yes"},
                                    {"screen_size": [1920, 1200], "camera": True, "freeze": [[2, 1]]},
                                    {"screen_size": [1920, 1200], "camera": True, "freeze": [[0, 1]] * 201}])
def test_a_minute_without_a_valid_layout_is_refused(tmp_path, minutes, layout):
    client = make(tmp_path, start_worker=False)
    client.put(f"/sessions/{SID}", headers=AUTH)
    assert put(client, 0, minutes[0], layout).status_code == 400
    assert client.get(f"/sessions/{SID}", headers=AUTH).json()["parts"]["canvas"] == []


def test_a_missing_minute_is_named(tmp_path, minutes):
    client = make(tmp_path, start_worker=False)
    client.put(f"/sessions/{SID}", headers=AUTH)
    put(client, 1, minutes[1])
    r = complete(client, 2)
    assert r.status_code == 409 and r.json()["detail"] == {"missing": {"canvas": [0]}}


def test_a_damaged_minute_fails_the_session_and_says_which(tmp_path, minutes):
    client = make(tmp_path)
    client.put(f"/sessions/{SID}", headers=AUTH)
    put(client, 0, minutes[0])
    bad = tmp_path / "bad.mkv"
    bad.write_bytes(b"not a video" * 100)
    put(client, 1, bad)
    complete(client, 2)
    st = wait(client)
    assert st["state"] == "open" and "Minute 2" in st["error"]
    # sent again intact, it is split and the session completes
    put(client, 1, minutes[1])
    complete(client, 2)
    assert wait(client)["state"] == "complete"


def test_a_restart_goes_on_where_the_server_stopped(tmp_path, minutes):
    first = make(tmp_path, start_worker=False)
    first.put(f"/sessions/{SID}", headers=AUTH)
    for i, m in enumerate(minutes):
        put(first, i, m)
    assert first.app.state.splitter.step()                     # one minute split, then the server stops
    state = tmp_path / "incoming" / SID / "state.json"
    who = {"device_id": "flex3-light-test", "user_id": "lecturer1", "user_name": "Lecturer One"}
    state.write_text(json.dumps({"device_id": "flex3-light-test", "state": "assembling", "completion": {
        "session": session_json(), "parts": {"canvas": 2}, "who": who, "activity": None}}), encoding="utf-8")
    calls = []
    import flex3_light_server.canvas as canvas
    real = canvas.split.split_recording
    canvas.split.split_recording = lambda src, *a, **kw: calls.append(src.stem) or real(src, *a, **kw)
    try:
        second = make(tmp_path)
        assert wait(second)["state"] == "complete"
    finally:
        canvas.split.split_recording = real
    assert calls == ["0001"]                                    # the first minute was not split again
    assert (tmp_path / "sessions" / SID / "camera.mp4").exists()


def test_status_offers_canvas_and_counts_the_minutes_waiting(tmp_path, minutes):
    client = make(tmp_path, start_worker=False)
    s = client.get("/status").json()
    assert s["parts"] == ["tracks", "canvas"] and s["splitting"] == 0 and s["busy"] is False
    client.put(f"/sessions/{SID}", headers=AUTH)
    put(client, 0, minutes[0])
    s = client.get("/status").json()
    assert s["splitting"] == 1 and s["busy"] is True and SID not in str(s)
