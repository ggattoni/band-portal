"""Uploading, opening, changing and deleting a song's files."""

import asyncio
import html
import io
import json
import os
import re
import sqlite3
import wave
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from band_portal import material
from band_portal.accounts import DAY
from band_portal.config import Config, ConfigError, make_config
from band_portal.errors import PortalError
from band_portal.web import MAX_BODY, create_app
from tests.conftest import ORIGIN, Browser
from tests.test_songs import add


def wav(seconds: float = 1, *, rate: int = 1000) -> bytes:
    """Make a silent recording."""
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(1)
        file.setframerate(rate)
        file.writeframes(b"\x80" * int(seconds * rate))
    return out.getvalue()


def upload(
    browser: Browser, song: int, name: str, kind: str, data: bytes = b"data", **more
):
    query = {"name": name, "kind": kind, **more}
    return browser.post(f"/uploads/{song}", params=query, content=data)


def stem(browser: Browser, song: int, instrument: str, data: bytes = b"", **more):
    data = data or wav()
    reply = upload(browser, song, "x.wav", "stem", data, instrument=instrument, **more)
    assert reply.status_code == 200, reply.text


def names(db: sqlite3.Connection, song: int, *, deleted: bool = False) -> list[str]:
    return [file.title for file in material.list_files(db, song, deleted=deleted)]


def on_disk(config: Config) -> int:
    return len(list(config.files.iterdir())) if config.files.exists() else 0


# Uploading


def test_retry_after_commit(member, db, song, config):
    first = upload(member, song, "a.txt", "attachment").json()["id"]

    def replace(name):
        return upload(
            member, song, name, "attachment", upload_id="a" * 32, replaces=first
        )

    saved = replace("b.txt")
    assert saved.status_code == 200
    retry = replace("b.txt")
    assert retry.status_code == 200 and retry.json() == saved.json()
    assert names(db, song) == ["b.txt"]
    assert on_disk(config) == 2
    assert replace("c.txt").status_code == 409
    upload(member, song, "b.txt", "attachment", upload_id="b" * 32)
    assert names(db, song) == ["b.txt", "b.txt"]


@pytest.mark.parametrize("instrument,label", [("Guitar", "live"), ("Bass", "solo")])
def test_retry_cannot_silently_change_part(member, song, db, instrument, label):
    stem(member, song, "Bass", label="live", upload_id="d" * 32)
    reply = upload(
        member,
        song,
        "x.wav",
        "stem",
        wav(),
        instrument=instrument,
        label=label,
        upload_id="d" * 32,
    )
    assert reply.status_code == 409
    assert names(db, song) == ["Bass, live"]


def test_overlapping_retries(member, song, config, monkeypatch):
    original = material.add

    def send():
        return upload(member, song, "a.txt", "attachment", upload_id="c" * 32)

    def finish(*args):
        monkeypatch.setattr(material, "add", original)
        first = send()
        result = original(*args)
        assert str(result) == first.json()["id"]
        return result

    monkeypatch.setattr(material, "add", finish)
    assert send().status_code == 200
    assert on_disk(config) == 1


@pytest.mark.parametrize("change", ["revoke", "demote"])
def test_upload_rechecks_access(member, admin, song, config, db, monkeypatch, change):
    old = upload(member, song, "a.txt", "attachment").json()["id"]
    original = material.add

    def finish(*args):
        if change == "revoke":
            db.execute("DELETE FROM sessions")
        else:
            db.execute("UPDATE members SET is_admin = 0")
        return original(*args)

    monkeypatch.setattr(material, "add", finish)
    reply = upload(admin, song, "b.txt", "attachment", replaces=old)
    assert reply.status_code == 403
    assert names(db, song) == ["a.txt"]
    assert on_disk(config) == 1


def test_disk_work_off_event_loop(member, song, monkeypatch):
    usage = material.shutil.disk_usage

    def check(path):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        return usage(path)

    monkeypatch.setattr(material.shutil, "disk_usage", check)
    assert upload(member, song, "a.txt", "attachment").status_code == 200


def test_missing_trash_file(member, song, db, config):
    upload(member, song, "take.wav", "stem", instrument="Bass")
    file = material.recent(db, 1)[0]
    member.post(f"/files/{file.id}/delete")
    (config.files / file.stored).unlink()
    reply = member.post(f"/files/{file.id}/restore")
    assert reply.status_code == 404 and "missing" in reply.text
    assert not names(db, song)
    assert "take.wav" in reply.text and "1 KB" in reply.text


@pytest.mark.parametrize(
    "lengths,odd", [((10, 10.4, 10.8), (0, 2)), ((10, 10.4, 10.4, 10.8, 19), (0, 3, 4))]
)
def test_overlapping_lengths(member, song, db, lengths, odd):
    for seconds in lengths:
        stem(member, song, "Bass", wav(seconds))
    files = material.list_files(db, song)
    assert material.odd_lengths(files) == {files[i].id for i in odd}


def test_part_requires_a_single_instrument(member, song, db):
    reply = upload(member, song, "x.wav", "stem", instrument="Piano, left")
    assert reply.status_code == 400
    assert not names(db, song)


def test_files_are_kept_exactly(member, db, config, song) -> None:
    data = wav(3)
    assert upload(member, song, "Mix.wav", "reference", data).status_code == 200
    file = material.reference(db, song)
    assert file
    assert (file.name, file.size, file.seconds) == ("Mix.wav", len(data), 3)
    assert (file.added_by, file.video) == ("marco", None)
    assert (config.files / file.stored).read_bytes() == data
    reply = member.get(f"/files/{file.id}")
    assert reply.content == data
    assert reply.headers["content-type"] == "audio/wav"
    assert reply.headers["cache-control"] == "no-store"
    # Players skip around in a recording.
    part = member.get(f"/files/{file.id}", headers={"range": "bytes=4-7"})
    assert (part.status_code, part.content) == (206, data[4:8])


def test_strangers_are_stopped_before_their_file_is_read(app, browser, config) -> None:
    def body():
        yield b"x"
        raise AssertionError("the body was read")

    size = {"content-length": "1000000"}
    reply = browser().post("/uploads/1?name=a&kind=stem", content=body(), headers=size)
    assert reply.headers["location"] == "/login"
    assert on_disk(config) == 0


@pytest.mark.parametrize(
    ("name", "kind", "more", "status"),
    [
        ("song.aiff", "reference", {}, 415),
        ("song.pdf", "stem", {"instrument": "Bass"}, 415),
        ("song.wav", "sheet", {}, 415),
        ("song.wav", "stem", {}, 400),
        ("song.wav", "stem", {"instrument": "x" * 41}, 400),
        ("song.wav", "stem", {"instrument": "Bass", "label": "x" * 61}, 400),
        ("song.wav", "poem", {}, 400),
        ("song.wav", "stem", {"instrument": "Bass", "replaces": 9}, 404),
    ],
)
def test_refused_files_leave_nothing(
    member, db, config, song, name, kind, more, status
) -> None:
    reply = upload(member, song, name, kind, **more)
    assert reply.status_code == status
    assert reply.json()["error"]
    assert upload(member, 99, "a.txt", "attachment").status_code == 404
    assert upload(member, song, "a.txt", "attachment", b"").status_code == 400
    assert names(db, song) == []
    assert on_disk(config) == 0


def test_size_limits(member, db, tmp_path, song, app) -> None:
    app.state.config = config = make_config(ORIGIN, tmp_path, "1")
    small = Browser(create_app(config))
    small.cookies = member.cookies
    limit = 1024 * 1024
    assert upload(small, song, "a", "attachment", b"x" * limit).status_code == 200
    late = upload(small, song, "a", "attachment", b"x" * (limit + 1))
    assert (late.status_code, late.json()["error"]) == (413, "That's too large.")
    # Everything else keeps its small limit.
    note = {"note": "x" * MAX_BODY}
    assert small.post(f"/songs/{song}/personal-note", data=note).status_code == 413
    for wrong in ("0", "-1", "1.5", "lots"):
        with pytest.raises(ConfigError):
            make_config(ORIGIN, tmp_path, wrong)


def test_a_full_disk_refuses_uploads(member, config, song, monkeypatch) -> None:
    monkeypatch.setattr(material, "SPARE_SPACE", 2**70)
    assert upload(member, song, "a.txt", "attachment").status_code == 507
    assert on_disk(config) == 0


def test_uploads_share_the_free_space(member, db, config, song, monkeypatch) -> None:
    mb = 1024 * 1024
    free = material.SPARE_SPACE + 3 * mb
    monkeypatch.setattr(
        material.shutil, "disk_usage", lambda _: SimpleNamespace(free=free)
    )
    add_file = material.add

    def add_while_another_starts(*args):
        """Start another upload before this one is finished."""
        with pytest.raises(PortalError, match="almost full"):
            material.reserve(config.files, 2 * mb).__enter__()
        with material.reserve(config.files, mb):
            return add_file(*args)

    monkeypatch.setattr(material, "add", add_while_another_starts)
    two = b"x" * 2 * mb
    assert upload(member, song, "a", "attachment", two).status_code == 200
    # Finished and refused uploads give their space back.
    assert upload(member, song, "b", "attachment", two).status_code == 200
    assert upload(member, song, "c", "attachment", two * 2).status_code == 507
    with material.reserve(config.files, 3 * mb):
        assert upload(member, song, "d", "attachment").status_code == 507
    assert names(db, song) == ["a", "b"]


def test_ids_are_never_used_again(member, db, config, song) -> None:
    upload(member, song, "private.txt", "attachment")
    old = material.recent(db, 1)[0].id
    member.post(f"/files/{old}/delete")
    db.execute("UPDATE files SET deleted_at = 0")
    material.empty_trash(db, config.files)
    upload(member, song, "other.txt", "attachment")
    assert material.recent(db, 1)[0].id != old
    assert member.get(f"/files/{old}").status_code == 404


def test_an_interrupted_upload_leaves_nothing(member, config, song, monkeypatch):
    def fail(*_) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(material, "_insert", fail)
    with pytest.raises(sqlite3.OperationalError):
        upload(member, song, "a.txt", "attachment")
    assert on_disk(config) == 0


@pytest.mark.parametrize(
    ("name", "clean"),
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\music\\Mix.wav", "Mix.wav"),
        ("a\r\nb\x00.wav", "ab.wav"),
        ("...", "file"),
        ("CON.wav", "_CON.wav"),
        ("aux.take.mp3", "_aux.take.mp3"),
        ("lPt9.pdf", "_lPt9.pdf"),
        ("???.wav", "file.wav"),
        ("", "file"),
        ("Però così.wav", "Però così.wav"),
        ("x" * 300 + ".wav", "x" * 196 + ".wav"),
    ],
)
def test_names_are_safe(name, clean) -> None:
    assert material.clean_name(name) == clean


def test_replacement_id_bounds(member, song) -> None:
    for bad in (0, 2**63):
        assert member.get(f"/songs/{song}/add?replaces={bad}").status_code == 400
        reply = upload(member, song, "notes.txt", "attachment", replaces=bad)
        assert reply.status_code == 400


# Opening


def test_only_known_formats_open_in_the_browser(member, db, song) -> None:
    page = b"<script>alert(1)</script>"
    for name, kind in (
        ("page.html", "attachment"),
        ("drawing.svg", "attachment"),
        ("notes.pdf", "attachment"),
        ("score.xml", "sheet"),
    ):
        assert upload(member, song, name, kind, page).status_code == 200
        file = material.recent(db, 1)[0]
        reply = member.get(f"/files/{file.id}")
        assert reply.headers["content-type"] == "application/octet-stream"
        assert reply.headers["content-disposition"].startswith("attachment")
        assert reply.headers["x-content-type-options"] == "nosniff"
    upload(member, song, "bass.pdf", "sheet", page)
    file = material.recent(db, 1)[0]
    reply = member.get(f"/files/{file.id}")
    assert reply.headers["content-type"] == "application/pdf"
    assert reply.headers["content-disposition"].startswith("inline")
    saved = member.get(f"/files/{file.id}?download=true")
    assert saved.headers["content-disposition"].startswith("attachment")


def test_a_missing_file_is_explained(member, db, config, song) -> None:
    upload(member, song, "a.txt", "attachment")
    [path] = config.files.iterdir()
    path.unlink()
    reply = member.get(f"/files/{material.recent(db, 1)[0].id}")
    assert reply.status_code == 404
    assert "missing on the server" in reply.text


def test_zip_keeps_both_sides_of_separators(member, song) -> None:
    stem(member, song, "Guitar/Vocals", label=r"Intro\Outro")
    stem(member, song, "Guitar-Vocals", label="Intro-Outro")
    reply = member.get(f"/songs/{song}/stems.zip")
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        assert archive.namelist() == [
            "Guitar-Vocals, Intro-Outro.wav",
            "Guitar-Vocals, Intro-Outro 2.wav",
        ]


def test_zip_portable_names(member) -> None:
    song = add(member, "AC/DC")
    for _ in range(2):
        stem(member, song, "琴" * 40, label="曲" * 60)
    reply = member.get(f"/songs/{song}/stems.zip")
    assert "AC-DC%20stems.zip" in reply.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        first, second = archive.namelist()
        assert first != second
        assert all(
            n.endswith(".wav") and len(n.encode()) <= 255 for n in (first, second)
        )


def test_stems_download_as_a_zip(member, db, config, song) -> None:
    assert member.get(f"/songs/{song}/stems.zip").status_code == 404
    loud = wav(2)
    stem(member, song, "Guitar", loud, label="solo")
    stem(member, song, "Guitar", label="Solo")
    stem(member, song, "Bass")
    upload(member, song, "Mix.wav", "reference", wav())
    reply = member.get(f"/songs/{song}/stems.zip")
    assert "Slow%20Tide%20stems.zip" in reply.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(reply.content)) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == [
            "Bass.wav",
            "Guitar, solo.wav",
            "Guitar, Solo 2.wav",
        ]
        assert archive.read("Guitar, solo.wav") == loud


# The song page and home


def test_own_parts_come_first(member, song) -> None:
    for instrument in ("Drums", "bass", "Violin"):  # any spelling matches
        stem(member, song, instrument)
    upload(member, song, "score.pdf", "sheet")
    member.post("/account/instruments", data={"chosen": ["Bass"], "other": ""})
    page = member.get(f"/songs/{song}").text
    own, others = page.split("Other stems")
    assert ">Bass</p>" in own.split("Your parts")[1]
    assert ">Drums</p>" not in own
    assert ">Drums</p>" in others
    assert ">Full score</p>" in others
    assert "Download all 3 stems" in page


def test_home_shows_own_parts_and_new_files(admin, member) -> None:
    song = add(admin, "Northbound", stage="rehearsing")
    member.post("/account/instruments", data={"chosen": ["Bass"], "other": ""})
    assert "Nothing for Bass yet" in member.get("/").text
    stem(admin, song, "Bass", label="live")
    page = member.get("/").text
    assert "Bass, live stem" in page
    assert "Recently added" in page
    assert "Added by anna" in page


def test_material_reads_do_not_scale_per_song(admin, member, monkeypatch):
    from band_portal.web import dependencies

    member.post("/account/instruments", data={"chosen": ["Bass"], "other": ""})
    for title in ("Northbound", "Southbound", "Eastbound"):
        song = add(admin, title, stage="rehearsing")
        stem(admin, song, "Bass")
    queries = []
    connect = dependencies.connect

    def trace(path):
        db = connect(path)
        db.set_trace_callback(queries.append)
        return db

    monkeypatch.setattr(dependencies, "connect", trace)
    for path in ("/", f"/songs/{song}"):
        queries.clear()
        assert member.get(path).status_code == 200
        assert sum("FROM files JOIN songs" in q for q in queries) <= 2


def test_stems_of_another_length_are_pointed_out(member, db, song) -> None:
    def odd() -> list[str]:
        files = material.list_files(db, song)
        return [f.title for f in files if f.id in material.odd_lengths(files)]

    stem(member, song, "Bass", wav(10))
    assert odd() == []
    stem(member, song, "Drums", wav(12))
    assert odd() == ["Bass", "Drums"]  # no telling which one is wrong
    stem(member, song, "Guitar", wav(10.2))
    assert odd() == ["Drums"]
    stem(member, song, "Vocals", b"not a recording")  # its length is unknown
    assert odd() == ["Drums"]
    assert member.get(f"/songs/{song}").text.count("Its length differs") == 1


# Changing


def test_only_the_uploader_or_an_admin_changes_a_file(
    admin, member, other, db, song
) -> None:
    stem(member, song, "Bass")
    upload(member, song, "Mix.wav", "reference", wav())
    bass, mix = (material.list_files(db, song)[i].id for i in (1, 0))
    data = {"instrument": "Drums", "label": "", "version": 0}
    assert other.post(f"/files/{bass}/edit", data=data).status_code == 403
    assert other.post(f"/files/{bass}/delete").status_code == 403
    assert other.get(f"/songs/{song}/add?replaces={bass}").status_code == 403
    taken = upload(other, song, "y.wav", "stem", instrument="Bass", replaces=bass)
    assert taken.status_code == 403
    assert upload(other, song, "Mine.wav", "reference", replaces=mix).status_code == 403
    assert f"/files/{bass}/delete" not in other.get(f"/songs/{song}").text
    assert f"/files/{bass}/delete" in admin.get(f"/songs/{song}").text
    assert admin.post(f"/files/{bass}/delete").status_code == 303
    assert other.post(f"/files/{bass}/restore").status_code == 403
    assert member.post(f"/files/{bass}/restore").status_code == 303
    # Like everything only admins do, it takes a passkey.
    db.execute("UPDATE sessions SET method = 'password'")
    assert admin.post(f"/files/{bass}/delete").status_code == 403
    assert admin.post(f"/files/{mix}/delete").status_code == 403


def test_corrections_never_undo_someone_elses(admin, member, db, song) -> None:
    stem(member, song, "Bas")
    form = f"/files/{material.recent(db, 1)[0].id}/edit"
    first = {"instrument": "bass", "label": "", "version": 0}
    assert admin.post(form, data=first).status_code == 303
    assert names(db, song) == ["Bass"]
    assert admin.post(form, data=first).status_code == 303  # a double tap
    old = {"instrument": "Bas", "label": "live", "version": 0}
    late = member.post(form, data=old)
    assert late.status_code == 409
    assert "now “Bass”" in late.text
    assert 'value="live"' in late.text
    assert names(db, song) == ["Bass"]
    again = {**old, "instrument": "Bass", "version": 1}
    assert 'name="version" value="1"' in late.text
    assert member.post(form, data=again).status_code == 303
    assert names(db, song) == ["Bass, live"]
    # Leaving a field out changes nothing.
    assert member.post(form, data={"version": 2, "label": ""}).status_code == 400
    assert names(db, song) == ["Bass, live"]


@pytest.mark.parametrize("during_upload", [False, True])
def test_replacement_respects_corrections(
    member, admin, db, song, config, monkeypatch, during_upload
) -> None:
    stem(member, song, "Bas")
    old = material.recent(db, 1)[0]

    def correct():
        data = {"instrument": "Bass", "label": "live", "version": old.version}
        assert admin.post(f"/files/{old.id}/edit", data=data).status_code == 303

    if during_upload:
        add_file = material.add

        def finish(*args):
            correct()
            return add_file(*args)

        monkeypatch.setattr(material, "add", finish)
    else:
        correct()
    reply = upload(
        member,
        song,
        "new.wav",
        "stem",
        wav(),
        instrument="Bas",
        replaces=old.id,
        version=old.version,
    )
    assert reply.status_code == 409
    assert names(db, song) == ["Bass, live"]
    assert not names(db, song, deleted=True)
    assert on_disk(config) == 1
    page = member.get(f"/songs/{song}/add?replaces={old.id}").text
    match = re.search(r'data-old="([^"]+)"', page)
    assert match
    assert json.loads(html.unescape(match[1]))["version"] == 1


def test_replacing_keeps_the_old_file_in_the_trash(member, db, song) -> None:
    stem(member, song, "Bass")
    old = material.recent(db, 1)[0].id
    page = member.get(f"/songs/{song}/add?replaces={old}").text
    assert "takes the place of" in page
    assert upload(member, song, "a.txt", "attachment", replaces=old).status_code == 400
    stem(member, song, "Bass", wav(2), replaces=old, version=0)
    assert names(db, song) == names(db, song, deleted=True) == ["Bass"]
    assert material.recent(db, 1)[0].seconds == 2
    # Files of other songs can't be replaced from here.
    elsewhere = add(member, "Northbound")
    new = material.recent(db, 1)[0].id
    reply = upload(member, elsewhere, "x.wav", "stem", instrument="Bass", replaces=new)
    assert reply.status_code == 404


def reference_form(browser: Browser, song: int):
    page = browser.get(f"/songs/{song}/add").text
    match = re.search(r'data-reference="(\d+)"', page)
    assert match
    track = int(match[1])
    revision = re.search(r'data-reference-version="(\d+)"', page)
    assert revision
    version = int(revision[1])

    def send(name: str):
        if track:
            return upload(
                browser, song, name, "reference", wav(), replaces=track, version=version
            )
        return upload(browser, song, name, "reference", wav(), version=version)

    return send


@pytest.mark.parametrize("during_upload", [False, True])
def test_restore_protects_download_from_stale_upload(
    member, song, db, monkeypatch, during_upload
):
    upload(member, song, "Old.wav", "reference", wav())
    track = material.recent(db, 1)[0]
    db.execute("UPDATE files SET video = 'abcdefghijk' WHERE id = ?", (track.id,))
    member.post(f"/files/{track.id}/delete")
    send = reference_form(member, song)

    def restore():
        assert member.post(f"/files/{track.id}/restore").status_code == 303

    if during_upload:
        add_file = material.add

        def finish(*args):
            monkeypatch.setattr(material, "add", add_file)
            restore()
            return add_file(*args)

        monkeypatch.setattr(material, "add", finish)
    else:
        restore()
    assert send("Late.wav").status_code == 409
    assert names(db, song) == ["Old.wav"]
    assert reference_form(member, song)("Fresh.wav").status_code == 200


@pytest.mark.parametrize("existing", [False, True])
def test_stale_reference_form_cannot_replace_a_new_upload(member, db, song, existing):
    if existing:
        upload(member, song, "First.wav", "reference")
    send = reference_form(member, song)
    assert send("New.wav").status_code == 200
    reply = send("Late.wav")
    assert reply.status_code == 409
    assert names(db, song) == ["New.wav"]


@pytest.mark.parametrize("existing", [False, True])
def test_overlapping_references_keep_the_first_to_finish(
    member, db, config, song, monkeypatch, existing
) -> None:
    if existing:
        assert upload(member, song, "Old.wav", "reference").status_code == 200
    send = reference_form(member, song)
    add_file = material.add

    def finish_second_upload(*args):
        monkeypatch.setattr(material, "add", add_file)
        assert send("Fast.wav").status_code == 200
        return add_file(*args)

    monkeypatch.setattr(material, "add", finish_second_upload)
    reply = send("Slow.wav")
    assert reply.status_code == 409
    assert names(db, song) == ["Fast.wav"]
    assert names(db, song, deleted=True) == (["Old.wav"] if existing else [])
    assert on_disk(config) == 1 + existing


def test_reference_added_then_deleted_during_upload(member, other, song, monkeypatch):
    send = reference_form(member, song)
    add_file = material.add

    def finish(*args):
        monkeypatch.setattr(material, "add", add_file)
        reply = reference_form(other, song)("Temporary.wav")
        assert other.post(f"/files/{reply.json()['id']}/delete").status_code == 303
        return add_file(*args)

    monkeypatch.setattr(material, "add", finish)
    assert send("Late.wav").status_code == 409
    assert reference_form(member, song)("Fresh.wav").status_code == 200


def test_part_names_visible(member, song):
    for name in ("Clean.wav", "Distorted.wav"):
        reply = upload(member, song, name, "stem", instrument="Guitar")
        assert reply.status_code == 200
    page = member.get(f"/songs/{song}").text
    assert "Clean.wav" in page and "Distorted.wav" in page


def test_a_song_has_one_reference_track(member, db, song) -> None:
    for name in ("One.wav", "Two.wav"):
        send = reference_form(member, song)
        assert send(name).status_code == 200
    assert names(db, song) == ["Two.wav"]
    [one] = material.list_files(db, song, deleted=True)
    refused = member.post(f"/files/{one.id}/restore")
    assert refused.status_code == 409
    assert "another reference track" in refused.text
    member.post(f"/files/{material.recent(db, 1)[0].id}/delete")
    assert member.post(f"/files/{one.id}/restore").status_code == 303
    assert names(db, song) == ["One.wav"]


def test_the_trash_is_emptied_after_30_days(member, db, config, song) -> None:
    for name in ("old.txt", "new.txt", "kept.txt"):
        upload(member, song, name, "attachment")
    old, new, _ = material.list_files(db, song)
    for file in (old, new):
        member.post(f"/files/{file.id}/delete")
    assert member.get(f"/files/{old.id}").status_code == 404
    assert "Removed for good in 30 days" in member.get(f"/songs/{song}").text
    db.execute(
        "UPDATE files SET deleted_at = deleted_at - ? WHERE id = ?",
        (30 * DAY, old.id),
    )
    material.empty_trash(db, config.files)
    assert names(db, song, deleted=True) == ["new.txt"]
    assert names(db, song) == ["kept.txt"]
    assert not (config.files / old.stored).exists()
    assert on_disk(config) == 2


def test_cleanup_rechecks_after_restore(member, db, config, song):
    upload(member, song, "notes.txt", "attachment")
    [file] = material.list_files(db, song)
    db.execute("UPDATE files SET deleted_at = 0")

    def restored_before_lock(statement):
        if statement == "BEGIN IMMEDIATE":
            db.set_trace_callback(None)
            db.execute("UPDATE files SET deleted_at = NULL")

    db.set_trace_callback(restored_before_lock)
    material.empty_trash(db, config.files)
    assert (config.files / file.stored).exists()
    assert material.find(db, file.id) == file


def test_directory_sync_failure_rolls_back(member, db, config, song, monkeypatch):
    config.files.mkdir()
    sync = os.fsync

    def fail_directory(fd):
        if os.path.samestat(os.fstat(fd), config.files.stat()):
            raise OSError("directory sync failed")
        sync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory)
    with pytest.raises(OSError, match="directory sync failed"):
        upload(member, song, "notes.txt", "attachment")
    assert not material.list_files(db, song)
    assert on_disk(config) == 0


def test_a_file_that_cannot_be_deleted_does_not_affect_others(
    member, db, config, song, monkeypatch, caplog
) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        upload(member, song, name, "attachment")
    first, stuck, last = material.list_files(db, song)
    for file in (first, stuck, last):
        member.post(f"/files/{file.id}/delete")
    db.execute("UPDATE files SET deleted_at = deleted_at - ?", (30 * DAY,))
    unlink = Path.unlink

    def fail(path: Path, missing_ok: bool = False) -> None:
        if path.name == stuck.stored:
            raise PermissionError(path)
        unlink(path, missing_ok)

    def left() -> list[str]:
        return [row["name"] for row in db.execute("SELECT name FROM files")]

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail)
        material.empty_trash(db, config.files)
    assert "couldn't be deleted" in caplog.text
    assert left() == ["b.txt"]
    assert [path.name for path in config.files.iterdir()] == [stuck.stored]
    # Its time is over, even while it's still there.
    assert member.post(f"/files/{stuck.id}/restore").status_code == 404
    assert "b.txt" not in member.get(f"/songs/{song}").text
    # Stopped after deleting the file, but before the database knew.
    (config.files / stuck.stored).unlink()
    material.empty_trash(db, config.files)
    assert left() == []


def test_upload_is_marked_until_commit(member, db, config, song, monkeypatch) -> None:
    rename = Path.rename

    def check_marker(part, stored):
        assert stored.with_suffix(".pending").exists()
        return rename(part, stored)

    monkeypatch.setattr(Path, "rename", check_marker)
    stem(member, song, "Bass")
    assert on_disk(config) == 1


def test_restart_recovers_pending_files(app, config, member, db, song):
    stem(member, song, "Bass")
    [file] = material.list_files(db, song)
    member.post(f"/files/{file.id}/delete")
    kept = config.files / file.stored
    kept.with_suffix(".pending").touch()
    orphan = material.new_part(config.files).with_suffix("")
    orphan.write_bytes(b"not committed")
    orphan.with_suffix(".pending").touch()
    with TestClient(app):
        assert list(config.files.iterdir()) == [kept]


def test_leftovers_are_removed_when_the_portal_starts(app, config) -> None:
    config.files.mkdir()
    (config.files / "abc.part").write_text("half")
    (config.files / "work.part").mkdir()
    (config.files / "work.part/song.m4a").write_text("half")
    (config.files / "complete").write_text("kept, even if the database lacks it")
    with TestClient(app):
        assert [path.name for path in config.files.iterdir()] == ["complete"]


def test_the_page_lists_the_real_formats(member, song) -> None:
    page = member.get(f"/songs/{song}/add").text
    assert ".musicxml" in page
    assert "up to 200 MB each" in page
    assert re.search(r'data-max="209715200"', page)
