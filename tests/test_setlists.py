"""Setlists, as members use them."""

import re
from itertools import count

from band_portal import setlists, songs
from band_portal.db import migrate
from band_portal.setlists import Entry, Length
from tests.conftest import Browser, forget_setlists
from tests.test_songs import add, move


def new(browser: Browser, name: str = "Summer set") -> int:
    reply = browser.post("/setlists/new", data={"name": name})
    assert reply.status_code == 303, reply.text
    return int(re.findall(r"\d+", reply.headers["location"])[0])


def put(browser: Browser, setlist: int, *chosen: int) -> None:
    reply = browser.post(f"/setlists/{setlist}/add", data={"song": chosen})
    assert reply.status_code == 303, reply.text


def titles(db, setlist: int) -> list[str]:
    return [entry.title or entry.text for entry in setlists.entries(db, setlist)]


def record(db, song: int, seconds: float | None) -> None:
    """Give a song a reference track, without a real file."""
    db.execute(
        "INSERT INTO files (song_id, kind, instrument, label, name, size, seconds,"
        " stored, added_by, added_at)"
        " VALUES (?, 'reference', '', '', 'a.mp3', 1, ?, ?, 1, 0)",
        (song, seconds, f"stored-{song}"),
    )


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


# Songs


def test_songs_are_added_once_and_in_order(admin, member, db) -> None:
    one, two, three = (add(admin, title) for title in ("One", "Two", "Three"))
    setlist = new(member)
    put(member, setlist, two, one)
    put(admin, setlist, one, three, three)  # from a page opened before
    assert titles(db, setlist) == ["Two", "One", "Three"]
    version = setlists.find(db, setlist).version
    put(member, setlist, one)
    assert setlists.find(db, setlist).version == version


def test_unknown_songs_are_refused(member, db, song) -> None:
    setlist = new(member)
    for wrong, status in ((99, 404), (2**70, 400), ("x", 400)):
        data = {"song": [song, wrong]}
        reply = member.post(f"/setlists/{setlist}/add", data=data)
        assert reply.status_code == status
    assert titles(db, setlist) == []


def test_the_stage_mark_follows_the_song(admin, member) -> None:
    ready = add(admin, "One", stage="repertoire")
    late = add(admin, "Two", stage="archived")
    setlist = new(member)
    put(member, setlist, ready, late)
    page = member.get(f"/setlists/{setlist}").text
    assert "1 song isn't in the repertoire" in page
    assert page.count("data-stage") == 1
    assert "Archived" in page
    move(member, late, "repertoire")
    page = member.get(f"/setlists/{setlist}").text
    assert "data-stage" not in page
    assert "in the repertoire" not in page


def test_lengths() -> None:
    ids = count(1)

    def song(seconds: float | None) -> Entry:
        return Entry(next(ids), "", 1, "x", "", "repertoire", seconds)

    def divider() -> Entry:
        return Entry(next(ids), "Set", None, "", "", None, None)

    found = [song(100), divider(), song(200.5), song(None), divider()]
    assert setlists.length(found) == Length(300.5, 1)
    assert setlists.part_lengths(found) == {2: Length(200.5, 1), 5: Length(0, 0)}


def test_the_page_says_what_has_no_length(admin, member, db) -> None:
    one, two = add(admin, "One"), add(admin, "Two")
    record(db, one, 170)
    setlist = new(member)
    put(member, setlist, one, two)
    page = member.get(f"/setlists/{setlist}").text
    assert "about 3 min, 1 song without a length" in page
    record(db, two, None)  # a recording that couldn't be measured
    page = member.get(f"/setlists/{setlist}").text
    assert "about 3 min, 1 song without a length" in page
    db.execute("UPDATE files SET deleted_at = 1 WHERE song_id = ?", (one,))
    page = member.get(f"/setlists/{setlist}").text
    assert "2 songs without a length" in page
    assert "about" not in page


def test_the_picker_lists_every_stage(admin, member) -> None:
    for stage in reversed(songs.STAGES):
        add(admin, f"A {stage} song", stage=stage)
    setlist = new(member)
    put(member, setlist, 1)
    page = member.get(f"/setlists/{setlist}/add").text
    order = ("repertoire", "rehearsing", "approved", "proposed", "retired", "archived")
    places = [page.index(f"A {stage} song") for stage in order]
    assert places == sorted(places)
    assert page.count('name="song"') == 6
    assert page.count("disabled") == 1
