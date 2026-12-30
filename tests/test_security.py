"""Attacks the security review tried, and what stops them now."""

import asyncio
import resource
import struct
import subprocess
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from band_portal import accounts, band, cli, material, passwords
from band_portal.errors import PortalError
from band_portal.web import create_app, slow
from tests.conftest import ORIGIN, PASSWORD, Browser
from tests.test_login import member_id
from tests.test_material import stem, upload, wav


def current(browser: Browser, db) -> accounts.CurrentMember:
    session = accounts.find_session(db, browser.cookies["__Host-session"])
    assert session
    return session


# Keeping access


def test_a_lost_phone_is_signed_out_with_its_passkey(browser, member, db) -> None:
    passkey = member.add_passkey()
    assert "sign out everywhere else?" in member.get("/account").text
    phone = browser()
    assert phone.passkey_log_in(passkey).status_code == 200
    row = db.execute("SELECT id FROM passkeys WHERE label = '' ORDER BY id DESC")
    reply = member.post(f"/account/passkeys/{row.fetchone()[0]}/remove")
    assert "signed out everywhere else" in member.get(reply.headers["location"]).text
    assert not phone.is_signed_in()
    assert member.is_signed_in()


def test_missing_passkey_leaves_other_sessions_alone(browser, member) -> None:
    other = browser()
    assert other.log_in("marco").status_code == 303
    assert member.post("/account/passkeys/999/remove").status_code == 404
    assert other.is_signed_in()


def test_a_new_password_points_out_passkeys(member) -> None:
    def change() -> str:
        reply = member.post("/account/password", data={"password": PASSWORD})
        return member.get(reply.headers["location"]).text

    assert "passkeys still work" not in change()
    member.add_passkey()
    assert "passkeys still work" in change()


def test_password_notice_includes_passkey_added_during_hashing(
    member, browser, monkeypatch
):
    other = browser()
    assert other.log_in("marco").status_code == 303
    hash_password = passwords.hash_password

    def while_hashing(password):
        other.add_passkey()
        return hash_password(password)

    monkeypatch.setattr(passwords, "hash_password", while_hashing)
    reply = member.post("/account/password", data={"password": PASSWORD})
    assert "passkeys still work" in member.get(reply.headers["location"]).text


def test_a_password_alone_never_makes_an_admin(admin, member, db) -> None:
    path = f"/members/{member_id(db, 'marco')}/admin"
    refused = admin.post(path, data={"value": "true"})
    assert refused.status_code == 400
    assert "Ask marco to add one first" in refused.text
    assert not current(member, db).is_admin
    member.add_passkey()
    assert admin.post(path, data={"value": "true"}).status_code == 303
    assert current(member, db).can_manage


def test_blocked_member_cannot_be_promoted_from_a_stale_page(admin, member, db):
    member.add_passkey()
    path = f"/members/{member_id(db, 'marco')}"
    assert admin.post(f"{path}/active", data={"value": "false"}).status_code == 303
    reply = admin.post(f"{path}/admin", data={"value": "true"})
    assert reply.status_code == 400
    assert "Unblock marco first" in reply.text
    assert not db.execute(
        "SELECT is_admin FROM members WHERE username = 'marco'"
    ).fetchone()[0]


def test_blocking_an_admin_ends_the_role(admin, member, db) -> None:
    member.add_passkey()
    path = f"/members/{member_id(db, 'marco')}"
    assert "remove their admin role" in admin.get("/members").text
    admin.post(f"{path}/admin", data={"value": "true"})
    assert "remove their admin role" in admin.get("/members").text
    for value in ("false", "true"):
        admin.post(f"{path}/active", data={"value": value})
    row = db.execute("SELECT is_admin, is_active FROM members WHERE username = 'marco'")
    assert tuple(row.fetchone()) == (0, 1)


def test_unblocking_a_legacy_admin_restores_only_membership(admin, member, db):
    marco = member_id(db, "marco")
    db.execute("UPDATE members SET is_active = 0, is_admin = 1 WHERE id = ?", (marco,))
    assert (
        admin.post(f"/members/{marco}/active", data={"value": "true"}).status_code
        == 303
    )
    row = db.execute("SELECT is_active, is_admin FROM members WHERE id = ?", (marco,))
    assert tuple(row.fetchone()) == (1, 0)


def test_an_ended_sign_in_cannot_finish_what_it_started(admin, db) -> None:
    anna = current(admin, db)
    link = accounts.reset_from_server(db, "anna")
    for change in (
        lambda: accounts.invite(db, anna),
        lambda: band.save(db, anna, "Mine", "#ffffff", 0),
    ):
        with pytest.raises(PortalError, match="Only admins"):
            change()
    assert accounts.find_link(db, link)


# Wearing the server out


def test_the_length_cannot_be_sidestepped(browser) -> None:
    headers = {"content-length": "5", "transfer-encoding": "chunked"}
    reply = browser().post("/login", content=b"hello", headers=headers)
    assert reply.status_code == 411


def ask(app, path: str, receive, headers: tuple = ()) -> tuple[list[dict], float]:
    """Send a request whose body arrives however `receive` likes."""
    sent = []

    async def send(message) -> None:
        sent.append(message)

    given = {"host": "band.test", "origin": ORIGIN, "content-length": "1000"}
    given |= {"content-type": "application/x-www-form-urlencoded"} | dict(headers)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"name=x.bin&kind=attachment&expected=",
        "headers": [(k.encode(), v.encode()) for k, v in given.items()],
        "client": ("203.0.113.1", 1),
        "server": ("band.test", 443),
    }
    began = time.monotonic()
    asyncio.run(asyncio.wait_for(app(scope, receive, send), 10))
    return sent, time.monotonic() - began


def test_half_sent_forms_are_dropped(app, monkeypatch) -> None:
    monkeypatch.setattr(slow, "BODY_TIME", 0.3)

    async def trickle():  # a little at a time doesn't buy more time
        await asyncio.sleep(0.05)
        return {"type": "http.request", "body": b"a", "more_body": True}

    sent, took = ask(app, "/login", trickle)
    assert sent[0]["status"] == 400
    assert took < 5


def test_stalled_uploads_free_their_space(app, member, song, config, monkeypatch):
    monkeypatch.setattr(slow, "UPLOAD_PAUSE", 0.1)
    first = True

    async def stall():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"a", "more_body": True}
        await asyncio.Event().wait()

    cookie = ("cookie", f"__Host-session={member.cookies['__Host-session']}")
    sent, _took = ask(app, f"/uploads/{song}", stall, (cookie,))
    assert sent[0]["status"] == 400
    assert not material._reserved
    assert not list(config.files.iterdir())


def test_stalled_logo_is_an_interrupted_upload(app, admin, monkeypatch):
    monkeypatch.setattr(slow, "UPLOAD_PAUSE", 0.1)
    cookie = ("cookie", f"__Host-session={admin.cookies['__Host-session']}")
    sent, _ = ask(app, "/uploads/logo", asyncio.Event().wait, (cookie,))
    assert sent[0]["status"] == 400


def test_blocked_members_cannot_keep_uploading(app, member, song, db, monkeypatch):
    monkeypatch.setattr("band_portal.web.material.RECHECK", 0)
    count = 0

    async def endless():
        nonlocal count
        count += 1
        if count == 3:
            db.execute("DELETE FROM sessions")
        assert count < 10
        return {"type": "http.request", "body": b"a", "more_body": True}

    cookie = ("cookie", f"__Host-session={member.cookies['__Host-session']}")
    sent, _took = ask(app, f"/uploads/{song}", endless, (cookie,))
    assert sent[0]["status"] == 403
    assert not material._reserved


def test_a_crowd_of_logins_leaves_room_for_pages(browser, member, db) -> None:
    places = [passwords.queue() for _ in range(10)]
    for place in places:
        place.__enter__()
    try:
        assert browser().log_in("marco").status_code == 503
        assert not db.execute("SELECT 1 FROM throttle").fetchone()  # not a failure
        assert member.is_signed_in()
    finally:
        for place in places:
            place.__exit__(None, None, None)
    assert browser().log_in("marco").status_code == 303


@pytest.mark.parametrize("extension", ["mp3", "m4a"])
def test_debug_output_does_not_change_duration(tmp_path, monkeypatch, extension):
    recording = tmp_path / f"tone.{extension}"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1", recording],
        check=True,
    )
    monkeypatch.setenv("TINYTAG_DEBUG", "1")
    assert material._length(recording) == pytest.approx(1, abs=0.1)


@pytest.mark.parametrize("result", ["not a duration", "inf", "-1"])
def test_invalid_duration_does_not_lose_upload(
    member, song, db, monkeypatch, caplog, result
):
    monkeypatch.setattr(material, "MEASURE", f"print({result!r})")
    stem(member, song, "Bass")
    (file,) = material.list_files(db, song)
    assert file.seconds is None
    assert "Invalid recording duration" in caplog.text


def test_recordings_made_to_be_slow_are_given_up(member, song, db, monkeypatch):
    monkeypatch.setattr(material, "PARSE_TIME", 0.1)
    monkeypatch.setattr(material, "MEASURE", "import time; time.sleep(5)")
    before = time.monotonic()
    reply = upload(member, song, "x.wav", "stem", wav(), instrument="Bass")
    assert reply.status_code == 200
    assert time.monotonic() - before < 2
    (file,) = material.list_files(db, song)
    assert file.seconds is None


def test_duration_wait_counts_toward_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(material, "PARSE_TIME", 0.1)
    part = tmp_path / "recording.part"
    part.touch()
    with ThreadPoolExecutor(1) as pool, material._measuring:
        assert pool.submit(material._length, part).result(timeout=1) is None


@pytest.mark.parametrize("expired_before_launch", [True, False])
def test_duration_budget_includes_process_startup(
    tmp_path, monkeypatch, expired_before_launch
):
    now = 0
    processes = []
    launch = subprocess.Popen

    def slow_launch(*args, **kwargs):
        nonlocal now
        process = launch(*args, **kwargs)
        processes.append(process)
        now = 3
        return process

    monkeypatch.setattr(material, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(material, "PARSE_TIME", 0 if expired_before_launch else 2)
    monkeypatch.setattr(material, "MEASURE", "print(1)")
    monkeypatch.setattr(subprocess, "Popen", slow_launch)
    assert material._length(tmp_path / "recording.part") is None
    if expired_before_launch:
        assert not processes
    else:
        assert processes[0].returncode is not None


def test_full_measurement_queue_does_not_delay_uploads(member, song, db, caplog):
    slots = material._measurement_slots
    with slots, slots, slots:
        reply = upload(member, song, "x.wav", "stem", wav(), instrument="Bass")
    assert reply.status_code == 200
    assert "measurement queue full" in caplog.text
    (file,) = material.list_files(db, song)
    assert file.seconds is None


@pytest.mark.parametrize("distinct", [False, True])
def test_repeated_stem_names_are_numbered_once(
    member, song, db, config, monkeypatch, distinct
):
    for i in range(30):
        label = ""
        if distinct:
            label = ("Take" if i % 2 else "take") + "?" * i
        stem(member, song, "Bass", label=label)
    fit = Mock(wraps=material._fit_name)
    monkeypatch.setattr(material, "_fit_name", fit)
    files = material.list_files(db, song)
    with zipfile.ZipFile(
        BytesIO(b"".join(material.zip_stems(files, config.files)))
    ) as archive:
        base = "bass, take" if distinct else "bass"
        assert [name.casefold() for name in archive.namelist()] == [
            f"{base}.wav",
            *(f"{base} {i}.wav" for i in range(2, 31)),
        ]
    # One base name and at most one numbered candidate per file.
    assert fit.call_count <= 2 * len(files)


def chunk(kind: bytes, data: bytes) -> bytes:
    check = struct.pack(">I", zlib.crc32(kind + data))
    return struct.pack(">I", len(data)) + kind + data + check


@pytest.mark.parametrize("side", [10000, 20000])
def test_logo_above_decoder_limit_is_refused(admin, side):
    header = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
    picture = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", b"")
    assert admin.post("/uploads/logo?expected=", content=picture).status_code == 415


@pytest.mark.parametrize("decoy", [b"teSt", b"IHDR"])
def test_a_logo_cannot_hide_its_size(admin, db, decoy) -> None:
    def size(side: int) -> bytes:
        return struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)

    pixels = zlib.compress((b"\0" + bytes(250)) * 2000)
    picture = b"\x89PNG\r\n\x1a\n" + chunk(decoy, size(10)) + chunk(b"IHDR", size(2000))
    picture += chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    reply = admin.post("/uploads/logo?expected=", content=picture)
    assert reply.status_code == 415
    assert band.find(db).logo is None


# Strange input


def test_nested_passkey_answers_are_refused(browser) -> None:
    data = "W1tb" * 10_000  # [[[ and so on
    body = {"rawId": "AAAA", "response": {"clientDataJSON": data}}
    assert browser().post("/passkeys/login", json=body).status_code == 401


def test_half_an_emoji_in_a_name() -> None:
    assert accounts.clean_label("a\ud800") == "a?"


def test_failures_keep_the_security_headers(config, monkeypatch, db) -> None:
    def fail(*_args) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(accounts, "log_in", fail)
    app = create_app(config)
    browser = Browser(app)
    browser._transport.raise_server_exceptions = False  # ty: ignore[missing-attribute]
    reply = browser.log_in("anna")
    assert reply.status_code == 500
    assert reply.text == "That didn't work."
    assert "default-src 'none'" in reply.headers["content-security-policy"]
    assert reply.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("host", "forwarded"),
    [
        ("192.0.2.1", "192.0.2.1:1234"),
        ("2001:db8::1", "[2001:db8::1]:1234"),
        ("2001:db8::1", "2001:db8::1"),
    ],
)
def test_forwarded_client_matches_with_or_without_port(
    browser, caplog, host, forwarded
):
    browser(host).get("/login", headers={"x-forwarded-for": f"{forwarded}, 192.0.2.2"})
    assert not caplog.records


def test_an_unknown_proxy_is_pointed_out_once(app, browser, caplog) -> None:
    visitor = browser("172.17.0.1")
    visitor.get("/login", headers={"x-forwarded-for": "172.17.0.1"})  # believed
    assert not caplog.records
    for _ in range(2):
        visitor.get("/login", headers={"x-forwarded-for": "172.17.0.10"})
    (record,) = caplog.records
    assert "172.17.0.1" in record.getMessage()


def test_file_limit_is_only_raised_and_failure_is_nonfatal(monkeypatch, caplog):
    def reject(_key, _limits):
        raise ValueError("unsupported limit")

    monkeypatch.setattr(resource, "setrlimit", reject)
    monkeypatch.setattr(resource, "getrlimit", lambda _: (100000, 100000))
    cli.raise_file_limit()
    assert not caplog.records
    monkeypatch.setattr(resource, "getrlimit", lambda _: (256, resource.RLIM_INFINITY))
    cli.raise_file_limit()
    assert "unsupported limit" in caplog.text
