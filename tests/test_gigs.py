"""Gigs, as members use them."""

import re
import time
from datetime import UTC, datetime

import pytest

from band_portal import gigs, setlists
from tests.conftest import Browser
from tests.test_setlists import act, delete, put, titles
from tests.test_songs import add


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
    pick = "keep" if now.copy_id else now.setlist_id or "none"
    if "drop" in more:
        more.setdefault("drop_id", now.copy_id)
        if now.setlist_id:
            more.setdefault("destination_id", now.setlist_id)
    data = {
        "seen": pick,
        "name": now.name,
        "place": now.place,
        "date": now.date or "",
        "time": now.time or "",
        "note": now.note,
        "setlist": pick,
        "version": now.version,
    }
    data.update(more)
    if "drop" in data:
        day = data["date"]
        period = "past" if day and day < setlists.today() else "upcoming"
        data.setdefault("drop_choice", f"{period}:{data['setlist']}")
    return browser.post(f"/gigs/{gig_id}", data=data)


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
    reply = delete(member, db, full)
    assert reply.status_code == 409
    assert "Town fair, Someday" in reply.text
    for one in (dated, undated):
        path = f"/gigs/{one}/delete"
        assert member.post(path, data={"version": 0}).status_code == 400
        assert (
            member.post(path, data={"version": 0, "confirm": "yes"}).status_code == 303
        )
        assert member.get(f"/gigs/{one}").status_code == 404
    assert titles(db, full) == ["One", "Two", "Three"]
    assert delete(member, db, full).status_code == 303


def test_a_new_setlist_from_a_gig(member, db) -> None:
    one = gig(member, "Town fair")
    reply = change(member, db, one, setlist="new")
    made = gigs.find(db, one).setlist_id
    assert made
    assert reply.headers["location"].startswith(f"/setlists/{made}")
    assert setlists.find(db, made).name == "Town fair"


@pytest.mark.parametrize("action", ["add", "edit"])
def test_redirect_uses_created_list_even_if_reassigned(member, db, monkeypatch, action):
    one = gig(member)
    save = getattr(gigs, action)

    def reassign(*args):
        result = save(*args)
        db.execute("UPDATE gigs SET setlist_id = NULL")
        return result

    monkeypatch.setattr(gigs, action, reassign)
    if action == "add":
        reply = member.post("/gigs/new", data={"name": "Show", "setlist": "new"})
    else:
        reply = change(member, db, one, setlist="new")
    (made,) = setlists.list_shared(db)
    assert reply.headers["location"] == f"/setlists/{made.id}?done=gig"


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


# What was played


def first(db, setlist: int) -> int:
    return setlists.entries(db, setlist)[0].id


def save(browser: Browser, db, setlist: int, form: str, **data):
    data["version"] = setlists.find(db, setlist).version
    return browser.post(f"/setlists/{setlist}/{form}", data=data)


CHANGES = {
    "rename": lambda b, db, s: save(b, db, s, "rename", name="X"),
    "add": lambda b, db, s: save(b, db, s, "add", song=add(b, "Four")),
    "divider": lambda b, db, s: save(b, db, s, "dividers", text="Set 2"),
    "note": lambda b, db, s: act(b, db, s, first(db, s), "text", text="Loud"),
    "move": lambda b, db, s: act(b, db, s, first(db, s), "move", to=2),
    "remove": lambda b, db, s: act(b, db, s, first(db, s), "remove"),
}


def shown(db, gig_id: int) -> tuple[str, list[tuple[str, str]]]:
    """Return the name and content of the setlist a gig shows."""
    found = gigs.find(db, gig_id).shown_id
    assert found
    entries = setlists.entries(db, found)
    return setlists.find(db, found).name, [(e.title, e.text) for e in entries]


def own(db, gig_id: int) -> int:
    """Return the id of a gig's own copy."""
    found = gigs.find(db, gig_id).copy_id
    assert found
    return found


@pytest.fixture
def kept(member, db, full) -> int:
    """A past gig with its own copy. The shared setlist has since lost One."""
    one = gig(member, date="2027-07-09", setlist=full)
    CHANGES["remove"](member, db, full)
    return one


@pytest.mark.parametrize("what", CHANGES)
def test_only_past_gigs_keep_what_was_played(member, db, full, what) -> None:
    past = gig(member, "Past", date="2027-07-09", setlist=full)
    days = ("2027-07-10", "2027-07-11", "")
    follow = [gig(member, date=day, setlist=full) for day in days]
    before = shown(db, past)
    assert CHANGES[what](member, db, full).status_code == 303
    assert shown(db, past) == before
    for one in follow:
        assert gigs.find(db, one).shown_id == full
    assert [found.id for found in setlists.list_shared(db)] == [full]


def test_a_gig_follows_until_its_day_is_over(member, db, full, calendar) -> None:
    one = gig(member, date="2027-07-10", setlist=full)
    CHANGES["remove"](member, db, full)
    calendar("2027-07-11")
    CHANGES["rename"](member, db, full)
    assert shown(db, one) == ("Summer set", [("Two", ""), ("Three", "")])


@pytest.mark.parametrize("suffix", ["", "/print"])
def test_past_gig_reads_one_snapshot(member, db, full, monkeypatch, suffix) -> None:
    past = gig(member, date="2027-07-09", setlist=full)
    find = gigs.find

    def concurrent_change(connection, gig_id):
        found = find(connection, gig_id)
        setlists.add_divider(db, full, "Later edit", setlists.find(db, full).version)
        return found

    monkeypatch.setattr(gigs, "find", concurrent_change)
    page = member.get(f"/gigs/{past}{suffix}").text
    assert "One" in page and "Later edit" not in page


def test_gig_deletion_checks_gig_and_copy(member, db, kept) -> None:
    path = f"/gigs/{kept}/delete"
    copy = own(db, kept)
    assert member.post(path, data={"version": 0, "confirm": "yes"}).status_code == 409
    data = {"version": 0, "confirm": "yes", "copy_id": copy, "copy_version": 0}
    CHANGES["remove"](member, db, copy)
    assert member.post(path, data=data).status_code == 409
    data["copy_version"] = 1
    change(member, db, kept, note="Changed")
    assert member.post(path, data=data).status_code == 409
    assert own(db, kept) == copy


def test_deleted_gig_returns_the_submitted_details(member, db, full) -> None:
    one = gig(member)
    gigs.delete(db, one, 0, None, None)
    data = {
        "name": "My show",
        "place": "New venue",
        "date": "2027-09-16",
        "time": "21:45",
        "note": "Keep <this>\nline",
        "setlist": full,
        "version": 0,
    }
    reply = member.post(f"/gigs/{one}", data=data)
    assert reply.status_code == 404
    for text in (
        "My show",
        "New venue",
        "2027-09-16",
        "21:45",
        "Keep &lt;this&gt;\nline",
        "Summer set",
    ):
        assert text in reply.text


def test_deleted_gig_during_conflict_keeps_the_draft(member, db, kept, monkeypatch):
    copy = own(db, kept)
    entry = setlists.entries(db, copy)[0]
    setlists.rename(db, copy, "Changed", 0)
    find = gigs.find

    def delete_during_read(connection, number):
        if connection is not db:
            gigs.delete(db, kept, 0, copy, 1)
        return find(connection, number)

    monkeypatch.setattr(gigs, "find", delete_during_read)
    reply = act(member, db, copy, entry.id, "text", text="Keep my note", version=0)
    assert reply.status_code == 409
    assert "Keep my note" in reply.text


def test_duplicate_setlist_names(member, db, full) -> None:
    other = setlists.create(db, "Summer set")
    one = gig(member, setlist=full)
    assert f"Summer set (#{full})" in member.get("/songs/1").text
    assert f"Summer set (#{full})" in member.get("/gigs").text
    assert f"Summer set (#{full})</h2>" in member.get(f"/gigs/{one}").text
    assert f"Summer set (#{full})</h1>" in member.get(f"/setlists/{full}").text
    page = member.get("/gigs/new").text
    for number in (full, other):
        assert f"Summer set (#{number})" in page


def test_deleting_a_setlist_leaves_past_gigs(member, db, full) -> None:
    past = gig(member, date="2027-07-09", setlist=full)
    before = shown(db, past)
    assert delete(member, db, full).status_code == 303
    assert shown(db, past) == before
    page = member.get(f"/gigs/{past}").text
    assert re.search(r'<option value="keep"\s+selected', page)
    assert change(member, db, past, note="Great night").status_code == 303
    assert shown(db, past) == before


def test_stale_correction_does_not_copy_a_replacement(member, db, full):
    one = gig(member, date="2027-07-09", setlist=full)
    other = setlists.create(db, "Replacement")
    assert change(member, db, one, setlist=other).status_code == 303
    for version, shown in ((0, full), (1, full), (0, other)):
        data = {"version": version, "shown_id": shown}
        reply = member.post(f"/gigs/{one}/correct", data=data)
        assert reply.status_code == 409
        assert "Replacement" in reply.text
        assert gigs.find(db, one).copy_id is None


def test_correcting_changes_one_gig(member, db, full) -> None:
    one, two = (gig(member, date="2027-07-09", setlist=full) for _ in range(2))
    for _ in range(2):  # a double tap
        data = {"version": 0, "shown_id": full}
        reply = member.post(f"/gigs/{one}/correct", data=data)
        assert reply.headers["location"] == f"/setlists/{own(db, one)}"
    copy = own(db, one)
    CHANGES["remove"](member, db, copy)
    assert len(shown(db, one)[1]) == 2
    assert len(shown(db, two)[1]) == 3
    page = member.get(f"/setlists/{copy}").text
    assert f'href="/gigs/{one}"' in page
    assert "data-stage" not in page
    assert f'action="/setlists/{copy}/delete"' not in page
    page = member.get(f"/gigs/{two}").text  # past, without a copy
    assert "data-stage" not in page
    assert "in the repertoire" not in page
    for wrong in (gig(member, setlist=full), gig(member, date="2027-07-09")):
        assert member.post(f"/gigs/{wrong}/correct", data=data).status_code == 409


@pytest.mark.parametrize(
    "new",
    [{"date": ""}, {"date": "2027-07-10"}, {"setlist": "none"}, {"setlist": "new"}],
)
def test_a_copy_is_dropped_only_after_a_warning(member, db, kept, new) -> None:
    def version_to_drop(page: str) -> str:
        return re.findall(r'name="drop" value="(\d+)"', page)[0]

    before, copy = shown(db, kept), own(db, kept)
    warned = change(member, db, kept, place="Barn", **new)
    assert warned.status_code == 409
    assert 'value="Barn"' in warned.text
    assert shown(db, kept) == before
    assert gigs.find(db, kept).place == ""
    CHANGES["remove"](member, db, copy)  # someone corrects it meanwhile
    drop = version_to_drop(warned.text)
    again = change(member, db, kept, drop=drop, **new)
    assert again.status_code == 409
    drop = version_to_drop(again.text)
    assert change(member, db, kept, drop=drop, **new).status_code == 303
    assert gigs.find(db, kept).copy_id != copy
    assert member.get(f"/setlists/{copy}").status_code == 404


@pytest.mark.parametrize("choice", ["none", "keep"])
def test_changed_assignment_or_period_needs_new_warning(member, db, kept, choice):
    warning = change(
        member, db, kept, setlist="none", date="" if choice == "keep" else "2027-07-09"
    )
    assert warning.status_code == 409
    original = own(db, kept)
    previous = "upcoming:none" if choice == "keep" else "past:none"
    again = change(
        member, db, kept, setlist=choice, date="", drop=0, drop_choice=previous
    )
    assert again.status_code == 409
    assert own(db, kept) == original
    assert f'name="drop_choice" value="upcoming:{choice}"' in again.text
    if choice == "keep":
        assert "Use shared setlist: Summer set" in again.text
    assert change(member, db, kept, setlist=choice, date="", drop=0).status_code == 303


def test_rescheduling_names_the_shared_destination(member, db, kept, full):
    setlists.rename(db, full, "New show", setlists.find(db, full).version)
    setlists.create(db, "New show")
    reply = change(member, db, kept, date="")
    assert reply.status_code == 409
    assert f"Use shared setlist: New show (#{full})" in reply.text
    assert "Keep what was played" not in reply.text
    assert "deletes it for good" in reply.text
    assert change(member, db, kept, date="", drop=0).status_code == 303
    assert gigs.find(db, kept).shown_id == full


def test_reschedule_destination_deleted_before_warning(
    member, db, kept, full, monkeypatch
):
    from band_portal.web import gigs as web

    render = web.gig_page

    def remove_destination(*args):
        setlists.delete(db, full, setlists.find(db, full).version)
        return render(*args)

    monkeypatch.setattr(web, "gig_page", remove_destination)
    reply = change(member, db, kept, date="")
    assert reply.status_code == 409
    assert "Someone changed this gig" in reply.text
    assert 'name="drop"' not in reply.text
    assert gigs.find(db, kept).copy_id


def test_warning_cannot_authorize_a_replacement(member, db, monkeypatch):
    from band_portal.web import gigs as web

    one = gig(member, date="2020-01-01", setlist="new")
    original = own(db, one)
    render = web.gig_page

    def replace(*args):
        assert (
            change(member, db, one, name="Later", setlist="new", drop=0).status_code
            == 303
        )
        return render(*args)

    with monkeypatch.context() as patch:
        patch.setattr(web, "gig_page", replace)
        reply = change(member, db, one, setlist="none")
    assert "Someone changed this gig" in reply.text
    assert 'name="drop"' not in reply.text
    assert (
        change(member, db, one, setlist="none", drop=0, drop_id=original).status_code
        == 409
    )
    assert gigs.find(db, one).copy_id not in (None, original)


def test_choosing_the_shared_setlist_drops_the_copy(member, db, full, kept) -> None:
    assert change(member, db, kept, setlist=full).status_code == 409
    version = setlists.find(db, own(db, kept)).version
    assert change(member, db, kept, setlist=full, drop=version).status_code == 303
    assert gigs.find(db, kept).shown_id == full


def test_a_postponed_gig_follows_its_setlist_again(member, db, full, kept) -> None:
    version = setlists.find(db, own(db, kept)).version
    change(member, db, kept, date="2027-08-01", drop=version)
    assert gigs.find(db, kept).shown_id == full


def test_a_copy_without_a_setlist_becomes_shared(member, db, full, kept) -> None:
    delete(member, db, full)
    before, copy = shown(db, kept), own(db, kept)
    assert change(member, db, kept, date="2027-08-01").status_code == 303
    promoted = gigs.find(db, kept).setlist_id
    assert promoted and promoted != copy
    assert member.post(f"/setlists/{copy}/add", data={"song": 1}).status_code == 404
    assert shown(db, kept) == before
    assert [found.id for found in setlists.list_shared(db)] == [promoted]


def test_another_past_date_keeps_the_copy(member, db, kept) -> None:
    before = shown(db, kept)
    assert change(member, db, kept, date="2027-07-01").status_code == 303
    assert shown(db, kept) == before


def test_a_new_setlist_for_a_past_gig_records_it(member, db, song) -> None:
    added = gig(member, date="2027-07-09", setlist="new")
    edited = gig(member, "Other", date="2027-07-09")
    assert change(member, db, edited, setlist="new").status_code == 303
    for one in (added, edited):
        put(member, own(db, one), song)
        assert shown(db, one)[1] == [("Slow Tide", "")]
    assert setlists.list_shared(db) == []


def test_copies_stay_with_their_gig(member, db, kept) -> None:
    copy = own(db, kept)
    assert delete(member, db, copy).status_code == 409
    data = {"name": "X", "setlist": copy}
    assert member.post("/gigs/new", data=data).status_code == 404
    data = {"version": 0, "duplicate_id": "a" * 32}
    assert member.post(f"/setlists/{copy}/duplicate", data=data).status_code == 303
    assert len(setlists.list_shared(db)) == 2
    data = {"version": 0, "confirm": "yes", "copy_id": copy, "copy_version": 0}
    assert member.post(f"/gigs/{kept}/delete", data=data).status_code == 303
    assert member.get(f"/setlists/{copy}").status_code == 404


def chosen(page: str) -> list[str]:
    """Return which setlist the form on a page holds, and which one it saw."""
    option = re.findall(r'<option value="(\w+)"\s+selected', page)
    return option + re.findall(r'name="seen" value="(\w+)"', page)


def test_an_untouched_setlist_never_drops_a_copy(member, db, full) -> None:
    """The copy may be made after the form was opened."""
    one = gig(member, date="2027-07-09", setlist=full)
    assert chosen(member.get(f"/gigs/{one}").text) == [str(full)] * 2
    CHANGES["remove"](member, db, full)
    before = shown(db, one)
    old = {"setlist": full, "seen": full}
    refused = change(member, db, one, time="late", **old)
    assert refused.status_code == 400
    assert chosen(refused.text) == ["keep"] * 2
    assert change(member, db, one, note="Great night", **old).status_code == 303
    assert gigs.find(db, one).note == "Great night"
    assert shown(db, one) == before
    # Giving it a date to come still warns.
    assert change(member, db, one, date="", **old).status_code == 409


def test_a_refused_form_never_falls_back_to_no_setlist(member, db, full, kept) -> None:
    old = gigs.find(db, kept).version
    drop = setlists.find(db, own(db, kept)).version
    assert change(member, db, kept, setlist=full, drop=drop).status_code == 303
    stale = {"note": "Loud", "version": old, "seen": "keep"}
    late = change(member, db, kept, setlist="keep", **stale)
    assert late.status_code == 409
    assert chosen(late.text) == [str(full)] * 2
    # A setlist they chose themselves, but someone deleted.
    late = change(member, db, kept, setlist="99", **stale)
    assert 'value="" selected' in late.text
    assert "no longer available" in late.text
    # One that is still there stays chosen.
    late = change(member, db, kept, setlist="new", **stale)
    assert chosen(late.text) == ["new", str(full)]


# Other pages


def test_home_reads_readiness_with_the_gig(member, db, full, monkeypatch):
    one = gig(member, date="2027-07-10", setlist=full)
    next_gig = gigs.next_gig

    def change_after_read(connection):
        found = next_gig(connection)
        gigs.edit(db, one, gigs.Details("Later"), "none", 0)
        setlists.delete(db, full, setlists.find(db, full).version)
        return found

    monkeypatch.setattr(gigs, "next_gig", change_after_read)
    assert "3 songs aren't in the repertoire" in member.get("/").text


def test_home_shows_the_next_gig(member, full) -> None:
    gig(member, "Old", date="2027-07-09", setlist=full)
    gig(member, "Undated")
    assert "Next gig" not in member.get("/").text
    gig(member, "Later", date="2027-08-01")
    more = {"time": "21:30", "place": "Pier", "setlist": full}
    gig(member, "Tonight", date="2027-07-10", **more)
    page = member.get("/").text
    for text in ("Next gig", "Tonight", "Sat 10 Jul 2027", "21:30", "Pier"):
        assert text in page
    assert "3 songs aren't in the repertoire" in page
    assert "Later" not in page
    assert page.index("Next gig") < page.index("Songs to learn")


def test_a_song_lists_its_setlists(member, db, full) -> None:
    past = gig(member, date="2027-07-09", setlist=full)
    member.post(f"/gigs/{past}/correct", data={"version": 0, "shown_id": full})
    page = member.get("/songs/1").text
    assert page.count("Summer set") == 1
    assert f'href="/setlists/{full}"' in page
    delete(member, db, full)
    assert "Setlists" not in member.get("/songs/1").text
