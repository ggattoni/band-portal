"""Exercise editors through real redirects and controlled concurrent writes."""

from socket import socket
from threading import Thread

import pytest
import uvicorn
from playwright.sync_api import Page, Route, expect, sync_playwright

from band_portal import gigs, setlists
from band_portal.config import make_config
from band_portal.web import create_app
from tests.conftest import ORIGIN, PASSWORD


@pytest.fixture(scope="module")
def chrome():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        yield browser
        browser.close()


@pytest.fixture
def portal(chrome, config, full):
    """Use the seeded test database, but let Chrome handle cookies and redirects."""
    with socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        origin = f"http://localhost:{listener.getsockname()[1]}"
        app = create_app(make_config(origin, config.data_dir, youtube="off"))
        server = uvicorn.Server(
            uvicorn.Config(app, lifespan="off", ws="none", log_level="error")
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]})
        thread.start()
        page = chrome.new_page(base_url=origin)
        try:
            page.goto("/login")
            page.locator("[name=username]").fill("marco")
            page.locator("[name=password]").fill(PASSWORD)
            page.get_by_text("Sign in with password").click()
            page.wait_for_url(origin + "/")
            yield page
        finally:
            page.close()
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()


@pytest.fixture
def editor(chrome, member, full):
    page = chrome.new_page()
    path = f"/setlists/{full}"

    def serve(route: Route):
        response = member.get(route.request.url)
        route.fulfill(
            status=response.status_code,
            content_type=response.headers.get("content-type"),
            body=response.content,
        )

    page.route("**/*", serve)
    page.goto(ORIGIN + path)
    yield page
    page.close()


def draft(page: Page):
    page.locator("li summary").first.click()
    note = page.locator("textarea[name=text]").first
    note.fill("Quiet intro")
    return note


def test_live_save_follows_redirect_and_clears_reverted_draft(portal: Page, full):
    portal.goto(f"/setlists/{full}")
    draft(portal)
    portal.locator("[data-move] button").nth(1).click()
    expect(portal.locator("textarea[name=text]").nth(1)).to_have_value("Quiet intro")
    portal.locator("textarea[name=text]").nth(1).fill("")
    assert portal.evaluate(
        "window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
    )
    portal.locator("textarea[name=text]").nth(1).fill("New intro")
    portal.get_by_text("Save note", exact=True).nth(1).click()
    expect(portal.get_by_role("status")).to_have_text("Setlist saved.")
    assert f"/setlists/{full}#entry-" in portal.url
    portal.reload()
    expect(portal.get_by_text("New intro", exact=True).first).to_be_visible()
    expect(portal.get_by_role("status")).not_to_be_visible()


@pytest.mark.parametrize("pick", ["none", "new"])
def test_superseded_gig(portal: Page, db, monkeypatch, pick):
    gig = gigs.add(db, gigs.Details("Show"), "none")
    portal.goto(f"/gigs/{gig.id}")
    portal.locator("summary").click()
    portal.locator("[name=note]").fill("Original note")
    portal.locator("[name=setlist]").select_option(pick)
    edit = gigs.edit

    def overwrite(*args, **kwargs):
        saved = edit(*args, **kwargs)
        edit(db, saved.id, gigs.Details("Later edit"), saved.pick, saved.version)
        return saved

    monkeypatch.setattr(gigs, "edit", overwrite)
    portal.get_by_text("Save gig").click()
    expect(portal.get_by_role("alert")).to_contain_text("changed again", timeout=1500)
    expect(portal.locator("[name=note]")).to_have_value("Original note")
    expect(portal.get_by_role("status")).not_to_be_visible()


@pytest.mark.parametrize("changed", [False, True])
def test_retry_creation(portal: Page, db, changed):
    portal.goto("/gigs/new")
    portal.locator("[name=name]").fill("Retry")
    portal.locator("[name=setlist]").select_option("new")
    lose_reply(portal)
    submit = portal.get_by_text("Add gig", exact=True)
    submit.click()
    expect(portal.get_by_role("alert")).to_contain_text("connection")
    if changed:
        portal.locator("[name=name]").fill("Revised")
    submit.click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    assert [gig.name for gig in gigs.upcoming(db)] == ["Retry"]
    assert len(setlists.list_shared(db)) == 2
    if changed:
        expect(portal.get_by_role("alert")).to_contain_text("already")
        expect(portal.locator("[name=name]")).to_have_value("Revised")
    else:
        assert f"/setlists/{gigs.upcoming(db)[0].shown_id}" in portal.url


@pytest.mark.parametrize("picker", [False, True])
def test_extra_forms_keep_drafts(portal: Page, full, picker, song):
    portal.goto(f"/setlists/{full}/add" if picker else "/setlists")
    field = portal.locator(f'[name=song][value="{song}"]' if picker else "[name=name]")
    if picker:
        field.check()
    else:
        field.fill("New draft")
    assert not portal.evaluate(
        "window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
    )
    portal.context.clear_cookies()
    button = portal.get_by_text("Add to the setlist" if picker else "Create setlist")
    button.click()
    expect(portal.locator("[data-session-expired]")).to_be_visible()
    if picker:
        expect(field).to_be_checked()
    else:
        expect(field).to_have_value("New draft")
    with portal.expect_popup() as popup:
        portal.locator("[data-session-expired] a").click()
    login = popup.value
    login.locator("[name=username]").fill("marco")
    login.locator("[name=password]").fill(PASSWORD)
    login.get_by_text("Sign in with password").click()
    login.wait_for_url("**/")
    login.close()
    button.click()
    expect(
        portal.locator("[data-entries], form[action$='/dividers']").first
    ).to_be_visible()
    expect(portal.locator("main")).to_contain_text(
        "Slow Tide" if picker else "New draft"
    )


def test_drag_blocks_keyboard_move(portal: Page, full):
    portal.goto(f"/setlists/{full}")
    portal.locator("[data-move] button").nth(1).focus()
    handles = portal.locator("[data-handle]")
    handles.first.hover()
    portal.mouse.down()
    handles.last.hover(force=True)
    portal.keyboard.press("Enter")
    portal.evaluate("() => queue")
    portal.keyboard.press("Escape")
    portal.mouse.up()
    assert portal.locator("[data-entries] > li").count() == 3
    expect(portal.locator("[data-entries] > li").first).to_contain_text("One")


def test_unicode_save_and_refused_reload(portal: Page, full):
    portal.goto(f"/setlists/{full}")
    portal.get_by_text("Rename", exact=True).click()
    portal.locator("[name=name]").fill("\ufeffIntro")
    portal.get_by_text("Save name").click()
    expect(portal.get_by_role("status")).to_have_text("Setlist saved.", timeout=1500)
    portal.locator("input[name=text]").last.fill("   ")
    portal.get_by_text("Add divider", exact=True).click()
    expect(portal.get_by_role("alert")).to_contain_text("Write something")
    portal.on("dialog", lambda dialog: dialog.accept())
    portal.reload()
    expect(portal.get_by_role("status")).not_to_be_visible()


@pytest.mark.parametrize("create", [True, False])
def test_live_expired_gig_save_keeps_form(portal: Page, db, full, create):
    if create:
        portal.goto("/gigs/new")
    else:
        gig = gigs.add(db, gigs.Details("Show"), "none")
        portal.goto(f"/gigs/{gig.id}")
        portal.locator("summary").click()
    portal.locator("[name=name]").fill("Late show")
    portal.locator("[name=setlist]").select_option(str(full))
    portal.locator("[name=note]").fill("Load in at six")
    portal.context.clear_cookies()
    portal.locator("form:has([name=note]) button").click()
    expect(portal.locator('[data-session-expired] a[href="/login"]')).to_be_visible()
    expect(portal.locator("[name=note]")).to_have_value("Load in at six")
    expect(portal.locator("[name=setlist]")).to_have_value(str(full))


def lose_reply(portal: Page):
    portal.evaluate("""() => {
      const original = fetch;
      window.fetch = async (...args) => {
        window.fetch = original;
        await original(...args);
        throw new TypeError("lost reply");
      };
    }""")


@pytest.mark.parametrize("edit", [False, True])
def test_retry_setlist_creation(portal: Page, db, edit):
    if edit:
        gig = gigs.add(db, gigs.Details("Retry"), "none")
        portal.goto(f"/gigs/{gig.id}")
        portal.locator("summary").click()
        portal.locator("[name=setlist]").select_option("new")
    else:
        portal.goto("/setlists")
        portal.locator("[name=name]").fill("Retry")
    lose_reply(portal)
    button = portal.get_by_text("Save gig" if edit else "Create setlist", exact=True)
    button.click()
    expect(portal.get_by_role("alert")).to_contain_text("connection")
    made = next(item for item in setlists.list_shared(db) if item.name == "Retry")
    button.click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    assert len(setlists.list_shared(db)) == 2
    assert portal.url.endswith(f"/setlists/{made.id}")


def test_changed_retry_starts_fresh_edit(portal: Page, db):
    gig = gigs.add(db, gigs.Details("Original"), "none")
    portal.goto(f"/gigs/{gig.id}")
    portal.locator("summary").click()
    picker = portal.locator("[name=setlist]")
    picker.select_option("new")
    lose_reply(portal)
    save = portal.get_by_text("Save gig", exact=True)
    save.click()
    expect(portal.get_by_role("alert")).to_contain_text("connection")
    saved = gigs.find(db, gig.id)
    portal.locator("[name=note]").fill("Revised")
    save.click()
    expect(portal.get_by_role("alert")).to_contain_text("already updated")
    assert "Start a fresh edit" in portal.locator("summary").inner_text()
    portal.locator("summary").click()
    expect(picker).to_have_value(str(saved.shown_id))
    expect(portal.locator("[name=note]")).to_have_value("Revised")
    assert gigs.find(db, gig.id) == saved
    save.click()
    expect(portal.get_by_role("status")).to_have_text("Gig saved.")
    updated = gigs.find(db, gig.id)
    assert updated.note == "Revised" and updated.shown_id == saved.shown_id
    assert len(setlists.list_shared(db)) == 2


def test_retry_divider_after_lost_reply(portal: Page, db, full):
    portal.goto(f"/setlists/{full}")
    field = portal.locator('form[action$="/dividers"] [name=text]')
    field.fill("Encore")
    lose_reply(portal)
    add = portal.get_by_text("Add divider", exact=True)
    add.click()
    expect(portal.get_by_role("alert")).to_contain_text("connection")
    added = setlists.entries(db, full)[-1]
    add.click()
    expect(portal.get_by_role("status")).to_have_text("Setlist saved.", timeout=1500)
    assert setlists.entries(db, full)[-1] == added
    field.fill("Encore")
    add.click()
    expect(portal.locator("[data-entries] > li")).to_have_count(5)


@pytest.mark.parametrize("kind", ["gig", "setlist", "divider"])
def test_separate_creation_after_rejected_retry(portal: Page, db, full, kind):
    path, label = {
        "gig": ("/gigs/new", "Add gig"),
        "setlist": ("/setlists", "Create setlist"),
        "divider": (f"/setlists/{full}", "Add divider"),
    }[kind]
    portal.goto(path)
    field = portal.locator(
        'form[action$="/dividers"] [name=text]' if kind == "divider" else "[name=name]"
    )
    field.fill("First")
    lose_reply(portal)
    submit = portal.get_by_text(label, exact=True)
    submit.click()
    expect(portal.get_by_role("alert")).to_contain_text("connection")
    if kind == "divider":
        setlists.remove(db, full, setlists.entries(db, full)[-1].id, 2)
    field.fill("Second")
    submit.click()
    expect(portal.get_by_role("alert")).to_contain_text("already")
    if kind == "divider":
        portal.locator("[data-move] button").nth(1).click()
        portal.evaluate("() => queue")
    else:
        original = (
            gigs.upcoming(db)[0]
            if kind == "gig"
            else next(item for item in setlists.list_shared(db) if item.name == "First")
        )
        assert (
            portal.get_by_text("Review the original").get_attribute(
                "href", timeout=1500
            )
            == f"/{kind}s/{original.id}"
        )
    expect(field).to_have_value("Second")
    check = portal.get_by_role("checkbox", name="Create a separate")
    expect(check).to_be_visible(timeout=1500)
    assert not check.evaluate("box => box.validity.valid")
    original_id = portal.locator("[name=submission]").input_value()
    separate_id = check.input_value()
    check.check()
    field.fill("   ")
    submit.click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    assert portal.locator("[name=submission]").input_value() == original_id
    expect(check).not_to_be_checked()
    assert check.input_value() == separate_id
    assert not check.evaluate("box => box.validity.valid")
    if kind != "divider":
        expect(portal.get_by_text("Review the original")).to_have_attribute(
            "href", f"/{kind}s/{original.id}"
        )
    field.fill("Second")
    check.check()
    lose_reply(portal)
    submit.click()
    expect(portal.locator("[data-save-error]")).to_contain_text("connection")
    expect(check).to_be_checked()
    submit.click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    if kind == "divider":
        assert [e.text for e in setlists.entries(db, full)] == ["", "", "", "Second"]
    elif kind == "gig":
        assert [gig.name for gig in gigs.upcoming(db)] == ["First", "Second"]
    else:
        assert sorted(item.name for item in setlists.list_shared(db)) == [
            "First",
            "Second",
            "Summer set",
        ]


@pytest.mark.parametrize("create", [False, True])
def test_disappearing_selection_requires_choice(portal: Page, db, full, create):
    if create:
        portal.goto("/gigs/new")
    else:
        gig = gigs.add(db, gigs.Details("Show"), "none")
        portal.goto(f"/gigs/{gig.id}")
        portal.locator("summary").click()
    name = portal.locator("[name=name]")
    name.fill("   ")
    picker = portal.locator("[name=setlist]")
    picker.select_option(str(full))
    setlists.delete(db, full, 1)
    save = portal.get_by_text("Add gig" if create else "Save gig", exact=True)
    save.click()
    expect(portal.get_by_role("alert").first).to_contain_text("Give the gig a name")
    assert picker.input_value() == ""
    expect(portal.locator("main")).to_contain_text("no longer available")
    name.fill("Revised")
    assert picker.evaluate("select => select.validity.valueMissing")
    picker.select_option("none")
    save.click()
    expect(portal.get_by_role("status")).to_have_text("Gig saved.")
    assert gigs.upcoming(db)[0].name == "Revised"


def test_explicit_none_conflicts_with_new_assignment(portal: Page, db, full):
    gig = gigs.add(db, gigs.Details("Show"), "none")
    portal.goto(f"/gigs/{gig.id}")
    portal.locator("summary").click()
    picker = portal.locator("[name=setlist]")
    picker.select_option(str(full))
    setlists.delete(db, full, 1)
    save = portal.get_by_text("Save gig", exact=True)
    save.click()
    expect(picker).to_have_value("")
    picker.select_option("none")
    other = gigs.edit(db, gig.id, gigs.Details("Show"), "new", gig.version)
    save.click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    assert "Someone changed this gig" in portal.locator("main").inner_text()
    expect(picker).to_have_value("none")
    assert gigs.find(db, gig.id).shown_id == other.shown_id
    save.click()
    expect(portal.get_by_role("status")).to_have_text("Gig saved.")
    assert gigs.find(db, gig.id).shown_id is None


def test_picker_reports_concurrently_removed_song(
    portal: Page, db, full, song, monkeypatch, admin
):
    admin.post("/songs/new", data={"title": "Another song"})
    portal.goto(f"/setlists/{full}/add")
    choice = portal.locator(f'[name=song][value="{song}"]')
    kept = portal.get_by_role("checkbox", name="Another song")
    kept.check()
    choice.check()
    add = setlists.add_songs

    def remove(*args):
        add(*args)
        entry = next(e for e in setlists.entries(db, full) if e.song_id == song)
        setlists.remove(db, full, entry.id, setlists.find(db, full).version)

    monkeypatch.setattr(setlists, "add_songs", remove)
    portal.get_by_text("Add to the setlist").click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    assert portal.get_by_role("alert").count() == 1
    expect(choice).to_be_checked()
    expect(choice).to_be_enabled()
    expect(kept).to_be_disabled(timeout=1000)
    expect(kept).to_be_checked()
    expect(portal.get_by_role("status")).not_to_be_visible()
    monkeypatch.setattr(setlists, "add_songs", add)
    portal.get_by_text("Add to the setlist").click()
    expect(portal.get_by_role("status")).to_have_text("Setlist saved.")
    assert len(setlists.entries(db, full)) == 5


@pytest.mark.parametrize("clear", [True, False])
def test_move_reconciles_divider_retry(portal: Page, db, full, clear):
    portal.goto(f"/setlists/{full}")
    field = portal.locator('form[action$="/dividers"] [name=text]')
    add = portal.get_by_text("Add divider", exact=True)
    field.fill("Break")
    lose_reply(portal)
    add.click()
    expect(portal.locator("[data-save-error]")).to_contain_text("connection")
    field.fill("Encore")
    add.click()
    check = portal.locator("[name=separate]")
    expect(check).to_be_visible()
    token = check.input_value()
    original = portal.locator("[name=submission]").input_value()
    link = portal.get_by_text("Review the original")
    expect(link).to_be_visible()
    if clear:
        field.fill("")
    else:
        setlists.remove(db, full, setlists.entries(db, full)[-1].id, 2)
    portal.locator("[data-move] button").nth(1).click()
    portal.evaluate("() => queue")
    expect(link).to_have_count(int(clear), timeout=1500)
    expect(check).to_have_value(token)
    expect(portal.locator("[name=submission]")).to_have_value(original)
    field.fill("Break")
    assert not check.evaluate("box => box.validity.valid")


@pytest.mark.parametrize("failure", ["connection", "timed out", "Bad gateway"])
def test_uncertain_divider_survives_rename(
    portal: Page, db, full, monkeypatch, failure
):
    portal.goto(f"/setlists/{full}")
    field = portal.locator('form[action$="/dividers"] [name=text]')
    add = portal.get_by_text("Add divider", exact=True)
    token = portal.locator("[name=submission]").input_value()
    field.fill("Break")
    if failure == "Bad gateway":
        from starlette.responses import HTMLResponse

        from band_portal.web import setlists as web

        def gateway_error(request, *args, **kwargs):
            assert request.method == "GET" and "added" in request.query_params
            return HTMLResponse("<main><h1>Bad gateway</h1></main>", status_code=502)

        with monkeypatch.context() as patch:
            patch.setattr(web, "setlist_page", gateway_error)
            add.click()
            expect(portal.locator("[data-save-error]")).to_contain_text(failure)
    elif failure == "timed out":
        portal.clock.install()
        portal.evaluate("""() => {
          const original = fetch;
          window.fetch = async (url, options) => {
            window.fetch = original;
            await original(url, options);
            const { signal } = options;
            return new Promise((resolve, reject) => {
              signal.addEventListener("abort", () => reject(signal.reason));
              document.body.dataset.committed = "yes";
            });
          };
        }""")
        add.click()
        portal.locator("body[data-committed]").wait_for()
        portal.clock.fast_forward(30_000)
    else:
        lose_reply(portal)
        add.click()
    expect(portal.locator("[data-save-error]")).to_contain_text(failure)
    assert [e.text for e in setlists.entries(db, full) if not e.song_id] == ["Break"]
    field.fill("")
    portal.get_by_text("Rename", exact=True).click()
    portal.locator("[name=name]").fill("Revised")
    save = portal.get_by_text("Save name", exact=True)
    save.click()
    expect(portal.get_by_role("alert")).to_contain_text("Someone changed")
    assert portal.locator("[name=submission]").input_value() == token
    save.click()
    expect(portal.locator("h1")).to_have_text("Revised")
    assert portal.locator("[name=submission]").input_value() == token
    field.fill("Break")
    add.click()
    expect(portal.locator("[name=submission]")).not_to_have_value(token)
    assert [e.text for e in setlists.entries(db, full) if not e.song_id] == ["Break"]
    assert portal.evaluate(
        "window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
    )


def test_rejected_divider_is_not_pending_when_cleared(portal: Page, full):
    portal.goto(f"/setlists/{full}")
    field = portal.locator('form[action$="/dividers"] [name=text]')
    field.fill("   ")
    portal.get_by_text("Add divider", exact=True).click()
    expect(portal.get_by_role("alert")).to_contain_text("Write something")
    field.fill("")
    assert portal.evaluate(
        "window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
    )


def test_destination_deleted_after_warning_requires_promotion_review(
    portal: Page, db, full
):
    gig = gigs.add(db, gigs.Details("Show", date="2001-01-01"), full)
    copy = gigs.correct(db, gig.id, gig.version, full)
    setlists.rename(db, full, "Destination", 1)
    portal.goto(f"/gigs/{gig.id}")
    portal.locator("summary").click()
    portal.locator("[name=date]").fill("")
    portal.locator("[name=place]").fill("Barn")
    save = portal.locator("form[data-gig] button")
    save.click()
    expect(portal.locator("[name=setlist] option:checked")).to_contain_text(
        "Destination"
    )
    setlists.delete(db, full, 2)
    save.click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    assert gigs.find(db, gig.id).copy_id == copy
    assert not setlists.list_shared(db)
    expect(portal.get_by_role("alert")).to_contain_text("Summer set")
    expect(save).to_have_text("Save and share what was played")
    expect(portal.locator("[name=place]")).to_have_value("Barn")
    setlists.rename(db, copy, "Corrected show", 0)
    save.click()
    expect(portal.get_by_role("alert")).to_contain_text("Corrected show")
    assert gigs.find(db, gig.id).copy_id == copy
    save.click()
    expect(portal.get_by_role("status")).to_have_text("Gig saved.")
    saved = gigs.find(db, gig.id)
    assert saved.place == "Barn" and not saved.date and saved.copy_id is None
    assert saved.setlist_id not in (None, copy, full)
    assert saved.setlist_name == "Corrected show"


@pytest.mark.parametrize("clear", [True, False])
def test_rename_preserves_pending_divider(portal: Page, db, full, clear):
    portal.goto(f"/setlists/{full}")
    field = portal.locator('form[action$="/dividers"] [name=text]')
    add = portal.get_by_text("Add divider", exact=True)
    field.fill("Break")
    lose_reply(portal)
    add.click()
    expect(portal.locator("[data-save-error]")).to_contain_text("connection")
    field.fill("Encore")
    add.click()
    check = portal.locator("[name=separate]")
    expect(check).to_be_visible()
    original = portal.locator("[name=submission]").input_value()
    token = check.input_value()
    if clear:
        field.fill("")
    else:
        check.check()
    portal.get_by_text("Rename", exact=True).click()
    portal.locator("[name=name]").fill("Revised")
    portal.get_by_text("Save name", exact=True).click()
    expect(portal.locator("h1")).to_have_text("Revised", timeout=1500)
    expect(check).to_have_value(token, timeout=1500)
    assert check.is_checked() == (not clear)
    assert field.input_value() == ("" if clear else "Encore")
    assert portal.locator("[name=submission]").input_value() == original
    portal.locator("li summary").first.click()
    portal.get_by_text("Remove from the setlist", exact=True).first.click()
    expect(portal.locator("li[data-song]")).to_have_count(2, timeout=1500)
    expect(check).to_have_value(token, timeout=1500)
    assert check.is_checked() == (not clear)
    assert field.input_value() == ("" if clear else "Encore")
    if clear:
        field.fill("Break")
        add.click()
        assert [e.text for e in setlists.entries(db, full) if not e.song_id] == [
            "Break"
        ]
        field.fill("")
        assert portal.evaluate(
            "!window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
        )


def test_native_refusal_is_visible_and_reloadable(portal: Page, db, full):
    for i in range(12):
        gigs.add(
            db,
            gigs.Details(f"Summer show at a very long venue number {i} in town"),
            full,
        )
    portal.set_viewport_size({"width": 320, "height": 600})
    path = f"/setlists/{full}"
    portal.goto(path)
    setlists.rename(db, full, "Updated", 1)
    portal.get_by_text("Duplicate", exact=True).click()
    alert = portal.locator("[role=alert]:visible").first
    expect(alert).to_be_focused(timeout=1500)
    expect(alert).to_be_in_viewport()
    assert portal.url.endswith(path)
    reload = portal.reload()
    assert reload and reload.status == 200
    assert len(setlists.list_shared(db)) == 1


def test_rejected_gig_delete_reloads_editor(portal: Page, db):
    gig = gigs.add(db, gigs.Details("Show"), "none")
    path = f"/gigs/{gig.id}"
    portal.goto(path)
    gigs.edit(db, gig.id, gigs.Details("Changed"), "none", 0)
    portal.locator("[name=confirm]").check()
    portal.get_by_text("Delete gig", exact=True).click()
    expect(portal.locator("h1")).to_have_text("Changed")
    assert portal.url.endswith(path)
    reload = portal.reload()
    assert reload and reload.status == 200


def test_without_js_overwrite_checks_the_reviewed_note(chrome, portal: Page, db, full):
    with chrome.new_context(
        java_script_enabled=False, storage_state=portal.context.storage_state()
    ) as context:
        page = context.new_page()
        page.goto(f"{portal.url}setlists/{full}")
        note = draft(page)
        entry = setlists.entries(db, full)[0]
        setlists.set_text(db, full, entry.id, "Other", 1)
        save = page.get_by_text("Save note", exact=True).first
        save.click()
        check = page.locator("[name=overwrite]")
        expect(check).to_be_visible()
        save.click()
        assert setlists.entries(db, full)[0].text == "Other"
        check.check()
        setlists.set_text(db, full, entry.id, "", 2)
        save.click()
        expect(check).not_to_be_checked()
        expect(note).to_have_value("Quiet intro")
        check.check()
        save.click()
        assert setlists.entries(db, full)[0].text == "Quiet intro"


def test_move_refreshes_title_on_conflict(portal: Page, db, full):
    portal.goto(f"/setlists/{full}")
    setlists.rename(db, full, "Renamed", 1)
    portal.locator("[data-move] button").nth(1).click()
    portal.evaluate("() => queue")
    assert portal.title().startswith("Renamed")


def test_move_requires_review_of_changed_note(portal: Page, db, full):
    portal.goto(f"/setlists/{full}")
    note = draft(portal)
    entry = setlists.entries(db, full)[0]
    setlists.set_text(db, full, entry.id, "Other note", 1)
    portal.locator("[data-move] button").nth(1).click()
    portal.evaluate("() => queue")
    expect(note).to_have_value("Quiet intro")
    form = portal.locator("form:has(textarea[name=text])").first
    assert "Other note" in form.inner_text()
    portal.locator("[data-move] button").nth(4).click()
    portal.evaluate("() => queue")
    expect(form.get_by_role("checkbox")).to_be_visible()
    form.locator("button").click()
    assert setlists.entries(db, full)[0].text == "Other note"
    form.get_by_role("checkbox").check()
    form.locator("button").click()
    expect(portal.get_by_role("status")).to_have_text("Setlist saved.")
    assert setlists.entries(db, full)[0].text == "Quiet intro"


def test_repeated_conflicts_require_new_confirmation(portal: Page, db, full):
    portal.goto(f"/setlists/{full}")
    note = draft(portal)
    entry = setlists.entries(db, full)[0]
    form = portal.locator("form:has(textarea[name=text])").first
    for text in ("Other note", "Third note"):
        setlists.set_text(db, full, entry.id, text, setlists.find(db, full).version)
        form.locator("button").click()
        portal.locator("[data-saving]").wait_for(state="hidden")
        assert text in form.inner_text()
        expect(note).to_have_value("Quiet intro")
        portal.locator("[data-move] button").nth(4).click()
        portal.evaluate("() => queue")
        check = form.get_by_role("checkbox")
        expect(check).not_to_be_checked()
        check.check()
    form.locator("button").click()
    expect(portal.get_by_role("status")).to_have_text("Setlist saved.")


def cancel_navigation(page: Page, delta: int):
    page.evaluate(
        """delta => new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(
        `History jump ${delta} did not return to the editor`
      )), 2000);
      window.addEventListener('popstate', () => {
        window.addEventListener('popstate', () => {
          clearTimeout(timer);
          resolve();
        }, {once: true});
      }, {once: true});
      history.go(delta);
    })""",
        delta,
    )


def test_cancel_history_jump(portal: Page):
    portal.goto("/gigs/new")
    portal.locator("[name=name]").fill("Show")
    portal.get_by_text("Add gig", exact=True).click()
    portal.locator("summary").click()
    portal.locator("[name=setlist]").select_option("new")
    portal.get_by_text("Save gig", exact=True).click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    url = portal.url
    field = portal.locator('form[action$="/dividers"] [name=text]')
    field.fill("Draft")
    prompts = []

    def cancel(dialog):
        prompts.append(dialog.type)
        dialog.dismiss()

    portal.on("dialog", cancel)
    cancel_navigation(portal, -2)
    expect(portal).to_have_url(url)
    assert prompts == ["confirm"]
    expect(field).to_have_value("Draft")


def test_cancel_back_to_fragment(portal: Page):
    portal.goto("/setlists")
    portal.goto(portal.url + "#new")
    portal.locator("[name=name]").fill("History")
    portal.get_by_text("Create setlist").click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    url = portal.url
    field = portal.locator('form[action$="/dividers"] [name=text]')
    field.fill("Draft")
    portal.once("dialog", lambda dialog: dialog.dismiss())
    cancel_navigation(portal, -1)
    expect(portal).to_have_url(url)
    expect(field).to_have_value("Draft")


def test_creation_navigation(portal: Page):
    portal.goto("/setlists")
    portal.locator("[name=name]").fill("History")
    portal.get_by_text("Create setlist").click()
    portal.locator("[data-saving]").wait_for(state="hidden")
    url = portal.url
    portal.go_back()
    assert portal.url.endswith("/setlists")
    expect(portal.get_by_text("Create setlist")).to_be_visible()
    portal.locator("[name=name]").fill("Keep me")
    portal.once("dialog", lambda dialog: dialog.dismiss())
    cancel_navigation(portal, 1)
    expect(portal).to_have_url(url.rsplit("/", 1)[0], timeout=1500)
    expect(portal.locator("[name=name]")).to_have_value("Keep me")
    portal.locator("[name=name]").fill("")
    portal.go_forward()
    expect(portal).to_have_url(url)
    expect(portal.get_by_role("heading", name="History")).to_be_visible()


def test_refusal_focuses_mobile_alert(portal: Page, db, full):
    portal.set_viewport_size({"width": 320, "height": 600})
    for _ in range(6):
        gigs.add(db, gigs.Details("W" * 100), full)
    portal.goto(f"/setlists/{full}")
    portal.locator("input[name=text]").last.fill("   ")
    portal.get_by_text("Add divider", exact=True).click()
    alert = portal.get_by_role("alert")
    expect(alert).to_be_focused(timeout=1500)
    expect(alert).to_be_in_viewport()


def test_live_gig_can_start_and_fill_a_setlist(portal: Page):
    portal.goto("/gigs/new")
    portal.locator("[name=name]").fill("Late show")
    portal.locator("[name=setlist]").select_option("new")
    portal.get_by_text("Add gig", exact=True).click()
    expect(portal.get_by_role("status")).to_have_text("Gig saved.")
    assert "/setlists/" in portal.url
    portal.locator('form[action$="/dividers"] input[name=text]').fill("Set   two")
    portal.get_by_text("Add divider", exact=True).click()
    expect(portal.get_by_role("status")).to_have_text("Setlist saved.")
    expect(portal.locator("[data-entries]")).to_contain_text("Set two")
    expect(portal.locator("[data-lost]")).to_be_hidden()


def test_live_gig_guards_correction_and_saves(portal: Page, db, full):
    gig = gigs.add(db, gigs.Details("Show", date="2000-01-01"), full)
    portal.goto(f"/gigs/{gig.id}")
    portal.locator("summary").click()
    portal.locator("[name=setlist]").select_option("none")
    prompts = []

    def cancel(dialog):
        prompts.append(dialog.type)
        dialog.dismiss()

    portal.on("dialog", cancel)
    portal.get_by_text("Correct what you played").click()
    assert prompts == ["confirm"]
    assert gigs.find(db, gig.id).copy_id is None
    portal.locator("[name=note]").fill("New details")
    portal.get_by_text("Save gig").click()
    expect(portal.get_by_role("status")).to_have_text("Gig saved.")
    assert gigs.find(db, gig.id).note == "New details"


def test_superseded_save_returns_the_note(editor: Page, member, db, full):
    draft(editor)

    def remove_after_save(route: Route):
        request = route.request
        reply = member.post(
            request.url,
            content=request.post_data,
            headers={"content-type": request.headers["content-type"]},
        )
        assert reply.status_code == 303
        entry = setlists.entries(db, full)[0]
        assert entry.text == "Quiet intro"
        setlists.remove(
            db, full, entry.id, setlists.find(db, full).version, confirmed=True
        )
        route.fulfill(body=member.get(reply.headers["location"]).text)

    editor.route("**/text", remove_after_save)
    editor.get_by_text("Save note", exact=True).first.click()
    expect(editor.locator("[data-lost] textarea")).to_have_value("Quiet intro")
    expect(editor.get_by_text("Setlist saved.")).not_to_be_visible()


def test_timeout_unblocks_editor_without_retry(editor: Page):
    note = draft(editor)
    editor.clock.install()
    pending = []
    editor.route("**/text", lambda route: pending.append(route))
    with editor.expect_request("**/text"):
        editor.get_by_text("Save note", exact=True).first.click()
    expect(editor.get_by_role("status")).to_be_visible()
    editor.clock.fast_forward(30_000)
    expect(editor.get_by_role("alert")).to_contain_text("timed out")
    expect(note).to_be_editable()
    expect(note).to_have_value("Quiet intro")
    assert len(pending) == 1


def expired_session(editor: Page):
    # Playwright routes only the first request in a redirect chain. Supply
    # the final login response that fetch normally follows the 303 to.
    editor.evaluate(
        "() => { const request = fetch; window.fetch = () => request('/login'); }"
    )


@pytest.mark.parametrize("action", ["text", "rename", "dividers"])
def test_expired_save_keeps_text(editor: Page, action):
    expired_session(editor)
    form = editor.locator(f'form[action$="/{action}"]').first
    if action != "dividers":
        form.locator("..").locator("summary").click()
    field = form.locator("input:not([type=hidden]), textarea")
    field.fill("Keep this draft")
    form.locator("button").click()
    expect(editor.locator('[data-session-expired] a[href="/login"]')).to_be_visible()
    expect(field).to_have_value("Keep this draft")


def test_pending_moves_guard_navigation_and_submissions(editor: Page):
    pending = []
    editor.route("**/move", lambda route: pending.append(route))
    with editor.expect_request("**/move"):
        editor.locator("[data-move] button").nth(1).click()
    blocked = editor.evaluate("""() => {
        const cancelled = [];
        for (const type of ['submit', 'click']) {
            document.addEventListener(type, event => {
                cancelled.push(event.defaultPrevented);
                event.preventDefault();
            }, {once: true});
        }
        document.querySelector('form[action$="/duplicate"]').requestSubmit();
        document.querySelector('a[href$="/print"]').click();
        const unload = new Event('beforeunload', {cancelable: true});
        cancelled.push(!window.dispatchEvent(unload));
        return cancelled;
    }""")
    assert blocked == [True, True, True]
    pending[0].abort()
    editor.evaluate("() => queue")
    assert editor.evaluate(
        "window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
    )


@pytest.mark.parametrize("failure", ["login", "deleted", "offline", "concurrent"])
def test_failed_moves_keep_drafts_and_cancel_queue(editor: Page, member, full, failure):
    note = draft(editor)
    calls = []

    def move(route: Route):
        calls.append(route.request.url)
        if failure == "login":
            route.fulfill(body=member.get("/login").text)
        elif failure == "deleted":
            route.fulfill(status=404, body="<main><h1>Deleted</h1></main>")
        elif failure == "offline":
            route.abort()
        else:
            for version in (1, 2):
                data = {"version": version, "text": "Encore"}
                member.post(f"/setlists/{full}/dividers", data=data)
            route.fulfill(body=member.get(f"/setlists/{full}").text)

    if failure == "login":
        editor.route("**/login", move)
        expired_session(editor)
    else:
        editor.route("**/move", move)
    editor.locator("[data-move] button").nth(1).evaluate(
        "button => { button.click(); button.click(); }"
    )
    editor.evaluate("() => queue")
    expect(note).to_have_value("Quiet intro")
    assert len(calls) == 1
    if failure == "login":
        expect(editor.locator('main a[href="/login"]')).to_be_visible()
    else:
        expect(editor.locator("[data-save-error]")).to_be_visible()


def test_conflicting_save_can_be_reviewed_and_retried(editor: Page, member, full):
    note = draft(editor)
    path = f"/setlists/{full}"
    member.post(f"{path}/dividers", data={"version": 1, "text": "Encore"})

    def submit(route: Route):
        request = route.request
        reply = member.post(
            request.url,
            content=request.post_data,
            headers={"content-type": request.headers["content-type"]},
        )
        if reply.status_code == 303:
            reply = member.get(reply.headers["location"])
        route.fulfill(status=reply.status_code, body=reply.text)

    editor.route("**/text", submit)
    save = editor.get_by_text("Save note", exact=True).first
    save.click()
    expect(editor.get_by_role("alert")).to_contain_text("Someone changed")
    expect(note).to_have_value("Quiet intro")
    save.click()
    expect(editor.get_by_role("status")).to_have_text("Setlist saved.")
    assert "Quiet intro" in member.get(path).text


def test_discard_warning_can_cancel_another_save(editor: Page):
    note = draft(editor)
    messages = []

    def cancel(dialog):
        messages.append(dialog.message)
        dialog.dismiss()

    editor.on("dialog", cancel)
    editor.locator("li summary").nth(1).click()
    editor.get_by_text("Save note", exact=True).nth(1).click()
    assert len(messages) == 1
    expect(note).to_have_value("Quiet intro")


def test_escape_cancels_drag(editor: Page):
    handles = editor.locator("[data-handle]")
    rows = editor.locator("[data-entries] > li")
    first = rows.first.get_attribute("id")
    handles.first.hover()
    editor.mouse.down()
    handles.last.hover(force=True)
    assert rows.first.get_attribute("id") != first
    editor.keyboard.press("Escape")
    editor.mouse.up()
    assert rows.first.get_attribute("id") == first


def test_ordinary_moves_preserve_the_draft_and_continue(editor: Page, member, full):
    note = draft(editor)
    path = f"/setlists/{full}"

    def move(route: Route):
        request = route.request
        reply = member.post(
            request.url,
            content=request.post_data,
            headers={"content-type": request.headers["content-type"]},
        )
        assert reply.status_code == 303
        route.fulfill(body=member.get(path).text)

    editor.route("**/move", move)
    editor.locator("[data-move] button").nth(1).evaluate(
        "button => { button.click(); button.click(); }"
    )
    editor.evaluate("() => queue")
    expect(editor.locator("[data-entries] > li").last).to_contain_text("One")
    expect(editor.locator("textarea[name=text]").last).to_have_value("Quiet intro")
    expect(note).to_have_value("")
