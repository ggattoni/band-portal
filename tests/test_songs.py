"""Songs, stages, votes and notes, as members use them."""

import re

import pytest

from band_portal import accounts, passkeys, songs
from band_portal.db import connect, migrate
from band_portal.errors import PortalError
from tests.conftest import Browser
from tests.test_login import member_id

CLEF = "\N{MUSICAL SYMBOL G CLEF}"


def add(browser: Browser, title: str, **more: str) -> int:
    reply = browser.post("/songs/new", data={"title": title, **more})
    assert reply.status_code == 303, reply.text
    return int(re.findall(r"\d+", reply.headers["location"])[0])


def vote(browser: Browser, song: int, choice: str, **more: str):
    return browser.post(f"/songs/{song}/vote", data={"choice": choice, **more})


def move(browser: Browser, song: int, stage: str) -> None:
    reply = browser.post(f"/songs/{song}/move", data={"stage": stage})
    assert reply.status_code == 303


def version(page: str, form: str) -> str:
    """Find which version a form on the page would replace."""
    found = re.search(rf'/{form}".*?name="version" value="(\d+)"', page, re.S)
    assert found
    return found[1]


def note_version(page: str) -> str:
    return version(page, "shared-note")


# Adding


def test_only_the_title_is_needed(member, db) -> None:
    song = add(member, "  Slow   <b>Tide</b> ")
    assert songs.find(db, song).title == "Slow <b>Tide</b>"
    page = member.get(f"/songs/{song}").text
    assert "Slow &lt;b&gt;Tide" in page
    assert "marco added it" in page
    for title in ("", "   ", "x" * (songs.MAX_TITLE + 1)):
        data = {"title": title, "artist": "Kestrel Row"}
        reply = member.post("/songs/new", data=data)
        assert reply.status_code == 400
        assert 'value="Kestrel Row"' in reply.text  # what they typed is kept
    assert len(songs.list_songs(db, "proposed")) == 1


def test_members_propose_and_admins_choose_the_stage(admin, member, db) -> None:
    assert '<select name="stage"' not in member.get("/songs/new").text
    data = {"title": "Northbound", "stage": "repertoire"}
    assert member.post("/songs/new", data=data).status_code == 403
    assert songs.count_stages(db)["repertoire"] == 0
    assert '<select name="stage"' in admin.get("/songs/new").text
    song = add(admin, "Northbound", stage="repertoire")
    assert songs.find(db, song).stage == "repertoire"


def test_an_admin_without_a_passkey_only_proposes(admin, member, db) -> None:
    admin.post(f"/members/{member_id(db, 'marco')}/admin", data={"value": "true"})
    data = {"title": "Northbound", "stage": "repertoire"}
    assert member.post("/songs/new", data=data).status_code == 403
    member.add_passkey()
    assert member.post("/songs/new", data=data).status_code == 303


@pytest.mark.parametrize("again", ["perché no", "Perche, No?"])
def test_a_repeated_title_is_asked_about_once(member, db, again) -> None:
    first = add(member, "Perché no")
    reply = member.post("/songs/new", data={"title": again})
    assert "Is it already here?" in reply.text
    assert f'href="/songs/{first}"' in reply.text
    assert len(songs.list_songs(db, "proposed")) == 1
    add(member, again, warned=again)
    # Having been warned about one title doesn't cover another.
    add(member, "Slow Tide")
    reply = member.post("/songs/new", data={"title": "Slow Tide", "warned": again})
    assert "Is it already here?" in reply.text


def test_titles_without_letters_are_told_apart(member) -> None:
    add(member, "???")
    add(member, "!!!")


def test_correcting_details(admin, member, db) -> None:
    song = add(member, "Slwo Tide")
    form = f"/songs/{song}/details"
    right = {"title": "Slow Tide", "artist": "Kestrel Row", "version": 0}
    assert admin.post(form, data=right).status_code == 303
    assert admin.post(form, data=right).status_code == 303  # a double tap
    found = songs.find(db, song)
    assert (found.title, found.artist) == ("Slow Tide", "Kestrel Row")
    refused = member.post(form, data={"title": "", "artist": "Typed", "version": 1})
    assert refused.status_code == 400
    assert 'value="Typed"' in refused.text
    assert songs.find(db, song) == found


def test_edits_never_undo_someone_elses(admin, member, db) -> None:
    song = add(admin, "Slwo Tide")
    form = f"/songs/{song}/details"
    fixed = {"title": "Slow Tide", "artist": "", "version": 0}
    assert admin.post(form, data=fixed).status_code == 303
    # Marco adds the artist on a page that still has the old title.
    old = {"title": "Slwo Tide", "artist": "Kestrel Row", "version": 0}
    late = member.post(form, data=old)
    assert late.status_code == 409
    assert "Someone changed this song" in late.text
    assert ">Slow Tide</h1>" in late.text
    assert 'value="Kestrel Row"' in late.text
    assert songs.find(db, song).title == "Slow Tide"
    # A mistake doesn't skip the check.
    empty = member.post(form, data={**old, "title": ""})
    assert version(empty.text, "details") == "0"
    both = {**old, "title": "Slow Tide", "version": version(late.text, "details")}
    assert member.post(form, data=both).status_code == 303
    found = songs.find(db, song)
    assert (found.title, found.artist) == ("Slow Tide", "Kestrel Row")


def test_renaming_to_a_title_another_song_has(member, db) -> None:
    first, second = add(member, "Slow Tide"), add(member, "Northbound")
    form = f"/songs/{second}/details"
    data = {"title": "slow tide!", "artist": "Mono Palace", "version": 0}
    asked = member.post(form, data=data)
    assert asked.status_code == 409
    assert "Is it already here?" in asked.text
    assert f'href="/songs/{first}"' in asked.text
    assert "Save it anyway" in asked.text
    assert songs.find(db, second).title == "Northbound"
    # Confirming one title doesn't cover another.
    third = add(member, "Radio Silence")
    other = {**data, "title": "Radio Silence", "warned": "slow tide!"}
    assert f'href="/songs/{third}"' in member.post(form, data=other).text
    assert member.post(form, data={**data, "warned": "slow tide!"}).status_code == 303
    # From then on, the song's own title isn't asked about again.
    again = {"title": "Slow Tide", "artist": "Kestrel Row", "version": 1}
    assert member.post(form, data=again).status_code == 303


def test_someone_elses_edit_is_shown_before_a_repeated_title(member) -> None:
    add(member, "Slow Tide")
    form = f"/songs/{add(member, 'Northbound')}/details"
    member.post(form, data={"title": "Northward", "artist": "", "version": 0})
    late = member.post(form, data={"title": "Slow Tide", "artist": "", "version": 0})
    assert "Someone changed this song" in late.text
    asked = member.post(form, data={"title": "Slow Tide", "artist": "", "version": 1})
    assert "Is it already here?" in asked.text
    assert version(asked.text, "details") == "1"


# Stages


def test_any_member_moves_songs_and_moves_are_recorded(admin, member, db) -> None:
    song = add(admin, "Slow Tide")
    move(member, song, "approved")
    move(member, song, "approved")  # a second tap changes nothing
    move(admin, song, "retired")
    moves = [tuple(m)[:3] for m in songs.list_moves(db, song)]
    assert moves == [
        ("anna", "approved", "retired"),
        ("marco", "proposed", "approved"),
    ]
    assert (
        "marco moved it from Proposed to Approved" in member.get(f"/songs/{song}").text
    )
    assert "Slow Tide" in member.get("/songs?stage=retired").text
    assert "Slow Tide" not in member.get("/songs").text


def test_unknown_songs_and_stages(member) -> None:
    song = add(member, "Slow Tide")
    for path, data in (
        ("move", {"stage": "approved"}),
        ("vote", {"choice": "yes"}),
        ("details", {"title": "x", "artist": "", "version": 0}),
        ("shared-note", {"note": "x", "version": 0}),
        ("personal-note", {"note": "x"}),
    ):
        assert member.post(f"/songs/99/{path}", data=data).status_code == 404
    assert member.get("/songs/99").status_code == 404
    assert member.get("/songs?stage=lost").status_code == 400
    lost = member.post(f"/songs/{song}/move", data={"stage": "lost"})
    assert lost.status_code == 400
    assert vote(member, song, "perhaps").status_code == 400


# Votes


def test_voting(browser, admin, member, db) -> None:
    song = add(admin, "Slow Tide")
    assert "1 song needs your vote" in member.get("/").text
    assert "Needs your vote" in member.get("/songs").text
    assert "waiting for your vote" in member.get("/account").text  # on every page
    assert "Waiting for you." in member.get(f"/songs/{song}").text
    assert "Waiting for marco." in admin.get(f"/songs/{song}").text
    reply = vote(member, song, "no", from_home="true")
    assert reply.headers["location"] == "/?done=voted"
    vote(member, song, "maybe")
    page = member.get(f"/songs/{song}").text
    assert "1 yes, 1 maybe, 0 no." in page
    assert "Everyone has voted." in page
    assert songs.find(db, song).stage == "proposed"  # votes never move a song
    assert "waiting for your vote" not in member.get("/account").text


def test_votes_close_and_survive_a_move(admin, member, db) -> None:
    song = add(admin, "Slow Tide")
    vote(member, song, "no")
    move(admin, song, "archived")
    late = vote(member, song, "yes")
    assert late.status_code == 409
    assert "no longer open for votes" in late.text
    move(admin, song, "proposed")
    assert songs.votes(db, song, member_id(db, "marco")).mine == "no"


def test_blocked_members_do_not_count(admin, member, db) -> None:
    song = add(admin, "Slow Tide")
    vote(member, song, "no")
    marco = member_id(db, "marco")
    admin.post(f"/members/{marco}/active", data={"value": "false"})
    result = songs.votes(db, song, member_id(db, "anna"))
    assert result.count == {"yes": 1, "maybe": 0, "no": 0}
    assert result.waiting_for == []


# Notes


def test_shared_notes_are_never_overwritten_unseen(admin, member, db) -> None:
    song = add(admin, "Slow Tide")
    form = f"/songs/{song}/shared-note"
    version = note_version(member.get(f"/songs/{song}").text)
    admin.post(form, data={"note": "Capo on 2\r\nfor Leo", "version": version})
    assert "Last changed by anna" in member.get(f"/songs/{song}").text
    # Marco still has the page from before Anna's change.
    late = member.post(form, data={"note": "Drop the chorus", "version": version})
    assert late.status_code == 409
    assert "anna changed the shared note" in late.text
    assert "Capo on 2\nfor Leo" in late.text
    assert "Drop the chorus</textarea>" in late.text
    assert songs.find(db, song).shared_note == "Capo on 2\nfor Leo"
    both = {"note": "Capo on 2. Drop the chorus", "version": note_version(late.text)}
    assert member.post(form, data=both).status_code == 303
    assert member.post(form, data=both).status_code == 303  # a double tap
    assert songs.find(db, song).note_version == 2
    assert songs.find(db, song).note_by == "marco"


def test_a_note_refused_for_its_length_does_not_skip_the_check(
    admin, member, db
) -> None:
    song = add(admin, "Slow Tide")
    form = f"/songs/{song}/shared-note"
    admin.post(form, data={"note": "Capo on 2", "version": 0})
    long = "x" * (songs.MAX_NOTE + 1)
    refused = member.post(form, data={"note": long, "version": 0})
    assert refused.status_code == 400
    assert long in refused.text
    again = {"note": "Shorter", "version": note_version(refused.text)}
    assert member.post(form, data=again).status_code == 409


def test_only_an_empty_field_erases(member, db) -> None:
    """A form that arrives without a field must not clear what it would replace."""
    marco = member_id(db, "marco")
    song = add(member, "Slow Tide", artist="Kestrel Row")
    member.add_passkey(label="Key")
    key = passkeys.list_passkeys(db, marco)[0]["id"]
    forms = {
        f"/songs/{song}/shared-note": ("note", {"version": 0}),
        f"/songs/{song}/personal-note": ("note", {}),
        f"/songs/{song}/details": ("artist", {"title": "Slow Tide", "version": 0}),
        "/account/instruments": ("other", {}),
        f"/account/passkeys/{key}/rename": ("label", {}),
    }

    def saved() -> list[str]:
        found = songs.find(db, song)
        return [
            found.shared_note,
            songs.personal_note(db, song, marco),
            found.artist,
            ", ".join(accounts.instruments(db, marco)),
            passkeys.list_passkeys(db, marco)[0]["label"],
        ]

    member.post(f"/songs/{song}/shared-note", data={"note": "Capo", "version": 0})
    member.post(f"/songs/{song}/personal-note", data={"note": "Mine"})
    member.post("/account/instruments", data={"other": "Kazoo"})
    full = ["Capo", "Mine", "Kestrel Row", "Kazoo", "Key"]
    assert saved() == full
    for path, (_, rest) in forms.items():
        assert member.post(path, data=rest).status_code == 400, path
        assert member.post(path, data={**rest, "x": "1"}).status_code == 400, path
    assert saved() == full
    for path, (field, rest) in forms.items():
        if path.endswith("shared-note"):
            rest = {"version": 1}
        assert member.post(path, data={**rest, field: ""}).status_code == 303, path
    assert saved() == [""] * 5


def test_notes_keep_their_spacing(member, db) -> None:
    song = add(member, "Slow Tide")
    chords = "\n    Am      F\n  Slow   tide\n\n\tG  \n"
    for kind, more in (("shared", {"version": 0}), ("personal", {})):
        data = {"note": chords.replace("\n", "\r\n"), **more}
        reply = member.post(f"/songs/{song}/{kind}-note", data=data)
        assert reply.status_code == 303
    assert songs.find(db, song).shared_note == chords
    assert songs.personal_note(db, song, member_id(db, "marco")) == chords
    page = member.get(f"/songs/{song}").text
    assert (
        page.count(f'font-mono whitespace-pre-wrap wrap-break-word">{chords}</p>') == 2
    )
    assert page.count('<textarea class="font-mono"') == 2
    # Browsers drop one line break after <textarea>, so there must be a spare one.
    assert page.count(f">\n{chords}</textarea>") == 2
    # Spaces alone are no note.
    member.post(f"/songs/{song}/shared-note", data={"note": " \r\n ", "version": 1})
    assert songs.find(db, song).shared_note == ""


def test_personal_notes_are_private(admin, member, db) -> None:
    song = add(admin, "Slow Tide")
    form = f"/songs/{song}/personal-note"
    member.post(form, data={"note": "Watch the <i>slide</i>"})
    assert "Watch the &lt;i&gt;slide" in member.get(f"/songs/{song}").text
    assert "Watch the" not in admin.get(f"/songs/{song}").text
    admin.post(form, data={"note": "Preset 12"})
    member.post(form, data={"note": " "})
    assert songs.personal_note(db, song, member_id(db, "marco")) == ""
    assert songs.personal_note(db, song, member_id(db, "anna")) == "Preset 12"


@pytest.mark.parametrize("sign", ["x", "\N{EURO SIGN}", CLEF])
def test_notes_are_measured_as_browsers_do(member, db, sign) -> None:
    """The longest note a browser lets you type is saved, and fits in a request."""
    form = f"/songs/{add(member, 'Slow Tide')}/personal-note"
    size = 2 if sign == CLEF else 1  # maxlength counts UTF-16 units
    note = sign * (songs.MAX_NOTE // size)
    assert member.post(form, data={"note": note}).status_code == 303
    assert songs.personal_note(db, 1, member_id(db, "marco")) == note
    assert member.post(form, data={"note": note + sign}).status_code == 400


def test_other_fields_are_measured_as_browsers_do(member) -> None:
    for title, status in ((CLEF * 100, 303), (CLEF * 101, 400)):
        reply = member.post("/songs/new", data={"title": title})
        assert reply.status_code == status
    for name, status in ((CLEF * 20, 303), (CLEF * 21, 400)):
        reply = member.post("/account/instruments", data={"other": name})
        assert reply.status_code == status
    accounts.clean_label(CLEF * 30)
    with pytest.raises(PortalError):
        accounts.clean_label(CLEF * 31)


# Home


def test_home_starts_with_songs_to_learn(admin, member) -> None:
    page = member.get("/").text
    assert "Choose what you play" in page
    assert "You have voted on every proposal" in page
    add(admin, "Northbound", stage="rehearsing")
    add(admin, "Radio Silence", stage="approved")
    member.post(
        "/account/instruments", data={"chosen": ["Bass", "Vocals"], "other": ""}
    )
    page = member.get("/").text
    assert "You play Bass, Vocals" in page
    assert "Northbound" in page
    assert "Radio Silence" not in page


def test_stages_in_the_code_and_the_database_match(tmp_path) -> None:
    migrate(tmp_path / "x.db")
    db = connect(tmp_path / "x.db")
    schema = {
        row["name"]: row["sql"] for row in db.execute("SELECT * FROM sqlite_schema")
    }
    db.close()
    for table, values in (("songs", songs.STAGES), ("votes", songs.CHOICES)):
        allowed = re.findall(r"IN \(([^)]*)\)", schema[table])[0]
        assert re.findall(r"\w+", allowed) == list(values)
