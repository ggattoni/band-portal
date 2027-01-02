"""Signing in, passkeys, and what must not work."""

import html
import re
import sqlite3
import time
from datetime import UTC, datetime

import pytest
from fastapi.routing import iter_route_contexts

from band_portal import accounts, passkeys, passwords, throttle
from band_portal.web.responses import format_day
from tests.authenticator import USER_PRESENT, Authenticator
from tests.conftest import ORIGIN, PASSWORD, link_in

OTHER_PASSWORD = "seven quiet lanterns drift"


def age_sessions(db: sqlite3.Connection, seconds: int) -> None:
    db.execute(
        "UPDATE sessions SET authenticated_at = authenticated_at - ?", (seconds,)
    )


def member_id(db: sqlite3.Connection, username: str) -> int:
    row = db.execute("SELECT id FROM members WHERE username = ?", (username,))
    return row.fetchone()[0]


# Every page


def list_routes(app) -> list[tuple[str, str]]:
    """List every method and path, including those in included routers."""
    return [
        (method, route.path)
        for route in iter_route_contexts(app.routes)
        for method in route.methods or ()
        if route.path
    ]


@pytest.mark.parametrize("number", ["0", "-1", str(2**63), "9" * 5000, "x"])
def test_impossible_ids_are_not_found(app, admin, number) -> None:
    """A link can contain numbers that SQLite can't hold."""
    found = [(method, path) for method, path in list_routes(app) if "_id}" in path]
    assert len(found) == 36
    data = {"title": "x", "artist": "", "note": "x", "version": 0, "label": "x"}
    data |= {"stage": "approved", "choice": "yes", "value": "true", "instrument": ""}
    data |= {"text": "x", "to": "1", "place": "", "date": "", "time": ""}
    data |= {"name": "x", "setlist": "none"}
    for method, path in found:
        url = re.sub(r"{\w+}", number, path)
        assert admin.request(method, url, data=data).status_code == 404, path


def test_everything_except_signing_in_needs_an_account(app, browser) -> None:
    public = {
        "/login",
        "/link/{token}",
        "/passkeys/login",
        "/passkeys/login/options",
        "/logo/{logo}.png",  # on the sign-in page
        "/accent/{color}.css",
    }
    routes = list_routes(app)
    assert public < {path for _, path in routes}
    for method, path in routes:
        if path not in public:
            reply = browser().request(method, re.sub(r"{\w+}", "1", path))
            assert reply.headers.get("location") == "/login", (method, path)


def test_members_cannot_do_what_admins_do(app, member) -> None:
    pages = ("/members", "/band", "/uploads/logo")
    admin_routes = [r for r in list_routes(app) if r[1].startswith(pages)]
    assert len(admin_routes) == 10
    for method, path in admin_routes:
        path = re.sub(r"{\w+}", "1", path)
        assert member.request(method, path, data={"value": 1}).status_code == 403


@pytest.mark.parametrize("origin", ["https://evil.test", "null", ""])
def test_forms_from_other_sites_are_refused(member, origin) -> None:
    assert member.post("/logout", headers={"origin": origin}).status_code == 403
    del member.headers["origin"]
    assert member.post("/logout").status_code == 403
    assert member.is_signed_in()


def test_other_hosts_and_large_bodies_are_refused(browser) -> None:
    assert browser().get("/login", headers={"host": "evil.test"}).status_code == 421
    assert browser().post("/login", content=b"x" * 70_000).status_code == 413
    chunked = browser().post("/login", content=iter([b"x"]))
    assert chunked.status_code == 411


def test_security_headers_and_cookie(member, browser) -> None:
    page = browser().get("/login")
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    assert "strict-transport-security" in page.headers
    cookie = member.log_in("marco").headers["set-cookie"]
    assert cookie.startswith("__Host-session=")
    for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert part in cookie
    assert "Domain" not in cookie


def test_errors_never_repeat_the_password(browser) -> None:
    reply = browser().post("/login", data={"password": "hunter2hunter2"})
    assert reply.status_code == 400
    assert "hunter2" not in reply.text


def test_errors_match_who_asked(member) -> None:
    """Our script gets JSON it can show. Everyone else gets a page."""
    evil = {"origin": "https://evil.test"}
    for method, path, extra, status in (
        ("GET", "none", {}, 404),
        ("PUT", "add", {}, 405),
        ("POST", "add", {"json": "not a passkey"}, 400),
        ("POST", "add", {"content": b"x" * 70_000}, 413),
        ("POST", "add", {"headers": evil}, 403),
    ):
        reply = member.request(method, f"/passkeys/{path}", **extra)
        assert reply.status_code == status
        assert reply.json().keys() == {"error"}
        page = member.request(method, "/account/password", **extra)
        assert page.headers["content-type"].startswith("text/html"), status


@pytest.mark.parametrize("path", ["/logout", "/passkeys/add"])
def test_wrong_methods_say_what_is_allowed(member, path) -> None:
    reply = member.get(path)
    assert (reply.status_code, reply.headers["allow"]) == (405, "POST")
    assert "content-security-policy" in reply.headers


# Passwords


def test_unknown_blocked_and_wrong_look_the_same(browser, admin, member, db) -> None:
    wrong = browser().log_in("marco", "wrong")
    unknown = browser().log_in("nobody", "wrong")
    marco = member_id(db, "marco")
    admin.post(f"/members/{marco}/active", data={"value": "false"})
    blocked = browser().log_in("marco")
    assert wrong.status_code == unknown.status_code == blocked.status_code == 401
    normal = wrong.text.replace("marco", "X")
    assert unknown.text.replace("nobody", "X") == normal
    assert blocked.text.replace("marco", "X") == normal
    assert not member.is_signed_in()
    assert admin.is_signed_in()


def test_one_visitor_cannot_keep_a_member_out(browser, member) -> None:
    for _ in range(throttle.VISITOR_LIMIT):
        assert browser().log_in("marco", "wrong").status_code == 401
    assert browser().log_in("MARCO").status_code == 429
    assert browser("198.51.100.1").log_in("marco").status_code == 303


def test_guessing_an_account_is_slowed_down(browser, member, monkeypatch) -> None:
    monkeypatch.setattr(throttle, "ACCOUNT_LIMIT", 12)
    for number in range(throttle.ACCOUNT_LIMIT):
        guess = browser(f"198.51.100.{number}").log_in("marco", "wrong")
        assert guess.status_code == 401
    # Even the right password has to wait, from any address and in any case.
    assert browser("198.51.100.99").log_in("MARCO").status_code == 429
    assert member.is_signed_in()


def test_passkeys_still_work_while_passwords_are_blocked(browser, member) -> None:
    passkey = member.add_passkey()
    for _ in range(throttle.VISITOR_LIMIT + 1):
        browser().log_in("marco", "wrong")
    assert browser().passkey_log_in(passkey).status_code == 200


def test_guessing_many_accounts_is_slowed_down(browser, member) -> None:
    for number in range(throttle.ADDRESS_LIMIT - 2):
        browser().log_in(f"name{number}", "wrong")
    # Signing in to your own account doesn't clear guesses at others.
    assert browser().log_in("marco").status_code == 303
    browser().log_in("one-more", "wrong")
    browser().log_in("and-another", "wrong")
    assert browser().log_in("marco").status_code == 429
    assert browser("198.51.100.1").log_in("marco").status_code == 303
    assert member.is_signed_in()


def test_ipv6_neighbours_count_as_one() -> None:
    first, second = (throttle.keys("a", f"2001:db8::{n}") for n in (1, 2))
    assert first == second != throttle.keys("a", "2001:db8:0:1::1")


def test_waits_grow_and_end(db, monkeypatch) -> None:
    now = 1_000_000
    monkeypatch.setattr(throttle.time, "time", lambda: now)
    limits = {"k": 1}
    assert throttle.begin(db, limits) == 0
    assert throttle.begin(db, limits) == 60
    now += 60
    assert throttle.begin(db, limits) == 0
    assert throttle.begin(db, limits) == 120
    for _ in range(20):
        now += throttle.MAX_WAIT
        assert throttle.begin(db, limits) == 0
    assert throttle.begin(db, limits) == throttle.MAX_WAIT


def test_changing_the_password_signs_out_other_browsers(browser, member) -> None:
    other = browser()
    other.log_in("marco")
    reply = member.post("/account/password", data={"password": OTHER_PASSWORD})
    assert reply.status_code == 303
    assert member.is_signed_in()
    assert not other.is_signed_in()
    assert browser().log_in("marco").status_code == 401
    assert browser().log_in("marco", OTHER_PASSWORD).status_code == 303


def test_sign_out_everywhere_else(browser, admin, member, db) -> None:
    phone, laptop = browser(), browser()
    for other in (phone, laptop):
        other.log_in("marco")
    # Someone who spots a stranger can act at once, without confirming first.
    age_sessions(db, 60 * 60)
    assert 'action="/account/sign-out-others"' in member.get("/account").text
    reply = member.post("/account/sign-out-others")
    assert "signed out everywhere else" in member.get(reply.headers["location"]).text
    assert not phone.is_signed_in()
    assert not laptop.is_signed_in()
    assert admin.is_signed_in()  # other members aren't affected
    assert phone.log_in("marco").status_code == 303  # the password still works


def test_password_rules() -> None:
    for bad in (
        "short",
        "x" * 300,
        "Password1234",
        "aaaaaaaaaaaaaaaa",
        "marco is great",
    ):
        assert passwords.problem(bad, "marco"), bad
    assert passwords.problem(PASSWORD, "marco") is None


def test_real_hash_settings() -> None:
    assert (
        passwords.PasswordHasher()
        .hash("x")
        .startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    )


# Sessions


def test_sessions_end(browser, member, db) -> None:
    stolen = dict(member.cookies)
    assert member.post("/logout").status_code == 303
    thief = browser()
    thief.cookies.update(stolen)
    assert not thief.is_signed_in()
    member.log_in("marco")
    db.execute("UPDATE sessions SET expires_at = 0")
    assert not member.is_signed_in()


def test_tokens_are_not_stored(member, admin, db, config) -> None:
    link = link_in(admin.post("/members/invite").text)
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    stored = config.database.read_bytes()
    assert link.encode() not in stored
    assert member.cookies["__Host-session"].encode() not in stored
    assert PASSWORD.encode() not in stored
    assert config.database.stat().st_mode & 0o077 == 0


def test_sensitive_changes_need_a_recent_sign_in(member, admin, db) -> None:
    age_sessions(db, 16 * 60)
    for path in ("/account/password", "/passkeys/add/options"):
        reply = member.post(path, data={"password": OTHER_PASSWORD})
        assert reply.headers["location"] == "/login?next=/account?done=again"
    reply = admin.post("/members/invite")
    assert reply.headers["location"] == "/login?next=/members?done=again"


def test_pages_ask_who_you_are_before_showing_a_form(member, admin, db) -> None:
    def shown() -> tuple[bool, ...]:
        account, members = member.get("/account").text, admin.get("/members").text
        assert "Save instruments" in account  # never needs confirming
        assert "marco" in members
        return (
            'action="/account/password"' in account,
            'data-passkey="add"' in account,
            'action="/members/invite"' in members,
            "/reset" in members,
            "/login?next=/account%23password" not in account,
            "/login?next=/members" not in members,
        )

    assert set(shown()) == {True}
    # Early enough that there is time to fill the form in.
    age_sessions(db, 11 * 60)
    assert set(shown()) == {False}
    form = {"username": "marco", "password": PASSWORD, "next": "/account#password"}
    assert member.post("/login", data=form).headers["location"] == "/account#password"
    assert 'action="/account/password"' in member.get("/account").text


def test_a_late_form_says_nothing_was_changed(browser, member, db) -> None:
    page = member.get("/account").text
    assert 'action="/account/password"' in page
    age_sessions(db, 16 * 60)
    late = member.post("/account/password", data={"password": OTHER_PASSWORD})
    confirm = member.get(late.headers["location"]).text
    assert "Your change wasn't made" in confirm
    assert OTHER_PASSWORD not in confirm
    form = {"username": "marco", "password": PASSWORD, "next": "/account?done=again"}
    back = member.post("/login", data=form)
    page = html.unescape(member.get(back.headers["location"]).text)
    assert "Your change wasn't made" in page
    assert OTHER_PASSWORD not in page
    assert browser().log_in("marco", OTHER_PASSWORD).status_code == 401


def test_sign_in_only_returns_to_our_pages(browser, member) -> None:
    for path, expected in {
        "/members": "/members",
        "/band": "/band",
        "https://evil.test": "/",
        "//evil.test": "/",
    }.items():
        reply = browser().post(
            "/login", data={"username": "marco", "password": PASSWORD, "next": path}
        )
        assert reply.headers["location"] == expected
    assert "evil" not in browser().get("/login?next=//evil.test").text
    assert member.is_signed_in()


# Passkeys


def test_admin_password_alone_stops_working(browser, admin, db) -> None:
    refused = browser().log_in("anna")
    assert refused.status_code == 403
    assert "set-cookie" not in refused.headers
    # A password session from before can't reach admin pages or add passkeys.
    old = browser()
    token = accounts._new_session(db, member_id(db, "anna"), "password")
    old.cookies.set("__Host-session", token, domain="band.test")
    assert old.is_signed_in()
    assert old.get("/members").headers["location"] == "/login?next=/members"
    for reply in (
        old.get("/band"),
        old.post("/band/logo/remove?expected="),
        old.post("/uploads/logo?expected=", content=b"picture"),
    ):
        assert reply.headers["location"] == "/login?next=/band"
    assert 'data-next="/band"' in old.get("/login?next=/band").text
    assert old.post("/passkeys/add/options").status_code == 303
    assert admin.get("/members").status_code == 200


def test_new_admin_needs_a_passkey_first(browser, db) -> None:
    anna = browser()
    anna.join(accounts.new_setup_link(db), "anna")
    assert anna.get("/members").headers["location"] == "/account"
    assert anna.post("/members/invite").headers["location"] == "/account"
    anna.add_passkey()
    assert anna.get("/members").status_code == 200


def test_passkey_sign_in(browser, member) -> None:
    passkey = member.add_passkey()
    phone = browser()
    assert phone.passkey_log_in(passkey).status_code == 200
    assert phone.is_signed_in()
    assert browser().log_in("marco").status_code == 303  # members keep both


def test_forged_passkey_answers_are_refused(browser, member) -> None:
    passkey = member.add_passkey()
    stranger = Authenticator(ORIGIN, "band.test")
    for change in (
        {"origin": "https://evil.test"},
        {"rp_id": "evil.test"},
        {"key": stranger.key},
        {"flags": USER_PRESENT},  # no fingerprint, face or PIN
        {"handle": "AAAA"},
        {"id": stranger.id},
    ):
        before = {name: getattr(passkey, name) for name in change}
        vars(passkey).update(change)
        assert browser().passkey_log_in(passkey).status_code == 401, change
        vars(passkey).update(before)
    assert browser().passkey_log_in(passkey).status_code == 200


def test_passkey_answers_cannot_be_replayed(browser, member) -> None:
    passkey = member.add_passkey()
    visitor = browser()
    answer = passkey.get(visitor.post("/passkeys/login/options").json())
    assert visitor.post("/passkeys/login", json=answer).status_code == 200
    assert browser().post("/passkeys/login", json=answer).status_code == 401


def test_old_or_borrowed_challenges_are_refused(browser, member, admin, db) -> None:
    passkey = member.add_passkey()
    options = browser().post("/passkeys/login/options").json()
    db.execute("UPDATE challenges SET expires_at = 0")
    assert (
        browser().post("/passkeys/login", json=passkey.get(options)).status_code == 401
    )
    # A challenge made for one member can't add a passkey to another.
    options = member.post("/passkeys/add/options").json()
    new = Authenticator(ORIGIN, "band.test")
    assert admin.finish_passkey(new, options).status_code == 400
    # Nor can one made for adding be used to sign in.
    assert (
        browser().post("/passkeys/login", json=passkey.get(options)).status_code == 401
    )


def test_a_copied_passkey_is_noticed(browser, member) -> None:
    passkey = member.add_passkey()
    passkey.count = 5
    assert browser().passkey_log_in(passkey).status_code == 200
    passkey.count = 3
    assert browser().passkey_log_in(passkey).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"response": None},
        {"response": {"clientDataJSON": 5}},
        {"response": {"clientDataJSON": "e30"}},
        {"response": {"clientDataJSON": "W10"}},
        {"response": {"clientDataJSON": "é"}},
    ],
)
def test_broken_passkey_answers_are_refused(browser, body) -> None:
    assert browser().post("/passkeys/login", json=body).status_code == 401


def test_removing_passkeys(browser, admin, member, db) -> None:
    passkey = member.add_passkey()
    ids = {row["member_id"]: row["id"] for row in db.execute("SELECT * FROM passkeys")}
    anna, marco = member_id(db, "anna"), member_id(db, "marco")
    member.post(f"/account/passkeys/{ids[anna]}/remove")  # someone else's
    assert admin.post(f"/account/passkeys/{ids[anna]}/remove").status_code == 400
    assert db.execute("SELECT count(*) FROM passkeys").fetchone()[0] == 2
    assert member.post(f"/account/passkeys/{ids[marco]}/remove").status_code == 303
    assert browser().passkey_log_in(passkey).status_code == 401


def test_naming_passkeys(admin, member, db) -> None:
    def labels() -> list[str]:
        return [row["label"] for row in passkeys.list_passkeys(db, marco)]

    marco = member_id(db, "marco")
    member.add_passkey(label="  Password   manager ")
    member.add_passkey()
    page = member.get("/account").text
    assert 'aria-label="Remove Password manager"' in page
    assert 'aria-label="Remove Passkey 2"' in page
    second = passkeys.list_passkeys(db, marco)[1]["id"]
    rename = f"/account/passkeys/{second}/rename"
    assert member.post(rename, data={"label": "<b>Key</b>"}).status_code == 303
    assert "<b>Key" not in member.get("/account").text
    assert labels() == ["Password manager", "<b>Key</b>"]
    refused = member.post(rename, data={"label": "x" * 61})
    assert refused.status_code == 400
    assert re.findall(r"<details open>.*?</details>", refused.text, re.S)[0].count(
        "x" * 61
    )
    assert refused.text.count("<details open>") == 1
    admin.post(rename, data={"label": "Not Anna's"})
    assert labels() == ["Password manager", "<b>Key</b>"]
    member.post(rename, data={"label": ""})
    assert labels() == ["Password manager", ""]
    # A name that's too long is refused before the passkey is used up.
    options = member.post("/passkeys/add/options").json()
    new = Authenticator(ORIGIN, "band.test")
    assert member.finish_passkey(new, options, "x" * 61).status_code == 400
    assert member.finish_passkey(new, options, "x" * 60).status_code == 200
    age_sessions(db, 16 * 60)
    assert "/login" in member.post(rename, data={"label": "Late"}).headers["location"]
    assert labels() == ["Password manager", "", "x" * 60]


def test_the_passkey_limit(member, db, monkeypatch) -> None:
    monkeypatch.setattr(passkeys, "MAX_PASSKEYS", 2)
    message = "the maximum of 2 passkeys"
    member.add_passkey()
    page = member.get("/account").text
    assert message not in page
    assert 'data-passkey="add"' in page
    started = [member.post("/passkeys/add/options").json() for _ in range(2)]
    replies = [
        member.finish_passkey(Authenticator(ORIGIN, "band.test"), options)
        for options in started
    ]
    assert [reply.status_code for reply in replies] == [200, 400]
    page = member.get("/account").text
    assert message in page
    assert 'data-passkey="add"' not in page
    assert member.post("/passkeys/add/options").status_code == 400
    first = passkeys.list_passkeys(db, member_id(db, "marco"))[0]["id"]
    member.post(f"/account/passkeys/{first}/remove")
    assert 'data-passkey="add"' in member.get("/account").text


# Found in the security review


def test_creating_a_reset_locks_the_account_at_once(browser, admin, member, db) -> None:
    passkey = member.add_passkey()
    invite = link_in(admin.post("/members/invite").text)
    reset = link_in(admin.post(f"/members/{member_id(db, 'marco')}/reset").text)
    assert not member.is_signed_in()
    assert browser().log_in("marco").status_code == 401
    assert browser().passkey_log_in(passkey).status_code == 401
    assert browser().get(f"/link/{reset}").status_code == 200
    accounts.reset_from_server(db, "anna")
    assert browser().log_in("anna").status_code == 401
    assert browser().get(f"/link/{invite}").status_code == 410


def test_a_pending_password_change_cannot_undo_a_reset(
    browser, admin, member, db, monkeypatch
) -> None:
    real_hash = passwords.hash_password
    opened = []

    def reset_meanwhile(password: str) -> str:
        monkeypatch.setattr(passwords, "hash_password", real_hash)
        page = admin.post(f"/members/{member_id(db, 'marco')}/reset").text
        browser().join(link_in(page), "", OTHER_PASSWORD)
        opened.append(True)
        return real_hash(password)

    monkeypatch.setattr(passwords, "hash_password", reset_meanwhile)
    member.post("/account/password", data={"password": "the thief picks this one"})
    assert opened
    assert browser().log_in("marco", OTHER_PASSWORD).status_code == 303


def test_huge_passwords_are_cheap_to_refuse(browser, member) -> None:
    nasty = "a" + "\u0301\u0316" * 15_000  # fits in the 64 KB a form may have
    started = time.perf_counter()
    for name in ("marco", "nobody"):
        reply = browser().post(
            "/login", data={"username": name}, files={"password": (None, nasty)}
        )
        assert reply.status_code == 401
    assert passwords.problem(nasty, "marco")
    assert time.perf_counter() - started < 0.2
    assert member.is_signed_in()


def test_pages_have_their_stylesheet_and_script(browser) -> None:
    """The stylesheet is built, not committed, so a package could lack it."""
    page = browser().get("/login").text
    files = re.findall(r'(?:href|src)="(/static/[^"]+)"', page)
    assert "/static/app.css" in files
    style = browser().get("/static/app.css")
    assert style.headers["cache-control"] == "no-cache"
    same = {"If-None-Match": style.headers["etag"]}
    assert browser().get("/static/app.css", headers=same).status_code == 304
    for file in files:
        assert browser().get(file).status_code == 200, file


def test_dates_have_no_leading_zero() -> None:
    noon = datetime(2027, 1, 5, 12).astimezone()  # in whatever zone this runs
    assert format_day(int(noon.timestamp())) == "5 Jan 2027"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="can't switch time zone here")
@pytest.mark.parametrize(
    ("zone", "day"), [("UTC", "4 Jan 2027"), ("Europe/Rome", "5 Jan 2027")]
)
def test_dates_follow_the_time_zone(zone, day, monkeypatch) -> None:
    half_past_eleven = datetime(2027, 1, 4, 23, 30, tzinfo=UTC)
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", zone)
            time.tzset()
            assert format_day(int(half_past_eleven.timestamp())) == day
    finally:
        time.tzset()  # TZ is back to what it was, so this restores the zone


def test_forms_show_the_limits_the_server_applies(admin, monkeypatch) -> None:
    monkeypatch.setattr(passwords, "MIN_LENGTH", 15)
    monkeypatch.setattr(passwords, "MAX_LENGTH", 99)
    monkeypatch.setattr(accounts, "MAX_USERNAME", 21)
    monkeypatch.setattr(accounts, "MAX_LABEL", 22)
    account, members = admin.get("/account").text, admin.get("/members").text
    assert account.count('maxlength="22"') == 2  # adding and renaming a passkey
    assert 'minlength="15" maxlength="99"' in account
    assert "At least 15 characters" in account
    assert 'maxlength="22"' in members
    link = link_in(admin.post("/members/invite").text)
    assert 'maxlength="21"' in admin.get(f"/link/{link}").text


def test_the_common_list_covers_the_shortest_passwords() -> None:
    """Lowering MIN_LENGTH without a new list would let common ones through."""
    shortest = min(len(password) for password in passwords._common() if password)
    assert shortest <= passwords.MIN_LENGTH
