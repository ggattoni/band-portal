"""Gigs, as members use them."""

import re
import time
from datetime import UTC, datetime

import pytest

from band_portal import gigs, setlists
from tests.conftest import Browser
from tests.test_setlists import titles


@pytest.fixture(autouse=True)
def calendar(monkeypatch):
    """Choose what day it is."""

    def set_day(day: str) -> None:
        monkeypatch.setattr(setlists, "today", lambda: day)

    set_day("2027-07-10")
    return set_day


def gig(browser: Browser, name: str = "Summer party", **more) -> int:
    data = {"name": name, "place": "", "date": "", "time": "", "note": ""}
    reply = browser.post("/gigs/new", data=data | {"setlist": "none"} | more)
    assert reply.status_code == 303, reply.text
    found = browser.get("/gigs").text + browser.get("/gigs?when=past").text
    return max(int(number) for number in re.findall(r'href="/gigs/(\d+)"', found))


def change(browser: Browser, db, gig_id: int, **more):
    """Save a gig's form with something changed, as its page would send it."""
    now = gigs.find(db, gig_id)
    data = {
        "name": now.name,
        "place": now.place,
        "date": now.date or "",
        "time": now.time or "",
        "note": now.note,
        "setlist": "keep" if now.copy_id else now.setlist_id or "none",
        "version": now.version,
    }
    return browser.post(f"/gigs/{gig_id}", data=data | more)


def test_only_the_name_is_needed(member, db) -> None:
    found = gigs.find(db, gig(member, " Summer  party "))
    assert (found.name, found.date, found.time) == ("Summer party", None, None)
    for wrong in (
        {"name": " "},
        {"name": "x" * 101},
        {"place": "x" * 201},
        {"note": "x" * 5001},
        {"date": "10/07/2027"},
        {"date": "20270710"},
        {"date": "2027-02-30"},
        {"time": "25:00"},
        {"time": "9:00"},
        {"setlist": "keep"},
        {"setlist": "x"},
    ):
        data = {"name": "Fair", "place": "Pier", "setlist": "none"}
        reply = member.post("/gigs/new", data=data | wrong)
        assert reply.status_code == 400, wrong
        assert "place" in wrong or 'value="Pier"' in reply.text
    for unknown in ("99", str(2**70)):
        data = {"name": "Fair", "setlist": unknown}
        assert member.post("/gigs/new", data=data).status_code == 404
    assert len(gigs.upcoming(db)) == 1


def test_lists_follow_the_calendar(member, db, calendar) -> None:
    for name, date, when in (
        ("Undated", "", ""),
        ("Late", "2027-07-12", "22:00"),
        ("Early", "2027-07-12", "18:00"),
        ("Sometime", "2027-07-12", ""),
        ("Tonight", "2027-07-10", ""),
        ("Old", "2027-06-01", ""),
        ("Yesterday", "2027-07-09", ""),
    ):
        gig(member, name, date=date, time=when)
    upcoming = [found.name for found in gigs.upcoming(db)]
    assert upcoming == ["Tonight", "Early", "Late", "Sometime", "Undated"]
    assert [found.name for found in gigs.past(db)] == ["Yesterday", "Old"]
    page = member.get("/gigs").text
    places = [page.index(x) for x in ("Mon 12 Jul 2027", "Date to be decided", "Undat")]
    assert places == sorted(places)
    assert "Yesterday" not in page
    assert "Yesterday" in member.get("/gigs?when=past").text
    calendar("2027-07-11")
    assert gigs.past(db)[0].name == "Tonight"


def test_the_day_ends_in_the_bands_time_zone(monkeypatch) -> None:
    monkeypatch.undo()  # the real `today`
    moment = datetime(2027, 7, 10, 22, 30, tzinfo=UTC).timestamp()
    try:
        for zone, day in (("UTC", "2027-07-10"), ("Europe/Rome", "2027-07-11")):
            monkeypatch.setenv("TZ", zone)
            time.tzset()
            assert setlists.today(moment) == day
    finally:
        monkeypatch.undo()
        time.tzset()


def test_gig_edits_never_undo_someone_elses(admin, member, db) -> None:
    one = gig(member)
    for _ in range(2):  # a double tap
        assert change(admin, db, one, place="Pier", version=0).status_code == 303
    late = change(member, db, one, place="Barn", note="Bring amps", version=0)
    assert late.status_code == 409
    for text in ('value="Barn"', "Bring amps", "Pier"):
        assert text in late.text
    assert gigs.find(db, one).place == "Pier"
    version = re.findall(r'name="version" value="(\d+)"', late.text)[0]
    assert change(member, db, one, place="Barn", version=version).status_code == 303


def test_a_partial_form_erases_nothing(member, db) -> None:
    one = gig(member, place="Pier", date="2027-07-12", time="21:30", note="Amps")
    full = {"name": "X", "place": "", "date": "", "time": "", "note": ""}
    full |= {"setlist": "none", "version": "0"}
    for field in ("place", "date", "time", "note", "setlist"):
        data = {name: value for name, value in full.items() if name != field}
        assert member.post(f"/gigs/{one}", data=data).status_code == 400, field
    assert gigs.find(db, one).version == 0


def test_a_setlist_in_use_cannot_be_deleted(member, db, full) -> None:
    dated = gig(member, "Town fair", date="2027-07-12", setlist=full)
    undated = gig(member, "Someday", setlist=full)
    page = member.get(f"/setlists/{full}").text
    assert "Town fair" in page
    assert "Someday" in page
    reply = member.post(f"/setlists/{full}/delete")
    assert reply.status_code == 409
    assert "Town fair, Someday" in reply.text
    for one in (dated, undated):
        assert member.post(f"/gigs/{one}/delete").status_code == 303
        assert member.get(f"/gigs/{one}").status_code == 404
    assert titles(db, full) == ["One", "Two", "Three"]
    assert member.post(f"/setlists/{full}/delete").status_code == 303


def test_a_new_setlist_from_a_gig(member, db) -> None:
    one = gig(member, "Town fair")
    reply = change(member, db, one, setlist="new")
    made = gigs.find(db, one).setlist_id
    assert made
    assert reply.headers["location"].startswith(f"/setlists/{made}")
    assert setlists.find(db, made).name == "Town fair"


def test_a_gig_shows_its_setlist(member, full) -> None:
    one = gig(member, place="<b>Pier</b>", note="Load in\n at 6", setlist=full)
    page = member.get(f"/gigs/{one}").text
    for text in ("&lt;b&gt;Pier", "Load in\n at 6", "Summer set", "Three"):
        assert text in page
    assert "3 songs aren't in the repertoire" in page
    assert page.count("data-stage") == 3


def test_a_printed_gig_says_where_and_when(member, full) -> None:
    more = {"place": "Pier", "date": "2027-07-12", "time": "21:30", "setlist": full}
    one = gig(member, note="Load in at 6", **more)
    page = member.get(f"/gigs/{one}/print").text
    for text in ("Summer party", "Pier", "Mon 12 Jul 2027", "21:30", "One"):
        assert text in page
    assert "Load in at 6" not in page
    assert member.get(f"/gigs/{gig(member, 'Empty')}/print").status_code == 200
