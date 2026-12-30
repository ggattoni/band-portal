"""One-time links, roles and the commands on the server."""

import html
import re
import threading

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from band_portal import accounts
from band_portal.cli import app as cli
from band_portal.config import ConfigError, make_config
from band_portal.db import connect
from band_portal.errors import PortalError
from tests.conftest import PASSWORD, link_in
from tests.test_login import member_id


def test_setup_link_makes_one_admin(browser, db) -> None:
    old = accounts.new_setup_link(db)
    token = accounts.new_setup_link(db)
    assert browser().join(old, "eve").status_code == 410
    assert browser().join(token, "anna").status_code == 303
    assert browser().join(token, "eve").status_code == 410
    assert accounts.new_setup_link(db) is None
    row = db.execute("SELECT username, is_admin FROM members").fetchall()
    assert [tuple(r) for r in row] == [("anna", 1)]


def test_invites_make_members_once(browser, admin, db) -> None:
    token = link_in(admin.post("/members/invite").text)
    guest = browser()
    assert guest.get(f"/link/{token}").status_code == 200  # previews don't spend it
    assert guest.join(token, "ANNA").status_code == 400  # taken
    assert guest.join(token, "<b>").status_code == 400
    assert guest.join(token, "luca", "too short").status_code == 400
    assert guest.join(token, "luca").status_code == 303
    assert guest.get("/members").status_code == 403
    assert browser().join(token, "eve").status_code == 410
    assert not db.execute(
        "SELECT is_admin FROM members WHERE username = 'luca'"
    ).fetchone()[0]


def test_a_link_used_twice_at_once_works_once(config, db) -> None:
    token = accounts.new_setup_link(db)
    assert token
    results = []

    def join(name: str) -> None:
        mine = connect(config.database)
        try:
            results.append(bool(accounts.use_link(mine, token, name, PASSWORD, "Band")))
        except PortalError:
            results.append(False)
        finally:
            mine.close()

    threads = [threading.Thread(target=join, args=(f"user{n}",)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [False] * 5 + [True]


def test_expired_and_cancelled_links(browser, admin, db) -> None:
    token = link_in(admin.post("/members/invite").text)
    link_id = db.execute("SELECT id FROM links").fetchone()[0]
    admin.post(f"/members/invites/{link_id}/cancel")
    assert browser().get(f"/link/{token}").status_code == 410
    token = link_in(admin.post("/members/invite").text)
    db.execute("UPDATE links SET expires_at = 0")
    assert browser().join(token, "eve").status_code == 410


def test_invites_say_who_they_are_for(browser, admin, db) -> None:
    page = admin.post("/members/invite", data={"label": " Marco  - <b>Bass</b> "}).text
    admin.post("/members/invite", data={"label": "Luca"})
    admin.post("/members/invite")
    assert "Invite link for Marco - &lt;b&gt;Bass" in page
    listing = admin.get("/members").text
    assert "<b>Bass" not in listing
    luca = re.search(r"/invites/(\d+)/cancel\"><button[^>]*for Luca", listing)
    assert luca
    admin.post(f"/members/invites/{luca[1]}/cancel")
    left = [invite["label"] for invite in accounts.list_invites(db)]
    assert left == ["Marco - <b>Bass</b>", ""]
    # The invited person doesn't see the label.
    assert "Bass" not in browser().get(f"/link/{link_in(page)}").text
    reply = admin.post("/members/invite", data={"label": "x" * 61})
    assert reply.status_code == 400
    assert f'value="{"x" * 61}"' in reply.text  # to shorten, not type again
    assert "Use at most 60 characters" in reply.text


def test_expired_labels_are_not_kept(admin, db) -> None:
    admin.post("/members/invite", data={"label": "Marco"})
    db.execute("UPDATE links SET expires_at = 0")
    admin.post("/members/invite", data={"label": "Luca"})
    assert [row["label"] for row in db.execute("SELECT * FROM links")] == ["Luca"]


def test_reset_starts_clean(browser, admin, member, db) -> None:
    passkey = member.add_passkey()
    path = f"/members/{member_id(db, 'marco')}/reset"
    first, second = (link_in(admin.post(path).text) for _ in range(2))
    assert browser().get(f"/link/{first}").status_code == 410
    phone = browser()
    assert phone.join(second, "ignored", "seven quiet lanterns").status_code == 303
    assert not member.is_signed_in()
    assert browser().passkey_log_in(passkey).status_code == 401
    assert browser().log_in("marco").status_code == 401
    assert browser().log_in("marco", "seven quiet lanterns").status_code == 303


def test_losing_the_admin_role_cancels_their_links(browser, admin, member, db) -> None:
    marco = member_id(db, "marco")
    reset = link_in(admin.post(f"/members/{marco}/reset").text)
    # An open reset link must not become a way into an admin account.
    promote = {"value": "true"}
    assert admin.post(f"/members/{marco}/admin", data=promote).status_code == 400
    assert member.join(reset).status_code == 303
    member.add_passkey()
    assert admin.post(f"/members/{marco}/admin", data=promote).status_code == 303
    assert admin.post(f"/members/{marco}/reset").status_code == 400
    assert member.join(accounts.reset_from_server(db, "marco")).status_code == 303
    member.add_passkey()
    invite = link_in(member.post("/members/invite").text)
    admin.post(f"/members/{marco}/admin", data={"value": "false"})
    assert member.get("/members").status_code == 403
    assert browser().get(f"/link/{invite}").status_code == 410


@pytest.mark.parametrize("action", ["admin", "active"])
def test_repeated_promotion_or_unblock_keeps_session_and_invite(
    browser, admin, member, db, action
) -> None:
    path = f"/members/{member_id(db, 'marco')}"
    member.add_passkey()
    assert admin.post(f"{path}/admin", data={"value": "true"}).status_code == 303
    invite = link_in(member.post("/members/invite").text)

    assert admin.post(f"{path}/{action}", data={"value": "true"}).status_code == 303
    assert member.get("/members").status_code == 200
    assert browser().get(f"/link/{invite}").status_code == 200


def test_repeated_demotion_keeps_reset_link(admin, member, db) -> None:
    path = f"/members/{member_id(db, 'marco')}"
    reset = link_in(admin.post(f"{path}/reset").text)
    assert admin.post(f"{path}/admin", data={"value": "false"}).status_code == 303
    assert member.join(reset).status_code == 303


def test_blocking(browser, admin, member, db) -> None:
    marco, anna = member_id(db, "marco"), member_id(db, "anna")
    passkey = member.add_passkey()
    admin.post(f"/members/{marco}/active", data={"value": "false"})
    assert not member.is_signed_in()
    assert browser().passkey_log_in(passkey).status_code == 401
    admin.post(f"/members/{marco}/active", data={"value": "true"})
    assert not member.is_signed_in()
    assert browser().passkey_log_in(passkey).status_code == 200
    for action in ("active", "admin"):
        reply = admin.post(f"/members/{anna}/{action}", data={"value": "false"})
        assert reply.status_code == 400


def test_instruments(member, admin) -> None:
    member.post(
        "/account/instruments",
        data={"chosen": ["Bass", "Kazoo<"], "other": " Banjo,  <i>Lute</i>, bass"},
    )
    page = member.get("/account").text
    assert re.search(r'value="Bass" checked', page)
    assert "Banjo" in page
    listing = admin.get("/members").text
    assert "Banjo" in listing
    assert "<i>" not in listing
    assert "Kazoo" not in listing


def test_refused_instruments_can_be_corrected(member, db) -> None:
    member.post("/account/instruments", data={"chosen": "Guitar", "other": "Banjo"})
    typed = "Kazoo, <b>" + "x" * accounts.MAX_INSTRUMENT
    reply = member.post(
        "/account/instruments", data={"chosen": ["Bass", "Drums"], "other": typed}
    )
    assert reply.status_code == 400
    assert "Use at most" in reply.text
    ticked = re.findall(r'name="chosen" value="([^"]+)" checked', reply.text)
    assert ticked == ["Bass", "Drums"]
    assert f'name="other" value="{html.escape(typed)}"' in reply.text
    assert accounts.instruments(db, member_id(db, "marco")) == ["Banjo", "Guitar"]


def test_repeated_instruments_count_once(member, db) -> None:
    marco = member_id(db, "marco")
    names = [f"Horn {number}" for number in range(18)]
    other = ", ".join(["bass", "Émile", *names, "émile", "HORN 1"])
    accounts.set_instruments(db, marco, ["Bass"], other)
    assert sorted(accounts.instruments(db, marco)) == sorted(["Bass", "Émile", *names])
    with pytest.raises(PortalError):
        accounts.set_instruments(db, marco, ["Bass"], other + ", one more")


def test_reset_login_command(browser, admin, config, monkeypatch) -> None:
    monkeypatch.setenv("BAND_PORTAL_URL", config.origin)
    monkeypatch.setenv("BAND_PORTAL_DATA", str(config.data_dir))
    result = CliRunner().invoke(cli, ["reset-login", "anna"])
    assert result.exit_code == 0
    assert not admin.is_signed_in()
    anna = browser()
    assert anna.join(link_in(result.stdout)).status_code == 303
    assert anna.get("/members").headers["location"] == "/account"
    assert CliRunner().invoke(cli, ["reset-login", "nobody"]).exit_code == 1


@pytest.mark.parametrize(
    ("url", "origin"),
    [(None, "http://localhost:9000"), ("https://band.test", "https://band.test")],
)
def test_links_follow_the_port_unless_an_address_is_set(
    url, origin, tmp_path, monkeypatch
) -> None:
    """`--port` changes the local address, never a configured one."""
    monkeypatch.setenv("BAND_PORTAL_DATA", str(tmp_path))
    if url:
        monkeypatch.setenv("BAND_PORTAL_URL", url)
    else:
        monkeypatch.delenv("BAND_PORTAL_URL", raising=False)
    started = {}
    monkeypatch.setattr(
        "uvicorn.run", lambda app, **options: started.update(options, app=app)
    )
    result = CliRunner().invoke(cli, ["serve", "--port", "9000"])
    link = re.search(rf"{origin}/link/\S+", result.output)
    assert link, result.output
    assert started["port"] == 9000
    browser = TestClient(started["app"], base_url=origin, headers={"origin": origin})
    form = {"username": "anna", "password": PASSWORD, "band_name": "The Tides"}
    assert browser.get(link[0]).status_code == 200
    assert browser.post(link[0], data=form).status_code == 200

    result = CliRunner().invoke(cli, ["reset-login", "anna", "--port", "9000"])
    assert f"{origin}/link/" in result.output


@pytest.mark.parametrize(
    "url",
    [
        "http://band.test",
        "https://192.168.1.2",
        "https://band.test/portal",
        "band.test",
        "https://user@band.test",
        "https://band.test:x",
    ],
)
def test_unsafe_addresses_are_refused(url, tmp_path) -> None:
    with pytest.raises(ConfigError):
        make_config(url, tmp_path)


def test_addresses(tmp_path) -> None:
    assert make_config("https://Band.test:443/", tmp_path).origin == "https://band.test"
    local = make_config("http://localhost:8000", tmp_path)
    assert (local.host, local.hostname) == ("localhost:8000", "localhost")
    assert local.cookie == "session"
