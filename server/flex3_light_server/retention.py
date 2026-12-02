"""How long the server keeps recordings (decision of 2026-12-02, for the data-protection procedure
description of the FLEX3 server).

A recording and everything made from it (transcript, subtitles, cut, videos, the zip of a published
recording) is deleted for good twelve months after it was recorded, counted from recorded_at in its
session.json. What a lecturer deleted stays thirty days in the server's trash, so that a wrong click
can be undone, and then goes for good. An upload that never became complete goes twelve months after
its last part arrived. A recording the pipeline is working on right now waits for the next sweep.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import shutil
import threading
from pathlib import Path

logger = logging.getLogger(__name__)
KEEP_DAYS = 365          # twelve months
TRASH_DAYS = 30
SWEEP_EVERY = 3600       # seconds between sweeps


def _recorded(folder: Path) -> dt.datetime:
    """When the recording was made; the time session.json was written if it does not say."""
    meta = folder / "session.json"
    try:
        value = json.loads(meta.read_text(encoding="utf-8")).get("recorded_at") or ""
        when = dt.datetime.fromisoformat(value)
        return when if when.tzinfo else when.astimezone()
    except (OSError, ValueError, TypeError):
        source = meta if meta.exists() else folder
        return dt.datetime.fromtimestamp(source.stat().st_mtime).astimezone()


def _changed(path: Path) -> dt.datetime:
    newest = max([path.stat().st_mtime, *(p.stat().st_mtime for p in path.rglob("*"))])
    return dt.datetime.fromtimestamp(newest).astimezone()


def _remove(path: Path) -> None:
    shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)


def sweep(data_dir: Path, runner, now: dt.datetime | None = None) -> list[str]:
    """Delete what is past its time; returns the names of what went. runner: the pipeline's runner,
    whose forget() is False while it works on a folder and takes the folder off its queue otherwise."""
    data_dir = Path(data_dir)
    now = now or dt.datetime.now().astimezone()
    keep, trash_keep = dt.timedelta(days=KEEP_DAYS), dt.timedelta(days=TRASH_DAYS)
    gone = []
    sessions = data_dir / "sessions"
    for folder in sorted(sessions.iterdir()) if sessions.exists() else []:
        if not folder.is_dir() or now - _recorded(folder) < keep or not runner.forget(folder):
            continue
        _remove(folder)
        (data_dir / "packages" / f"{folder.name}.zip").unlink(missing_ok=True)
        gone.append(f"sessions/{folder.name}")
    trash = data_dir / "trash"
    for item in sorted(trash.iterdir()) if trash.exists() else []:
        # moved there by _discard(); the move keeps the times of the files, so the trash's own clock
        # is the time of the move, which the name carries (<folder>-YYYYmmdd-HHMMSS)
        try:
            moved = dt.datetime.strptime(item.name[-15:], "%Y%m%d-%H%M%S").astimezone()
        except ValueError:
            moved = dt.datetime.fromtimestamp(item.stat().st_mtime).astimezone()
        if now - moved >= trash_keep or now - _recorded(item) >= keep:
            _remove(item)
            gone.append(f"trash/{item.name}")
    incoming = data_dir / "incoming"
    for upload in sorted(incoming.iterdir()) if incoming.exists() else []:
        if upload.is_dir() and now - _changed(upload) >= keep:
            _remove(upload)
            gone.append(f"incoming/{upload.name}")
    for name in gone:
        logger.info("Aufbewahrungsfrist abgelaufen, gelöscht: %s", name)
    return gone


def start(data_dir: Path, runner) -> None:
    """Sweep once an hour, in a thread of its own."""
    def loop():
        while True:
            try:
                sweep(data_dir, runner)
            except Exception:                     # noqa: BLE001 - the next sweep tries again
                logger.exception("retention")
            threading.Event().wait(SWEEP_EVERY)
    threading.Thread(target=loop, daemon=True, name="retention").start()
