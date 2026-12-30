"""The band's name, logo and accent color."""

import asyncio
import re
import sqlite3
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import band_portal
from band_portal import accounts, band
from band_portal.errors import PortalError
from tests.conftest import ORIGIN, PASSWORD, link_in

CSS = (Path(band_portal.__file__).parent / "app.css").read_text()


def png(width: int = 40, height: int = 20) -> bytes:
    output = BytesIO()
    Image.new("RGBA", (width, height), "red").save(output, "PNG")
    return output.getvalue()


def send_logo(browser, picture: bytes, expected: str = ""):
    return browser.post("/uploads/logo", params={"expected": expected}, content=picture)


def test_the_first_admin_names_the_band(browser, db) -> None:
    token = accounts.new_setup_link(db)
    form = {"username": "anna", "password": PASSWORD, "band_name": "  "}
    refused = browser().post(f"/link/{token}", data=form)
    assert refused.status_code == 400
    assert "Give the band a name." in refused.text
    form["band_name"] = " The   Tides "
    assert browser().post(f"/link/{token}", data=form).status_code == 303
    assert "The Tides" in browser().get("/login").text


def test_failed_naming_leaves_setup_retryable(browser, db) -> None:
    token = accounts.new_setup_link(db)
    db.execute(
        "CREATE TRIGGER fail_name BEFORE UPDATE OF name ON band BEGIN"
        " SELECT RAISE(ABORT, 'cannot name'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="cannot name"):
        browser().join(token, "anna")
    assert not db.execute("SELECT 1 FROM members").fetchone()
    db.execute("DROP TRIGGER fail_name")
    assert browser().join(token, "anna").status_code == 303


def test_a_refused_setup_keeps_the_name_that_was_typed(browser, db) -> None:
    token = accounts.new_setup_link(db)
    form = {"username": "anna", "password": "short", "band_name": "The Tides"}
    assert 'value="The Tides"' in browser().post(f"/link/{token}", data=form).text
    assert band.find(db).name == "Band Portal"


def test_an_invite_cannot_rename_the_band(admin, browser) -> None:
    token = link_in(admin.post("/members/invite").text)
    form = {"username": "marco", "password": PASSWORD, "band_name": "Mine"}
    assert browser().post(f"/link/{token}", data=form).status_code == 303
    assert "The Tides" in browser().get("/login").text


def test_the_look_is_on_every_page(admin, browser, app) -> None:
    form = {"name": "Low & Slow", "accent": "#FF0000", "version": 0}
    reply = admin.post("/band", data=form)
    assert reply.headers["location"] == "/band?done=band"
    pages = [admin.get("/"), browser().get("/login"), browser().get("/nothing")]
    for page in pages:
        assert "Low &amp; Slow</title>" in page.text
        sheet = re.search(r"/accent/[0-9a-f]{6}\.css", page.text)
        assert sheet
        reply = browser().get(sheet[0])
        assert reply.headers["content-type"].startswith("text/css")
        assert "immutable" in reply.headers["cache-control"]
        assert band.readable("#ff0000") in reply.text
    # The form shows the color as it was chosen.
    assert 'value="#ff0000"' in admin.get("/band").text


@pytest.mark.parametrize("color", ["red", "93cff", "93cfff}", "93CFFF"])
def test_only_a_color_ends_up_in_the_stylesheet(browser, app, color) -> None:
    assert browser().get(f"/accent/{color}.css").status_code == 404


@pytest.mark.parametrize(
    ("name", "accent"),
    [("", "#93cfff"), ("x" * 61, "#93cfff"), ("Tides", "red"), ("Tides", "#93cfff\n")],
)
def test_a_refused_look_is_put_back_in_the_form(admin, db, name, accent) -> None:
    reply = admin.post("/band", data={"name": name, "accent": accent, "version": 0})
    assert reply.status_code == 400
    assert f'name="name" value="{name}"' in reply.text
    assert band.find(db).name == "The Tides"


def test_two_admins_do_not_overwrite_each_other(admin, db) -> None:
    form = {"name": "First", "accent": "#93cfff", "version": 0}
    admin.post("/band", data=form)
    second = admin.post("/band", data=form | {"name": "Second"})
    assert second.status_code == 409
    assert "It&#39;s now “First”" in second.text or "It's now “First”" in second.text
    assert 'value="Second"' in second.text
    assert 'name="version" value="1"' in second.text
    admin.post("/band", data=form | {"name": "Second", "version": 1})
    assert band.find(db).name == "Second"


def test_conflict_retry_only_acknowledges_the_reported_version(admin, db, monkeypatch):
    form = {"name": "First", "accent": "#93cfff", "version": 0}
    admin.post("/band", data=form)
    save = band.save

    def concurrent_save(*args):
        try:
            save(*args)
        except PortalError:
            db.execute("UPDATE band SET name = 'Later', version = 2")
            raise

    monkeypatch.setattr(band, "save", concurrent_save)
    reply = admin.post("/band", data=form | {"name": "Draft"})
    assert reply.status_code == 409
    assert "“First”" in reply.text
    assert 'name="version" value="1"' in reply.text


def test_someone_who_is_no_longer_an_admin_changes_nothing(admin, db) -> None:
    anna = accounts.find_session(db, admin.cookies["__Host-session"])
    assert anna
    db.execute("UPDATE members SET is_admin = 0")
    for change in (
        lambda: band.save(db, anna, "Mine", "#ffffff", 0),
        lambda: band.save_logo(db, anna, png(), ""),
        lambda: band.save_logo(db, anna, None, ""),
    ):
        with pytest.raises(PortalError, match="Only admins"):
            change()


# The logo


def test_obsolete_logo_renders_the_error_off_the_event_loop(browser, monkeypatch):
    find = band.find

    def read_band(db):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        return find(db)

    monkeypatch.setattr(band, "find", read_band)
    reply = browser().get("/logo/obsolete.png")
    assert reply.status_code == 404
    assert "Band Portal" in reply.text


def test_band_settings_belong_to_account(admin):
    page = admin.get("/band").text
    assert re.findall(r'class="tab" href="([^"]+)" aria-current="page"', page) == [
        "/account"
    ]


def test_logo_actions_require_javascript(admin):
    send_logo(admin, png())
    page = admin.get("/band").text
    assert "Changing or removing the logo needs JavaScript." in page
    assert 'action="/band/logo/remove' not in page
    controls = re.search(r"data-logo-controls hidden>(.*?)</div>", page, re.S)
    assert controls
    assert 'type="file"' in controls[1]
    assert "Remove logo" in controls[1]


def test_repeating_a_logo_change_after_a_lost_reply(admin):
    first = send_logo(admin, png()).json()["logo"]
    updated = send_logo(admin, png(30, 30), first).json()["logo"]
    retry = send_logo(admin, png(30, 30), first)
    assert retry.status_code == 200
    assert retry.json() == {"logo": updated}
    for _ in range(2):
        removed = admin.post("/band/logo/remove", params={"expected": updated}, json={})
        assert removed.status_code == 200
        assert removed.json() == {"logo": None}


def test_everyone_sees_the_logo(admin, browser, db) -> None:
    assert "/logo/" not in browser().get("/login").text
    assert send_logo(admin, png() + b"extra").status_code == 200
    address = re.search(r'src="(/logo/\w+\.png)"', browser().get("/login").text)
    assert address
    reply = browser().get(address[1])
    assert reply.content == png()
    assert reply.headers["content-type"] == "image/png"
    assert "immutable" in reply.headers["cache-control"]

    first = band.find(db).logo
    assert first
    changed = send_logo(admin, png(30, 30), first)
    assert changed.json()["logo"] == band.find(db).logo
    assert browser().get(address[1]).status_code == 404  # another address now
    admin.post("/band/logo/remove", params={"expected": changed.json()["logo"]})
    assert "/logo/" not in browser().get("/login").text


def test_stale_logo_changes_leave_the_new_picture_alone(admin, db) -> None:
    send_logo(admin, png())
    first = band.find(db).logo
    assert first
    send_logo(admin, png(30, 30), first)
    current = band.find(db).logo
    assert current != first
    assert send_logo(admin, png(), first).status_code == 409
    assert send_logo(admin, png()).status_code == 409
    stale = admin.post("/band/logo/remove", params={"expected": first})
    assert stale.status_code == 409
    assert band.find(db).logo == current


@pytest.mark.parametrize(
    "picture",
    [
        b"",
        b"GIF89a" + bytes(40),
        b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>",
        png()[:20],
        png()[:33],
        png()[:-16],
        png()[:-1],
        png(20, band.LOGO_SIDE + 1),
    ],
)
def test_only_a_small_png_is_a_logo(admin, db, picture) -> None:
    reply = send_logo(admin, picture)
    assert reply.status_code == 415
    assert "logo" in reply.json()["error"]
    assert band.find(db).logo is None


def test_a_logo_has_its_own_size_limit(admin) -> None:
    biggest = png().ljust(band.MAX_LOGO, b"x")
    assert send_logo(admin, biggest).status_code == 200
    assert send_logo(admin, biggest + b"x").status_code == 413


def test_members_cannot_change_the_look(member: TestClient, db) -> None:
    form = {"name": "Mine", "accent": "#ffffff", "version": 0}
    assert member.post("/band", data=form).status_code == 403
    assert send_logo(member, png()).status_code == 403
    assert member.headers["origin"] == ORIGIN
    assert band.find(db).name == "The Tides"


# The accent


def test_colors_match_the_stylesheet() -> None:
    assert f"--color-accent: {band.DEFAULT_ACCENT};" in CSS
    assert f"--color-card: {band.CARD};" in CSS


def test_the_new_portal_has_the_default_accent(app, db) -> None:
    assert band.find(db).accent == band.DEFAULT_ACCENT
    assert band.readable(band.DEFAULT_ACCENT) == band.DEFAULT_ACCENT


@pytest.mark.parametrize(
    "accent", ["#000000", "#0000ff", "#ff0000", "#7d1f3a", "#30343c", "#ffffff"]
)
def test_text_in_and_on_the_accent_can_be_read(accent) -> None:
    color = band.readable(accent)
    dark = re.search(r"--color-on-accent: (#\w{6});", CSS)
    assert dark
    for name in ("page", "bar", "card"):
        behind = re.search(rf"--color-{name}: (#\w{{6}});", CSS)
        assert behind
        assert band.contrast(color, behind[1]) >= 4.5, name
    assert band.contrast(color, dark[1]) >= 4.5


def test_contrast_is_what_wcag_defines() -> None:
    assert band.contrast("#000000", "#ffffff") == pytest.approx(21)
    assert band.contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)
