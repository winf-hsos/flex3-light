"""The page "Verwaltung" on the server (2026-12-08): lecturers, connection codes and devices in the
browser, for lecturers marked as admin, signed in with the page session of "Meine Aufnahmen"."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
from flex3_light_server import admin as admin_cli  # noqa: E402
from flex3_light_server.accounts import Accounts, split_code  # noqa: E402
from flex3_light_server.app import create_app  # noqa: E402

URL = "https://flex3.example.org"


def device(accounts: Accounts, name: str, computer: str = "LAPTOP") -> tuple[dict, str]:
    user = accounts.find_user(name) or accounts.add_user(name)
    token, _ = accounts.register(accounts.invite(user["id"]), computer)
    return user, token


def page(client: TestClient, token: str) -> dict:
    """The header of a page session, opened with a ticket as the app does."""
    ticket = client.post("/library/ticket", headers={"Authorization": f"Bearer {token}"}).json()["ticket"]
    session = client.post("/library/session", json={"ticket": ticket}).json()["session"]
    return {"Authorization": f"Bearer {session}"}


def setup(tmp_path):
    data = tmp_path / "server"
    accounts = Accounts(data / "accounts.sqlite")
    boss, boss_token = device(accounts, "Nicolas Meseth")
    accounts.set_admin(boss["id"])
    other, other_token = device(accounts, "Erika Muster")
    client = TestClient(create_app(data, accounts=accounts, start_worker=False, name="flex3", url=URL))
    return data, accounts, client, page(client, boss_token), page(client, other_token), boss, other


def test_only_admins_see_the_page_and_its_data(tmp_path):
    _, _, client, boss, other, _, _ = setup(tmp_path)
    assert client.post("/library/whoami", headers=boss).json() == {"user_name": "Nicolas Meseth", "admin": True}
    assert client.post("/library/whoami", headers=other).json()["admin"] is False
    assert "Verwaltung" in client.get("/library/admin/").text
    assert client.post("/library/admin/api/overview", headers=other).status_code == 403
    assert client.post("/library/admin/api/overview").status_code == 401
    o = client.post("/library/admin/api/overview", headers=boss).json()
    assert o["server"] == "flex3" and o["url"] == URL
    assert [(p["name"], p["admin"], len(p["devices"])) for p in o["people"]] == [
        ("Erika Muster", False, 1), ("Nicolas Meseth", True, 1)]
    assert "token_hash" not in json.dumps(o)


def test_a_new_person_gets_a_code_that_connects_a_device(tmp_path):
    _, accounts, client, boss, _, _, _ = setup(tmp_path)
    r = client.post("/library/admin/api/add_person", json=["Max Beispiel"], headers=boss).json()
    key, url = split_code(r["code"])
    assert url == URL and r["person"]["name"] == "Max Beispiel" and r["until"]
    token, who = accounts.register(key, "MAX-PC")
    assert who["user_name"] == "Max Beispiel" and accounts.identity(token)
    again = client.post("/library/admin/api/add_person", json=["max beispiel"], headers=boss)
    assert again.status_code == 422 and "gibt es schon" in again.json()["detail"]


def test_a_new_code_for_someone_and_the_open_codes_are_counted(tmp_path):
    _, _, client, boss, _, _, other = setup(tmp_path)
    code = client.post("/library/admin/api/new_code", json=[other["id"]], headers=boss).json()["code"]
    assert code.endswith("@" + URL)
    people = client.post("/library/admin/api/overview", headers=boss).json()["people"]
    assert next(p for p in people if p["id"] == other["id"])["invites"]["count"] == 1
    assert client.post("/library/admin/api/new_code", json=["nobody"], headers=boss).status_code == 422


def test_a_revoked_device_stops_working(tmp_path):
    _, accounts, client, boss, other_page, _, other = setup(tmp_path)
    dev = accounts.devices(other["id"])[0]["id"]
    assert client.post("/library/admin/api/revoke_device", json=[dev], headers=boss).json() == {"revoked": dev}
    assert accounts.devices(other["id"])[0]["revoked"]
    assert client.post("/library/admin/api/revoke_device", json=[dev], headers=boss).status_code == 422
    assert client.post("/library/admin/api/nothing", headers=boss).status_code == 404


def test_the_right_is_looked_up_on_every_request(tmp_path):
    _, accounts, client, boss, _, me, _ = setup(tmp_path)
    accounts.set_admin(me["id"], False)
    assert client.post("/library/admin/api/overview", headers=boss).status_code == 403


def test_make_admin_on_the_command_line_and_an_old_database_gains_the_column(tmp_path, capsys):
    data = tmp_path / "server"
    data.mkdir()
    import sqlite3
    old = sqlite3.connect(data / "accounts.sqlite")
    old.execute("CREATE TABLE users (id TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL)")
    old.execute("INSERT INTO users VALUES ('u1', 'Nicolas Meseth', '2026-12-02T15:49:00+00:00')")
    old.commit()
    old.close()
    assert admin_cli.main(["--data", str(data), "make-admin", "Nicolas Meseth"]) == 0
    assert Accounts(data / "accounts.sqlite").is_admin("u1")
    admin_cli.main(["--data", str(data), "users"])
    assert "(Verwaltung)" in capsys.readouterr().out
    admin_cli.main(["--data", str(data), "make-admin", "u1", "--remove"])
    assert not Accounts(data / "accounts.sqlite").is_admin("u1")


def test_an_admin_watches_the_recordings_of_others_and_nobody_else_does(tmp_path):
    from pipeline import files
    data, _, client, boss, other_page, _, other = setup(tmp_path)
    sid = "2026-12-08_statistics_0900"
    folder = data / "sessions" / sid
    folder.mkdir(parents=True)
    files.write_json(folder / "session.json", {"session_id": sid, "course_name": "Statistik", "topic": "Regression",
                                               "instructor_id": other["id"], "recorded_at": "2026-12-08T09:00:00+01:00",
                                               "duration_sec": 5400, "language": "de", "tracks": []})
    (folder / "edited.mp4").write_bytes(b"video")
    (folder / "edited.de.vtt").write_text("WEBVTT\n", encoding="utf-8")
    (folder / "transcript.json").write_text("{}", encoding="utf-8")

    r = client.post("/library/admin/api/recordings", json=[other["id"]], headers=boss).json()
    assert r["person"]["name"] == "Erika Muster"
    assert [(x["id"], x["title"], x["media"]) for x in r["recordings"]] == [(sid, "Regression", ["edited.de.vtt", "edited.mp4"])]
    session = boss["Authorization"].removeprefix("Bearer ")
    assert client.get(f"/library/admin/media/{other['id']}/{sid}/edited.mp4?s={session}").content == b"video"
    assert client.get(f"/library/admin/media/{other['id']}/{sid}/transcript.json?s={session}").status_code == 404
    assert client.post("/library/admin/api/recordings", json=["nobody"], headers=boss).status_code == 422

    theirs = other_page["Authorization"].removeprefix("Bearer ")
    assert client.post("/library/admin/api/recordings", json=[other["id"]], headers=other_page).status_code == 403
    assert client.get(f"/library/admin/media/{other['id']}/{sid}/edited.mp4?s={theirs}").status_code == 403
    assert client.get(f"/library/admin/media/{other['id']}/{sid}/edited.mp4").status_code == 401


def test_devices_send_their_logs_and_admins_read_them(tmp_path):
    from flex3_light_server import app as server_app
    data, accounts, client, boss, other_page, _, other = setup(tmp_path)
    token = accounts.register(accounts.invite(other["id"]), "SECOND")[0]
    dev = accounts.identity(token)["device_id"]
    auth = {"Authorization": f"Bearer {token}"}
    assert client.put("/devices/log/app", content=b"started\nboom", headers=auth).json() == {"stored": 12}
    assert client.put("/devices/log/obs", content=b"x" * (server_app.LOG_MAX + 5), headers=auth).json()["stored"] == server_app.LOG_MAX
    assert client.put("/devices/log/other", content=b"x", headers=auth).status_code == 404
    assert client.put("/devices/log/app", content=b"x").status_code == 401

    people = client.post("/library/admin/api/overview", headers=boss).json()["people"]
    device = next(d for p in people for d in p["devices"] if d["id"] == dev)
    assert sorted(device["logs"]) == ["app", "obs"] and device["logs"]["app"]["size"] == 12
    session = boss["Authorization"].removeprefix("Bearer ")
    assert client.get(f"/library/admin/log/{dev}/app?s={session}").text == "started\nboom"
    assert client.get(f"/library/admin/log/{dev}/app", headers=other_page).status_code == 403
    assert client.get(f"/library/admin/log/../app?s={session}").status_code == 404
    first_device = accounts.devices(other["id"])[0]["id"]
    assert client.get(f"/library/admin/log/{first_device}/app?s={session}").status_code == 404
