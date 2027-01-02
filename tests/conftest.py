"""A portal with an admin and a member, and browsers to use it with."""

import re
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient

from band_portal import accounts, passwords
from band_portal.config import Config, make_config
from band_portal.db import connect, migrate
from band_portal.jobs import Jobs
from band_portal.web import create_app
from tests.authenticator import Authenticator

ORIGIN = "https://band.test"
PASSWORD = "purple otter climbs slowly"


class Browser(TestClient):
    """A browser: keeps cookies, and says which site its forms come from."""

    def __init__(self, app: FastAPI, address: str = "203.0.113.1") -> None:
        super().__init__(
            app,
            base_url=ORIGIN,
            headers={"origin": ORIGIN},
            follow_redirects=False,
            client=(address, 50000),
        )

    def join(self, token: str, username: str = "", password: str = PASSWORD):
        return self.post(
            f"/link/{token}",
            data={
                "username": username,
                "password": password,
                "band_name": "The Tides",  # only the first link asks for it
            },
        )

    def log_in(self, username: str, password: str = PASSWORD):
        return self.post("/login", data={"username": username, "password": password})

    def add_passkey(
        self, passkey: Authenticator | None = None, label: str = ""
    ) -> Authenticator:
        passkey = passkey or Authenticator(ORIGIN, "band.test")
        options = self.post("/passkeys/add/options").json()
        reply = self.finish_passkey(passkey, options, label)
        assert reply.status_code == 200, reply.text
        return passkey

    def finish_passkey(self, passkey: Authenticator, options: dict, label: str = ""):
        answer = {"credential": passkey.create(options), "label": label}
        return self.post("/passkeys/add", json=answer)

    def passkey_log_in(self, passkey: Authenticator):
        options = self.post("/passkeys/login/options").json()
        return self.post("/passkeys/login", json=passkey.get(options))

    def is_signed_in(self) -> bool:
        return self.get("/account").status_code == 200


def link_in(html: str) -> str:
    """Find the one-time link shown on a page."""
    match = re.search(rf"{ORIGIN}/link/([\w-]+)", html)
    assert match
    return match[1]


def forget_setlists(db: sqlite3.Connection) -> None:
    """Take the database back to before it had gigs and setlists."""
    for table in (
        "divider_submissions",
        "setlist_submissions",
        "gig_submissions",
        "setlist_entries",
        "setlists",
        "gigs",
    ):
        db.execute(f"DROP TABLE {table}")


@pytest.fixture(autouse=True)
def fast_hashing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hash cheaply. The real settings are checked in test_passwords."""
    monkeypatch.setattr(passwords, "_hasher", PasswordHasher(1, 8, 1))
    passwords._decoy.cache_clear()


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return make_config(ORIGIN, tmp_path)


@pytest.fixture
def app(config: Config) -> FastAPI:
    migrate(config.database)
    app = create_app(config)
    app.state.jobs = Jobs(config)  # not running, unless a test starts the app
    return app


@pytest.fixture
def db(app: FastAPI, config: Config) -> Iterator[sqlite3.Connection]:
    connection = connect(config.database)
    yield connection
    connection.close()


@pytest.fixture
def browser(app: FastAPI) -> Callable[..., Browser]:
    """Open a new browser with no cookies."""
    return lambda address="203.0.113.1": Browser(app, address)


@pytest.fixture
def admin(browser: Callable[..., Browser], db: sqlite3.Connection) -> Browser:
    """Browser of `anna`, the first admin, who has a passkey."""
    token = accounts.new_setup_link(db)
    assert token
    anna = browser()
    assert anna.join(token, "anna").status_code == 303
    anna.add_passkey()
    return anna


@pytest.fixture
def member(browser: Callable[..., Browser], admin: Browser) -> Browser:
    """Browser of `marco`, a member with only a password."""
    marco = browser()
    token = link_in(admin.post("/members/invite").text)
    assert marco.join(token, "marco").status_code == 303
    return marco


@pytest.fixture
def other(browser: Callable[..., Browser], admin: Browser) -> Browser:
    """Browser of `luca`, another member."""
    luca = browser()
    token = link_in(admin.post("/members/invite").text)
    assert luca.join(token, "luca").status_code == 303
    return luca


@pytest.fixture
def song(member: Browser) -> int:
    """Id of a song that `marco` proposed."""
    reply = member.post("/songs/new", data={"title": "Slow Tide"})
    return int(reply.headers["location"].split("/")[2].split("?")[0])


@pytest.fixture
def full(admin: Browser, member: Browser) -> int:
    """Id of `Summer set`, a setlist with the songs One, Two and Three."""
    for title in ("One", "Two", "Three"):
        admin.post("/songs/new", data={"title": title})
    reply = member.post("/setlists/new", data={"name": "Summer set"})
    path = reply.headers["location"]
    member.post(f"{path}/add", data={"song": [1, 2, 3]})
    return int(path.split("/")[2])
