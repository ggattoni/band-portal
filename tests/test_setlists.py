"""Setlists, as members use them."""

import re

from band_portal import setlists, songs
from band_portal.db import migrate
from tests.conftest import Browser, forget_setlists


def new(browser: Browser, name: str = "Summer set") -> int:
    reply = browser.post("/setlists/new", data={"name": name})
    assert reply.status_code == 303, reply.text
    return int(re.findall(r"\d+", reply.headers["location"])[0])


def test_any_member_creates_and_renames_a_setlist(admin, member, db) -> None:
    setlist = new(member, "  Summer   set ")
    assert "Summer set" in admin.get("/setlists").text
    data = {"name": "Winter set", "version": 0}
    for _ in range(2):  # a double tap
        reply = admin.post(f"/setlists/{setlist}/rename", data=data)
        assert reply.status_code == 303
    data = {"name": "Mine", "version": 0}
    late = member.post(f"/setlists/{setlist}/rename", data=data)
    assert late.status_code == 409
    assert 'value="Mine"' in late.text  # what they typed is kept
    assert "Winter set" in late.text
    assert setlists.find(db, setlist).name == "Winter set"
    # They have now seen the newer name, so may replace it.
    data["version"] = int(re.findall(r'name="version" value="(\d+)"', late.text)[0])
    again = member.post(f"/setlists/{setlist}/rename", data=data)
    assert again.status_code == 303


def test_setlist_names_are_checked(member) -> None:
    for name in ("", "  ", "x" * 101):
        reply = member.post("/setlists/new", data={"name": name})
        assert reply.status_code == 400
    setlist = new(member, "x" * 100)
    data = {"name": " ", "version": 0}
    assert member.post(f"/setlists/{setlist}/rename", data=data).status_code == 400
    assert member.get("/setlists/99").status_code == 404


def test_an_upgrade_keeps_songs(member, song, db, config) -> None:
    forget_setlists(db)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    db.execute(f"PRAGMA user_version = {version - 1}")
    migrate(config.database)
    assert songs.find(db, song).title == "Slow Tide"
    assert setlists.find(db, new(member)).name == "Summer set"
