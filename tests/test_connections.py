"""The app's one connection to a server (since 2026-12-09; before, a second one to a test server on this computer)."""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import core  # noqa: E402

MAIN, TEST = "https://flex3.example.org", "http://127.0.0.1:8765"


class Vault:
    """The Credential Manager, in memory."""

    def __init__(self):
        self.store = {}

    def get(self, name):
        return self.store.get(name)

    def put(self, name, secret):
        self.store[name] = secret

    def delete(self, name):
        self.store.pop(name, None)


@pytest.fixture
def app(monkeypatch):
    vault, saved = Vault(), []
    monkeypatch.setattr(core, "credentials", vault)
    monkeypatch.setattr(core, "save_settings", lambda s: saved.append(dict(s)))
    devices = iter(range(1, 10))
    monkeypatch.setattr(core.server_api, "register",
                        lambda url, key, name: {"token": f"token-{key}", "device_id": f"device-{next(devices)}"})
    c = core.Core.__new__(core.Core)
    c.settings, c.session = {}, None
    c.about, c._asking_about = {"url": "", "name": "", "version": "", "at": 0.0}, False
    c.delivery = SimpleNamespace(client=None, reachable=None, server_down_until=0.0, wake=threading.Event(),
                                 sending=lambda: False, connection=lambda: "connecting")
    c.profile = SimpleNamespace(status="local", data={"user_name": "N"})
    return SimpleNamespace(core=c, vault=vault, saved=saved)


def test_a_code_connects_and_a_new_one_replaces_it_without_disconnecting(app):
    c = app.core
    assert c.connect_server(f"FLX3-a@{MAIN}/") == ""
    assert app.vault.store == {"server": "token-FLX3-a"} and c.delivery.client.url == MAIN
    assert c.settings == {"server_url": MAIN, "device_id": "device-1"}
    other = "https://flex3-other.example.org"
    assert c.connect_server(f"FLX3-b@{other}") == ""
    assert app.vault.store == {"server": "token-FLX3-b"} and c.delivery.client.url == other
    info = c.server_info()
    assert info["url"] == other and info["device_id"] == "device-2" and "token" not in str(info)
    assert "servers" not in info and "active" not in info


def test_no_change_while_a_recording_is_partly_on_the_server(app):
    c = app.core
    c.connect_server(f"FLX3-a@{MAIN}")
    c.delivery.sending = lambda: True
    assert "zum Teil" in c.connect_server("FLX3-b@https://flex3-other.example.org")
    assert c.settings["server_url"] == MAIN


class Starting:
    """A server that answers only after a few tries."""

    def __init__(self, tries, profile=None):
        self.tries, self.profile = tries, profile

    def health(self):
        self.tries -= 1
        if self.tries > 0:
            raise OSError("connection refused")
        if self.profile is not None:              # the uploader syncs the profile once the server answers
            self.profile.status = "online"


def test_after_connecting_the_window_waits_for_the_server_and_its_profile(app, monkeypatch):
    c = app.core
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    c.delivery.client = Starting(3, c.profile)
    assert c.await_server() == "" and c.profile.status == "online"
    assert c.delivery.wake.is_set() and c.delivery.client.tries == 0


def test_a_server_that_never_answers_ends_the_wait(app, monkeypatch):
    c = app.core
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(core.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    c.delivery.client = Starting(10 ** 6)
    assert "antwortet noch nicht" in c.await_server(timeout=45)
    c.delivery.client = None
    assert c.await_server() == ""                         # nothing to wait for without a server


def test_disconnecting_forgets_the_connection(app):
    c = app.core
    c.connect_server(f"FLX3-a@{MAIN}")
    assert c.disconnect_server() == ""
    assert app.vault.store == {} and "server_url" not in c.settings and c.delivery.client is None


# --- the test server of before 2026-12-09 is forgotten once ------------------------------------------

def test_a_test_server_in_use_gives_way_to_the_server(app):
    app.vault.store = {"server": "main-token", "server-test": "test-token"}
    s = {"server_url": TEST, "device_id": "laptop-test",
         "servers": {"main": {"url": MAIN, "device_id": "laptop"}, "test": {"url": TEST, "device_id": "laptop-test"}}}
    core._forget_test_server(s)
    assert s == {"server_url": MAIN, "device_id": "laptop"}
    assert app.vault.store == {"server": "main-token"} and core.server_client(s).url == MAIN
    core._forget_test_server(s)                           # once only
    assert s == {"server_url": MAIN, "device_id": "laptop"} and app.vault.store == {"server": "main-token"}


def test_the_server_in_use_stays_and_the_test_server_goes(app):
    app.vault.store = {"server": "main-token", "server-test": "test-token"}
    s = {"server_url": MAIN, "device_id": "laptop",
         "servers": {"main": {"url": MAIN, "device_id": "laptop"}, "test": {"url": TEST, "device_id": "laptop-test"}}}
    core._forget_test_server(s)
    assert s == {"server_url": MAIN, "device_id": "laptop"} and app.vault.store == {"server": "main-token"}


def test_only_a_test_server_leaves_the_app_local(app):
    app.vault.store = {"server-test": "test-token"}
    s = {"server_url": TEST, "device_id": "laptop-test", "servers": {"test": {"url": TEST, "device_id": "laptop-test"}}}
    core._forget_test_server(s)
    assert s == {} and app.vault.store == {} and core.server_client(s) is None
    old = {"server_url": TEST, "device_id": "laptop"}         # a connection from before 2026-11-25
    app.vault.store = {"server": "old-token"}
    core._forget_test_server(old)
    assert old == {} and app.vault.store == {}
    untouched = {"server_url": MAIN, "device_id": "laptop"}
    app.saved.clear()
    core._forget_test_server(untouched)
    assert untouched == {"server_url": MAIN, "device_id": "laptop"} and app.saved == []
