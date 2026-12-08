"""The logs FLEX3 Light sends to its server (since 2026-12-08).

When something fails on a lecturer's computer, the reason is in two files there: the app's own
log (%APPDATA%\\flex3-light\\flex3-light.log, written by recorder.py) and OBS's log of its current
run (%APPDATA%\\obs-studio\\logs). Delivery sends both after a start and after each recording, so
an admin reads them on the server's page "Verwaltung" instead of asking for files. Only the end of
each is sent: that is where a failure is, and it keeps the upload small.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_LOG = Path(os.environ.get("APPDATA", "")) / "flex3-light" / "flex3-light.log"
OBS_LOGS = Path(os.environ.get("APPDATA", "")) / "obs-studio" / "logs"
TAIL = 1_000_000            # bytes per log; the server keeps at most two million


def _tail(path: Path, size: int) -> bytes:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            return f.read()
    except OSError:
        return b""


def _joined(paths: list[Path]) -> bytes:
    """The ends of several files, oldest first, each under a line with its name, at most TAIL bytes."""
    parts = [f"===== {p.name} =====\n".encode() + _tail(p, TAIL) for p in paths if p.exists()]
    return b"\n".join(parts)[-TAIL:]


def collect(app_log: Path = APP_LOG, obs_logs: Path = OBS_LOGS) -> list[tuple[str, bytes]]:
    """(kind, content) for each log there is: "app" with the rotated part before it, "obs" with the two
    newest runs, since a crash of the app leaves OBS running and its log then spans the failure."""
    found = []
    app = _joined([app_log.with_suffix(".old.log"), app_log])
    if app:
        found.append(("app", app))
    runs = sorted(obs_logs.glob("*.txt"), key=lambda p: p.stat().st_mtime)[-2:] if obs_logs.exists() else []
    obs = _joined(runs)
    if obs:
        found.append(("obs", obs))
    return found
