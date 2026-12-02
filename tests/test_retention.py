"""The server deletes recordings twelve months after they were made and empties its trash after thirty days."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
from flex3_light_server import retention  # noqa: E402

NOW = dt.datetime(2027, 12, 2, 12, 0).astimezone()


class Runner:
    def __init__(self, busy=()):
        self.busy, self.forgotten = {str(b) for b in busy}, []

    def forget(self, folder):
        if str(folder) in self.busy:
            return False
        self.forgotten.append(Path(folder).name)
        return True


def recording(data: Path, name: str, recorded_at: str | None, where: str = "sessions") -> Path:
    folder = data / where / name
    folder.mkdir(parents=True)
    (folder / "session.json").write_text(json.dumps({"recorded_at": recorded_at} if recorded_at else {}), encoding="utf-8")
    (folder / "recording.mp4").write_bytes(b"video")
    return folder


def ago(days: float) -> float:
    return (NOW - dt.timedelta(days=days)).timestamp()


def test_a_recording_goes_twelve_months_after_it_was_made_with_its_package(tmp_path):
    old = recording(tmp_path, "2026-11-30_old", "2026-11-30T10:00:00+01:00")
    young = recording(tmp_path, "2027-01-10_young", "2027-01-10T10:00:00+01:00")
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages" / "2026-11-30_old.zip").write_bytes(b"zip")
    runner = Runner()
    assert retention.sweep(tmp_path, runner, NOW) == ["sessions/2026-11-30_old"]
    assert not old.exists() and young.exists() and not (tmp_path / "packages" / "2026-11-30_old.zip").exists()
    assert runner.forgotten == ["2026-11-30_old"]


def test_a_recording_the_pipeline_works_on_waits_for_the_next_sweep(tmp_path):
    old = recording(tmp_path, "2026-11-30_old", "2026-11-30T10:00:00+01:00")
    assert retention.sweep(tmp_path, Runner(busy=[old]), NOW) == []
    assert old.exists()


def test_without_a_date_the_time_session_json_was_written_counts(tmp_path):
    folder = recording(tmp_path, "undated", None)
    os.utime(folder / "session.json", (ago(400), ago(400)))
    assert retention.sweep(tmp_path, Runner(), NOW) == ["sessions/undated"]


def test_the_trash_keeps_a_deleted_recording_thirty_days(tmp_path):
    moved_long_ago = (NOW - dt.timedelta(days=31)).strftime("%Y%m%d-%H%M%S")
    moved_lately = (NOW - dt.timedelta(days=5)).strftime("%Y%m%d-%H%M%S")
    recording(tmp_path, f"2027-10-01_a-{moved_long_ago}", "2027-10-01T10:00:00+02:00", "trash")
    kept = recording(tmp_path, f"2027-10-02_b-{moved_lately}", "2027-10-02T10:00:00+02:00", "trash")
    assert retention.sweep(tmp_path, Runner(), NOW) == [f"trash/2027-10-01_a-{moved_long_ago}"]
    assert kept.exists()


def test_an_upload_that_never_completed_goes_twelve_months_after_its_last_part(tmp_path):
    stale = tmp_path / "incoming" / "stale"
    (stale / "parts" / "screen").mkdir(parents=True)
    (stale / "parts" / "screen" / "0.mp4").write_bytes(b"part")
    for p in [stale, *stale.rglob("*")]:
        os.utime(p, (ago(370), ago(370)))
    fresh = tmp_path / "incoming" / "fresh"
    fresh.mkdir()
    (fresh / "state.json").write_text("{}", encoding="utf-8")
    for p in (fresh, fresh / "state.json"):
        os.utime(p, (ago(10), ago(10)))
    assert retention.sweep(tmp_path, Runner(), NOW) == ["incoming/stale"]
    assert fresh.exists()
