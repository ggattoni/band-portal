"""Setlists, as members use them."""

import re
from itertools import count

import pytest

from band_portal import setlists, songs
from band_portal.db import migrate
from band_portal.setlists import Entry, Length
from tests.conftest import Browser, forget_setlists
from tests.test_songs import CLEF, add, move


def new(browser: Browser, name: str = "Summer set") -> int:
    reply = browser.post("/setlists/new", data={"name": name})
    assert reply.status_code == 303, reply.text
    return int(re.findall(r"\d+", reply.headers["location"])[0])


def put(browser: Browser, setlist: int, *chosen: int) -> None:
    reply = browser.post(f"/setlists/{setlist}/add", data={"song": chosen})
    assert reply.status_code == 303, reply.text


def titles(db, setlist: int) -> list[str]:
    return [entry.title or entry.text for entry in setlists.entries(db, setlist)]


def act(browser: Browser, db, setlist: int, entry: int, what: str, **data):
    """Use one of an entry's forms, by default on an up-to-date page."""
    data = {"version": setlists.find(db, setlist).version, **data}
    return browser.post(f"/setlists/{setlist}/entries/{entry}/{what}", data=data)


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


# Ordering, dividers and notes


@pytest.mark.parametrize(
    ("start", "to", "order"),
    [
        (0, 1, "Two One Three"),
        (2, 0, "Three One Two"),
        (0, 2, "Two Three One"),
        (0, -1, "One Two Three"),
        (2, 3, "One Two Three"),
        (1, 10**30, "One Three Two"),
    ],
)
def test_moving(member, db, full, start, to, order) -> None:
    entry = setlists.entries(db, full)[start].id
    reply = act(member, db, full, entry, "move", to=to)
    assert reply.headers["location"] == f"/setlists/{full}#entry-{entry}"
    assert titles(db, full) == order.split()


def test_dividers_sit_anywhere(member, db, full) -> None:
    data = {"text": " Set  2 ", "version": setlists.find(db, full).version}
    assert member.post(f"/setlists/{full}/dividers", data=data).status_code == 303
    assert member.post(f"/setlists/{full}/dividers", data=data).status_code == 409
    act(member, db, full, setlists.entries(db, full)[3].id, "move", to=1)
    assert titles(db, full) == ["One", "Set 2", "Two", "Three"]
    divider = setlists.entries(db, full)[1].id
    assert act(member, db, full, divider, "text", text=" ").status_code == 400
    assert act(member, db, full, divider, "text", text="x" * 101).status_code == 400
    assert act(member, db, full, divider, "text", text="Encore").status_code == 303
    assert titles(db, full)[1] == "Encore"


def test_song_notes_belong_to_one_setlist(member, db, full) -> None:
    entry = setlists.entries(db, full)[0]
    assert entry.song_id
    note = "Skip the <i>solo</i>\r\nthen stop"
    assert act(member, db, full, entry.id, "text", text=note).status_code == 303
    page = member.get(f"/setlists/{full}").text
    assert "Skip the &lt;i&gt;solo&lt;/i&gt;\nthen stop" in page
    assert songs.find(db, entry.song_id).shared_note == ""
    another = new(member, "Another")
    put(member, another, entry.song_id)
    assert setlists.entries(db, another)[0].text == ""
    long = act(member, db, full, entry.id, "text", text="x" * 501)
    assert long.status_code == 400
    assert "x" * 501 in long.text
    assert act(member, db, full, entry.id, "text", other="").status_code == 400
    assert act(member, db, full, entry.id, "text", text=" ").status_code == 303
    assert setlists.entries(db, full)[0].text == ""


def test_old_forms_change_nothing_and_keep_the_text(admin, member, db, full) -> None:
    gone, other, _ = (entry.id for entry in setlists.entries(db, full))
    old = setlists.find(db, full).version
    assert act(admin, db, full, gone, "remove").status_code == 303
    for entry in (gone, other):
        late = act(member, db, full, entry, "text", text="Typed for long", version=old)
        assert late.status_code == 409
        assert "Typed for long" in late.text
        assert late.text.count("data-unsaved") == 1  # setlist.js keeps it from here
    for what, data in (("move", {"to": 1}), ("remove", {})):
        reply = act(member, db, full, other, what, version=old, **data)
        assert reply.status_code == 409
    assert titles(db, full) == ["Two", "Three"]
    assert setlists.entries(db, full)[0].text == ""


def test_entries_of_another_setlist_are_refused(member, db, full) -> None:
    entry = setlists.entries(db, full)[0].id
    empty = new(member, "Empty")
    for what, data in (("move", {"to": 1}), ("remove", {}), ("text", {"text": "x"})):
        assert act(member, db, empty, entry, what, **data).status_code == 404
    assert titles(db, full) == ["One", "Two", "Three"]


# Copies, deleting and paper


def test_a_duplicate_is_independent(member, db, full) -> None:
    act(member, db, full, setlists.entries(db, full)[0].id, "text", text="Slow")
    reply = member.post(f"/setlists/{full}/duplicate")
    copy = int(re.findall(r"\d+", reply.headers["location"])[0])
    assert setlists.find(db, copy).name == "Summer set (copy)"
    assert titles(db, copy) == ["One", "Two", "Three"]
    first = setlists.entries(db, copy)[0]
    assert first.text == "Slow"
    act(member, db, copy, first.id, "remove")
    assert titles(db, full) == ["One", "Two", "Three"]


def test_a_long_name_is_shortened_when_duplicated(member, db) -> None:
    setlist = new(member, CLEF * 50)
    assert member.post(f"/setlists/{setlist}/duplicate").status_code == 303
    names = [found.name for found in setlists.list_shared(db)]
    assert CLEF * 46 + " (copy)" in names  # one more sign wouldn't fit


def test_deleting_is_for_good(member, db, full) -> None:
    assert 'data-confirm="' in member.get(f"/setlists/{full}").text
    assert member.post(f"/setlists/{full}/delete").status_code == 303
    assert member.get(f"/setlists/{full}").status_code == 404
    assert db.execute("SELECT count(*) FROM setlist_entries").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM songs").fetchone()[0] == 3


def test_the_printed_page_has_only_what_is_played(member, db, full) -> None:
    act(member, db, full, setlists.entries(db, full)[0].id, "text", text="Slow")
    page = member.get(f"/setlists/{full}/print").text
    for text in ("Summer set", "One", "Slow"):
        assert text in page
    for text in ("Proposed", "without a length", "<nav"):
        assert text not in page
