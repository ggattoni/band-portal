"""The portal in English and Italian."""

import re
import subprocess
import sys
from pathlib import Path

import pytest
from babel.messages.pofile import read_po

import band_portal
from band_portal import accounts, i18n, material, youtube
from band_portal.db import migrate
from band_portal.web import responses
from tests.conftest import Browser, forget_setlists

ROOT = Path(__file__).parent.parent
PACKAGE = Path(band_portal.__file__).parent
ITALIAN = {"accept-language": "it-IT,it;q=0.9,en;q=0.8"}


def strings(text) -> tuple[str, ...]:
    return (text,) if isinstance(text, str) else tuple(text)


@pytest.fixture
def italian():
    """Work as if for an Italian browser."""
    token = i18n._request.set(None)
    i18n.start_request("it")
    yield
    i18n._request.reset(token)


def test_every_text_is_translated(tmp_path) -> None:
    """Fails when a text was added or changed: run `make texts`, then translate."""
    found = tmp_path / "texts.pot"
    extract = ["-q", "extract", "-F", ROOT / "babel.cfg", "-k", "N_", "-o", found]
    subprocess.run(
        [sys.executable, "-m", "babel.messages.frontend", *extract, PACKAGE], check=True
    )
    with found.open("rb") as file:
        wanted = {message.id for message in read_po(file) if message.id}
    catalog = i18n._catalog("it")
    assert wanted == {message.id for message in catalog if message.id}
    placeholders = re.compile(r"\{\w+\}|%\(\w+\)s|</?\w+[^>]*>")
    for message in catalog:
        if not message.id:
            continue
        originals, translated = strings(message.id), strings(message.string)
        assert all(translated), message.id
        assert not message.fuzzy, message.id
        assert len(translated) == len(originals), message.id
        for original, one in zip(originals, translated, strict=True):
            assert sorted(placeholders.findall(one)) == sorted(
                placeholders.findall(original)
            ), message.id
            # Some are used inside attributes.
            assert '"' not in placeholders.sub("", one), message.id


@pytest.mark.parametrize(
    ("accepted", "language"),
    [
        ("", "en"),
        ("it", "it"),
        ("it-IT,it;q=0.9,en;q=0.8", "it"),
        ("en-GB,en;q=0.9,it;q=0.8", "en"),
        ("de-DE,de;q=0.9,it;q=0.5,en;q=0.3", "it"),
        ("fr", "en"),
        ("it;q=0, en;q=0.1", "en"),
        ("it;q=x, ;;;,,", "en"),
        ("it;q=nan", "en"),
        ("it;Q=0.9,en;q=0.1", "it"),
        ("it;q=2,en;q=1", "en"),
        ("it;q=,en;q=0.7", "en"),
        ("en;q=0,*;q=1", "it"),
        ("*;q=1,it;q=0", "en"),
    ],
)
def test_the_browser_decides_at_first(accepted, language) -> None:
    assert i18n.preferred(accepted) == language


def test_pages_follow_the_browser_until_a_member_chooses(member: Browser) -> None:
    english = member.get("/songs")
    assert '<html lang="en">' in english.text
    assert '<script type="application/json" id="texts">{}</script>' in english.text

    page = member.get("/songs", headers=ITALIAN)
    assert '<html lang="it">' in page.text
    assert "Proponi un brano" in page.text
    assert "Copiato" in page.text  # for the scripts

    reply = member.post("/account/language", data={"language": "it"})
    assert reply.headers["location"] == "/account?done=language"
    assert "Lingua salvata." in member.get("/account?done=language").text
    assert "Proponi un brano" in member.get("/songs").text
    member.post("/account/language", data={"language": "en"})
    assert "Propose a song" in member.get("/songs", headers=ITALIAN).text


def test_an_unknown_language_is_refused(member: Browser, db) -> None:
    reply = member.post("/account/language", data={"language": "../it"})
    assert reply.status_code == 400
    assert not db.execute("SELECT 1 FROM members WHERE language NOT NULL").fetchone()


def test_one_request_does_not_change_the_next(browser, app) -> None:
    assert "Accedi" in browser().get("/login", headers=ITALIAN).text
    assert "Sign in" in browser().get("/login").text
    assert i18n.current() == "en"


def test_refusals_are_translated(browser, member, song) -> None:
    wrong = browser()
    wrong.headers.update(ITALIAN)
    assert "Nome utente o password errati." in wrong.log_in("marco", "x").text
    assert "Questa pagina non esiste." in wrong.get("/nothing").text
    reply = member.post(
        f"/uploads/{song}?name=a.txt&kind=stem", content=b"x", headers=ITALIAN
    )
    assert reply.json()["error"].startswith("Usa uno di questi formati: WAV")


def test_early_refusals_use_saved_language(admin, browser) -> None:
    admin.post("/account/language", data={"language": "it"})
    reply = admin.post("/uploads/logo", content=b"x" * 530_000)
    assert reply.status_code == 413
    assert reply.json()["error"] == "È troppo grande."
    assert "Questa pagina non esiste." in admin.get("/nothing").text
    wrong = browser().get("/login", headers=ITALIAN | {"host": "wrong.test"})
    assert wrong.status_code == 421
    assert "Apri il portale" in wrong.text


def test_public_form_errors_stay_in_the_browser_language(admin) -> None:
    admin.post("/account/language", data={"language": "it"})
    for path in ("/login", "/link/unused", "/passkeys/login"):
        reply = admin.post(path, content=b"x" * 70_000)
        assert reply.status_code == 413
        assert "too large" in reply.text
    assert '<html lang="en">' in admin.post("/login", data={}).text
    assert "È troppo grande." in admin.post("/passkeys/add", content=b"x" * 70_000).text


def test_plurals(italian) -> None:
    text = ("{count} minute", "{count} minutes")
    assert i18n.ngettext(*text, 1) == text[0]  # not a text of ours
    known = (
        "Too many attempts. Try again in {count} minute.",
        "Too many attempts. Try again in {count} minutes.",
    )
    assert i18n.ngettext(*known, 1).endswith("minuto.")
    assert i18n.ngettext(*known, 2).endswith("minuti.")


def test_dates_sizes_and_lists(italian) -> None:
    assert responses.format_day(1_799_150_400) == "5 gen 2027"
    assert responses.format_size(47_395_635) == "45,2 MB"
    assert responses.format_size(200 * 1024**2) == "200 MB"
    assert responses.format_choices(["Basso", "Voce"]) == "Basso o Voce"


# Instruments: members with different languages must find each other's parts.


def test_upgrade_merges_old_instrument_spellings(member, song, db, config) -> None:
    member.post(f"/uploads/{song}?kind=stem&name=a.wav&instrument=Banjo", content=b"x")
    db.execute("UPDATE files SET instrument = 'CHITARRA'")
    marco = db.execute("SELECT id FROM members WHERE username = 'marco'").fetchone()[0]
    db.executemany(
        "INSERT INTO member_instruments VALUES (?, ?)",
        [(marco, name) for name in ("Chitarra", "guitar", "Voce", "Banjo")],
    )
    db.execute("ALTER TABLE youtube DROP COLUMN external_message")
    forget_setlists(db)
    db.execute("PRAGMA user_version = 10")
    migrate(config.database)
    assert accounts.instruments(db, marco) == ["Banjo", "Guitar", "Vocals"]
    assert material.list_files(db, song)[0].instrument == "Guitar"
    assert "Your parts" in member.get(f"/songs/{song}").text


def test_usual_instruments_are_stored_in_one_language(member, other, db, song) -> None:
    form = {"chosen": "Drums", "other": "chitarra, Ukulele"}
    member.post("/account/instruments", data=form)
    marco = db.execute("SELECT id FROM members WHERE username = 'marco'").fetchone()[0]
    assert accounts.instruments(db, marco) == ["Drums", "Guitar", "Ukulele"]
    query = f"/uploads/{song}?kind=stem&name=a.wav&instrument=CHITARRA"
    assert other.post(query, content=b"x", headers=ITALIAN).status_code == 200
    assert material.list_files(db, song)[0].instrument == "Guitar"
    english = member.get(f"/songs/{song}").text
    assert "Your parts" in english
    assert "Guitar" in english
    page = member.get(f"/songs/{song}", headers=ITALIAN).text
    assert "Le tue parti" in page
    assert "Chitarra" in page
    assert 'value="Guitar"' not in page  # nor in the form that changes it


def test_file_names_are_understood_in_both_languages(app, db, italian) -> None:
    words = material.instrument_words(db)
    assert words["Guitar"] == words["Chitarra"] == words["gtr"] == "Chitarra"
    assert words["voci"] == "Voce"
    assert set(material.ALIASES.values()) <= set(accounts.INSTRUMENTS)


# Downloads run without a request, so their messages are translated when shown.


@pytest.mark.parametrize(
    ("reason", "translated"),
    [
        (
            "It's live, still being processed, or larger than 137 MB.",
            "più grande di 137 MB",
        ),
        ("Download", "Motivo: Download"),
        ("The downloaded recording is empty.", "La registrazione scaricata è vuota."),
    ],
)
def test_upgrade_of_old_download_failures(member, song, db, config, reason, translated):
    db.execute("ALTER TABLE youtube DROP COLUMN external_message")
    forget_setlists(db)
    db.execute("PRAGMA user_version = 11")
    db.execute(
        "INSERT INTO youtube (song_id, video, state, message, added_by)"
        " SELECT id, 'jNQXAC9IVRw', 'failed', ?, added_by FROM songs WHERE id = ?",
        (reason, song),
    )
    migrate(config.database)
    page = f"/songs/{song}"
    assert translated in member.get(page, headers=ITALIAN).text
    assert reason.replace("'", "&#39;") in member.get(page).text


def test_reasons_of_failed_downloads(member, song, db, tmp_path) -> None:
    marco = accounts.find_session(db, member.cookies["__Host-session"])
    assert marco
    youtube.save(db, marco, song, "https://youtu.be/jNQXAC9IVRw", 0, tmp_path)
    page = f"/songs/{song}"
    db.execute("UPDATE youtube SET message = ?", ("The download took too long.",))
    assert "Il download ha richiesto troppo tempo. Nuovo" in (
        member.get(page, headers=ITALIAN).text
    )
    # YouTube's own words stay as they are, and can't become part of the page.
    db.execute(
        "UPDATE youtube SET state = 'failed', external_message = 1, message = ?",
        ("<b>100% %(x)s</b>",),
    )
    for headers in ({}, ITALIAN):
        text = member.get(page, headers=headers).text
        assert "&lt;b&gt;100% %(x)s&lt;/b&gt;" in text
