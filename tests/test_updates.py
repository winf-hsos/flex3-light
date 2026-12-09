"""The update check and the one-click update (updates.py), without GitHub and without a built program."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

import updates


def release(tag: str, asset: str | None = "auto", draft: bool = False, prerelease: bool = True, **extra) -> dict:
    name = f"FLEX3-Light-{tag.lstrip('v')}.zip" if asset == "auto" else asset
    assets = [{"name": name, "browser_download_url": f"https://example.org/{name}", "size": 10, **extra}] if name else []
    return {"tag_name": tag, "name": f"FLEX3 Light {tag}", "body": "Neu", "html_url": f"https://example.org/{tag}",
            "published_at": "2026-12-11T10:00:00Z", "draft": draft, "prerelease": prerelease, "assets": assets}


def test_latest_takes_the_highest_version_with_a_zip_and_skips_drafts():
    found = updates.latest([release("v0.2.0"), release("v0.10.0", draft=True), release("v0.3.0"),
                            release("v0.9.0", asset=None), release("v1.0.0", asset="something-else.zip")])
    assert found.version == "0.3.0" and found.asset == "FLEX3-Light-0.3.0.zip" and found.prerelease


def test_check_says_newer_only_for_a_higher_version():
    assert updates.check("0.2.0", lambda: [release("v0.3.0")])["newer"]
    assert not updates.check("0.3.0", lambda: [release("v0.3.0")])["newer"]
    assert not updates.check("0.10.0", lambda: [release("v0.9.0")])["newer"]


def test_check_offline_is_no_error_for_the_app():
    def offline():
        raise OSError("no network")
    result = updates.check("0.2.0", offline)
    assert result["error"] == "offline" and not result["newer"] and result["latest"] is None


class Response(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_checks_size_and_digest(tmp_path):
    payload = b"0123456789"
    good = {"asset": "FLEX3-Light-0.3.0.zip", "asset_url": "https://example.org/x", "size": 10,
            "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}
    path = updates.fetch(good, opener=lambda *a, **k: Response(payload), folder=tmp_path)
    assert path.read_bytes() == payload
    with pytest.raises(updates.UpdateError):
        updates.fetch({**good, "digest": "sha256:" + "0" * 64}, opener=lambda *a, **k: Response(payload), folder=tmp_path / "b")
    with pytest.raises(updates.UpdateError):
        updates.fetch({**good, "size": 11}, opener=lambda *a, **k: Response(payload), folder=tmp_path / "c")
    assert not list((tmp_path / "b").glob("*")) and not list((tmp_path / "c").glob("*"))


def make_zip(path: Path, version: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{updates.NAME}/{updates.EXE}", f"exe {version}")
        archive.writestr(f"{updates.NAME}/_internal/lib.txt", f"lib {version}")
    return path


def test_stage_unpacks_next_to_the_program(tmp_path):
    program = tmp_path / updates.NAME
    program.mkdir()
    staged = updates.stage(make_zip(tmp_path / "new.zip", "0.3.0"), program)
    assert staged == tmp_path / f"{updates.NAME}.neu"
    assert (staged / updates.EXE).read_text() == "exe 0.3.0" and (staged / "_internal" / "lib.txt").exists()
    assert not (tmp_path / f"{updates.NAME}.neu-entpacken").exists()


def test_stage_refuses_a_zip_without_the_program(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("other.txt", "x")
    with pytest.raises(updates.UpdateError):
        updates.stage(bad, tmp_path / updates.NAME)
    assert not (tmp_path / f"{updates.NAME}.neu").exists()


def old_program(tmp_path: Path) -> Path:
    program = tmp_path / updates.NAME
    (program / "_internal").mkdir(parents=True)
    (program / updates.EXE).write_text("exe 0.2.0")
    (program / "_internal" / "old.txt").write_text("old")
    return program


def test_finish_replaces_the_contents_and_starts_the_new_program(tmp_path):
    program = old_program(tmp_path)
    staged = updates.stage(make_zip(tmp_path / "new.zip", "0.3.0"), program)
    started = []
    report = updates.finish(program, after=0, previous="0.2.0", me=staged, start=started.append,
                            folder=tmp_path / "home", wait=1)
    assert report["ok"], report
    assert (program / updates.EXE).read_text() == "exe 0.3.0"
    assert not (program / "_internal" / "old.txt").exists()
    assert not (tmp_path / f"{updates.NAME}.alt").exists()
    assert started == [program / updates.EXE]
    assert updates.take_report(tmp_path / "home")["ok"] and updates.take_report(tmp_path / "home") is None


def test_finish_puts_the_old_version_back_when_copying_fails(tmp_path, monkeypatch):
    program = old_program(tmp_path)
    staged = updates.stage(make_zip(tmp_path / "new.zip", "0.3.0"), program)

    def broken_copy(src, dst, dirs_exist_ok=False):
        (Path(dst) / "half.txt").write_text("half")
        raise OSError("disk full")
    monkeypatch.setattr(updates.shutil, "copytree", broken_copy)
    started = []
    report = updates.finish(program, after=0, previous="0.2.0", me=staged, start=started.append,
                            folder=tmp_path / "home", wait=1)
    assert not report["ok"] and "disk full" in report["error"]
    assert (program / updates.EXE).read_text() == "exe 0.2.0" and (program / "_internal" / "old.txt").exists()
    assert not (program / "half.txt").exists() and not (tmp_path / f"{updates.NAME}.alt").exists()
    assert started == [program / updates.EXE]       # the old one, put back, starts again


def test_finish_goes_around_an_old_folder_a_program_still_holds(tmp_path, monkeypatch):
    # 2026-12-08: OBS, started by the old FLEX3 Light, held msvcp140.dll in the `.alt` of the update before, so the
    # next update could neither remove it nor, afterwards, put the old version back.
    program = old_program(tmp_path)
    held = tmp_path / f"{updates.NAME}.alt"
    (held / "_internal").mkdir(parents=True)
    (held / "_internal" / "msvcp140.dll").write_text("held")
    staged = updates.stage(make_zip(tmp_path / "new.zip", "0.3.0"), program)
    real_rmtree = updates.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path) == held:
            if kwargs.get("ignore_errors"):
                return
            raise PermissionError(5, "Zugriff verweigert", str(held / "_internal" / "msvcp140.dll"))
        return real_rmtree(path, *args, **kwargs)
    monkeypatch.setattr(updates.shutil, "rmtree", rmtree)
    monkeypatch.setattr(updates.time, "sleep", lambda s: None)
    started = []
    report = updates.finish(program, after=0, previous="0.2.0", me=staged, start=started.append,
                            folder=tmp_path / "home", wait=1)
    assert report["ok"], report
    assert (program / updates.EXE).read_text() == "exe 0.3.0"
    assert (held / "_internal" / "msvcp140.dll").exists()             # left for clean_up
    assert not (tmp_path / f"{updates.NAME}.alt2").exists()           # this update's old folder is gone
    assert started == [program / updates.EXE]

    monkeypatch.setattr(updates.shutil, "rmtree", real_rmtree)         # OBS has ended meanwhile
    (tmp_path / f"{updates.NAME}.alt3").mkdir()
    (tmp_path / f"{updates.NAME}.alternative").mkdir()                 # not ours
    updates.clean_up(program, tries=1)
    assert not held.exists() and not (tmp_path / f"{updates.NAME}.alt3").exists()
    assert (tmp_path / f"{updates.NAME}.alternative").exists() and (program / updates.EXE).exists()


def test_obs_starts_without_the_dll_folder_of_the_built_app(monkeypatch):
    obs_remote = pytest.importorskip("obs_remote")
    calls = []

    class Kernel32:
        def SetDllDirectoryW(self, path):
            calls.append(path)
    monkeypatch.setattr(obs_remote.ctypes, "windll", type("W", (), {"kernel32": Kernel32()})(), raising=False)
    with obs_remote._plain_dll_search():
        calls.append("start")
    assert calls == ["start"]                                          # from source nothing changes
    monkeypatch.setattr(obs_remote.sys, "frozen", True, raising=False)
    monkeypatch.setattr(obs_remote.sys, "_MEIPASS", r"C:\FLEX3 Light\_internal", raising=False)
    calls.clear()
    with obs_remote._plain_dll_search():
        calls.append("start")
    assert calls == [None, "start", r"C:\FLEX3 Light\_internal"]


def test_install_hands_over_with_the_arguments_command_reads(tmp_path, monkeypatch):
    """The old program starts the new one with --finish-update; the new one must read exactly that."""
    program = old_program(tmp_path)

    def selftest(args, **kwargs):
        assert args[1] == "--selftest"
        (Path(args[2]) / "selftest.txt").write_text("ok flex3-light 0.3.0", encoding="utf-8")
    started = []
    updates.install(make_zip(tmp_path / "new.zip", "0.3.0"), program, current="0.2.0", pid=4242,
                    run=selftest, start=lambda args, **kwargs: started.append(args))
    [args] = started
    assert args[0] == str(tmp_path / f"{updates.NAME}.neu" / updates.EXE)
    received = []
    monkeypatch.setattr(updates, "finish", lambda *a: received.append(a))
    assert updates.command(["FLEX3 Light.exe", *args[1:]]) == 0
    assert received == [(program, 4242, "0.2.0")]


def test_install_keeps_the_old_program_when_the_selftest_fails(tmp_path):
    program = old_program(tmp_path)

    def failing(args, **kwargs):
        (Path(args[2]) / "selftest.txt").write_text("failed\nTraceback", encoding="utf-8")
    with pytest.raises(updates.UpdateError):
        updates.install(make_zip(tmp_path / "new.zip", "0.3.0"), program, run=failing, start=lambda *a, **k: None)
    assert not (tmp_path / f"{updates.NAME}.neu").exists()
    assert (program / updates.EXE).read_text() == "exe 0.2.0"


def test_command_ignores_other_arguments():
    assert updates.command(["FLEX3 Light.exe"]) is None
    assert updates.command(["FLEX3 Light.exe", "--finish-update", "x"]) is None


def test_steps_for_updating_by_hand(tmp_path):
    rel = {"version": "0.3.0", "url": "https://example.org/v0.3.0"}
    text = updates.steps(rel, tmp_path / "FLEX3-Light-0.3.0.zip")
    assert "FLEX3-Light-0.3.0.zip" in text and "Alle extrahieren" in text and "%APPDATA%\\flex3-light" in text


def test_updater_checks_at_start_only_when_switched_on_and_the_last_check_is_old(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEX3_LIGHT_HOME", str(tmp_path))
    calls = []
    monkeypatch.setattr(updates, "check", lambda: calls.append(1) or {"current": updates.__version__, "newer": False,
                                                                     "latest": None, "error": None, "checked": 1e12})
    settings, saved = {}, []
    on = {"value": False}
    u = updates.Updater(settings, lambda: saved.append(1), lambda: "", lambda: None, lambda: on["value"])
    u.start_check()
    assert calls == []
    on["value"] = True
    u.start_check()
    for thread in __import__("threading").enumerate():
        if thread.name == "update-check":
            thread.join(5)
    assert calls == [1] and settings["update_last"]["checked"] == 1e12 and saved
    u.start_check()                                  # checked just now (in the future even): not again
    assert calls == [1]


def test_updater_refuses_while_recording(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEX3_LIGHT_HOME", str(tmp_path))
    monkeypatch.setattr(updates, "program_folder", lambda: tmp_path / updates.NAME)
    rel = updates.latest([release("v9.0.0")]).to_dict()
    settings = {"update_last": {"current": updates.__version__, "newer": True, "latest": rel, "error": None, "checked": 0}}
    u = updates.Updater(settings, lambda: None, lambda: "Während einer Aufnahme wird nicht aktualisiert.",
                        lambda: None, lambda: True)
    assert "Aufnahme" in u.start_update()
    assert u.state()["phase"] == ""


def test_report_survives_as_json(tmp_path):
    updates.write_report({"from": "0.2.0", "to": "0.3.0", "ok": True, "error": ""}, tmp_path)
    assert json.loads((tmp_path / updates.REPORT).read_text(encoding="utf-8"))["to"] == "0.3.0"
