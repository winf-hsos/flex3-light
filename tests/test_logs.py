"""The app's logs on their way to the server (app_logs.py, Delivery, since 2026-12-08)."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import app_logs  # noqa: E402
import delivery  # noqa: E402
from server_client import ServerError  # noqa: E402


def test_collect_takes_the_app_log_with_its_rotated_part_and_the_two_newest_obs_runs(tmp_path):
    app = tmp_path / "flex3-light" / "flex3-light.log"
    app.parent.mkdir()
    app.with_suffix(".old.log").write_text("earlier\n", encoding="utf-8")
    app.write_text("started\ncrash\n", encoding="utf-8")
    obs = tmp_path / "obs"
    obs.mkdir()
    for i, name in enumerate(["2026-12-06 10-00-00.txt", "2026-12-07 10-00-00.txt", "2026-12-08 10-00-00.txt"]):
        (obs / name).write_text(f"run {i}\n", encoding="utf-8")
        os.utime(obs / name, (time.time() - 100 + i, time.time() - 100 + i))
    found = dict(app_logs.collect(app, obs))
    assert found["app"].decode().index("earlier") < found["app"].decode().index("crash")
    assert "run 0" not in found["obs"].decode() and found["obs"].decode().rstrip().endswith("run 2")
    assert app_logs.collect(tmp_path / "none.log", tmp_path / "nothing") == []


class Client:
    url = "http://server"

    def __init__(self, fail: int | None = None):
        self.sent, self.fail = [], fail

    def put_log(self, kind, content):
        if self.fail:
            raise ServerError(self.fail, "no")
        self.sent.append((kind, content))

    def health(self):
        pass

    def about(self):
        return {"parts": ["tracks", "canvas"]}


def test_logs_go_once_after_a_start_and_again_after_a_recording(tmp_path):
    c = Client()
    d = delivery.Delivery(tmp_path / "raw", c)
    d.log_source = lambda: [("app", b"a"), ("obs", b"o")]
    assert d._upload() and c.sent == [("app", b"a"), ("obs", b"o")]
    assert not d._upload() and len(c.sent) == 2
    d.logs_due = True                            # what stop() sets
    d._upload()
    assert len(c.sent) == 4


def test_a_failed_log_never_marks_the_server_unreachable(tmp_path):
    """A server from before 2026-12-08 answers 404 and drops the connection while the log is still sent."""
    for failure in (ServerError(404, "Not Found"), ServerError(503, "busy"),
                    ConnectionAbortedError(10053, "connection aborted")):
        c = Client()
        c.put_log = lambda kind, content, failure=failure: (_ for _ in ()).throw(failure)
        d = delivery.Delivery(tmp_path / type(failure).__name__, c)
        d.log_source = lambda: [("app", b"a")]
        d._upload()
        assert d.logs_due is False and d.reachable is True, failure
