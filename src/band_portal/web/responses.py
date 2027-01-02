"""What pages share when they answer: templates, notices, redirects and errors."""

import sqlite3
from collections import Counter
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from babel import dates
from babel.lists import format_list
from babel.numbers import format_decimal
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from band_portal import (
    accounts,
    band,
    gigs,
    i18n,
    material,
    passwords,
    setlists,
    songs,
    youtube,
)
from band_portal.accounts import CurrentMember
from band_portal.config import Config
from band_portal.db import connect
from band_portal.errors import AlreadyCreated, PortalError
from band_portal.i18n import N_
from band_portal.i18n import gettext as _

PACKAGE = Path(__file__).parent.parent  # templates/ and static/ are next to web/
NOTICES = {
    "again": N_("Your change wasn't made. Now that you've signed in, make it again."),
    "instruments": N_("Instruments saved."),
    "password": N_("Password changed. You're signed out everywhere else."),
    "password-only": N_(
        "Password changed. You're signed out everywhere else. Your passkeys still work:"
        " remove any you don't recognize."
    ),
    "passkey": N_("Passkey added."),
    "removed": N_("Passkey removed. You're signed out everywhere else."),
    "renamed": N_("Passkey name saved."),
    "others": N_("You're signed out everywhere else."),
    "members": N_("Saved."),
    "added": N_("Song added."),
    "details": N_("Song saved."),
    "moved": N_("Song moved."),
    "voted": N_("Vote saved. You can change it while the song is a proposal."),
    "note": N_("Note saved."),
    "files": N_("Files added."),
    "file": N_("File saved."),
    "trash": N_("File moved to the trash. It stays there for {days} days."),
    "restored": N_("File restored."),
    "link": N_("Link saved."),
    "band": N_("Band saved."),
    "language": N_("Language saved."),
    "unlinked": N_("Link removed."),
    "gig": N_("Gig saved."),
    "gig-deleted": N_("Gig deleted."),
    "setlist": N_("Setlist saved."),
    "duplicated": N_("This is the copy. Give it a name of its own."),
    "setlist-deleted": N_("Setlist deleted."),
}


LABELS: dict[str, str] = {  # what is stored as a word
    "proposed": N_("Proposed"),
    "approved": N_("Approved"),
    "rehearsing": N_("Rehearsing"),
    "repertoire": N_("Repertoire"),
    "archived": N_("Archived"),
    "retired": N_("Retired"),
    "yes": N_("Yes"),
    "maybe": N_("Maybe"),
    "no": N_("No"),
    "stem": N_("stem"),
    "sheet": N_("sheet"),
}


def format_label(word: str) -> str:
    """Write a stage, a vote or a kind of part in the member's language."""
    return _(LABELS[word])


def format_day(seconds: int) -> str:
    """Write a date like 5 Jan 2027, in the time zone the host set with TZ."""
    day = datetime.fromtimestamp(seconds, UTC).astimezone()
    return dates.format_date(day, "d MMM y", locale=i18n.current())


def format_date(day: str) -> str:
    """Write the date of a gig, like Sat 10 Jul 2027."""
    written = date.fromisoformat(day)
    return dates.format_date(written, "EEE d MMM y", locale=i18n.current())


def format_size(size: int) -> str:
    """Write a file size like 45.2 MB, or 200 MB."""
    if size < 1024**2:
        return f"{max(1, round(size / 1024))} KB"
    return format_decimal(size / 1024**2, "0.#", locale=i18n.current()) + " MB"


def format_duration(seconds: float) -> str:
    """Write the length of a recording like 3:05."""
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}:{rest:02}"


def format_choices(names: list[str]) -> str:
    """Write alternatives like "Guitar or Bass"."""
    return format_list(names, "or", locale=i18n.current())


def attachment(name: str) -> str:
    """Write the header that makes a browser save a file under a name."""
    return f"attachment; filename*=UTF-8''{quote(name)}"


def shared_context(request: Request) -> dict[str, Any]:
    """Give every page, even an error, the band's look and the language."""
    with closing(connect(request.app.state.config.database)) as db:
        return {
            "band": band.find(db),
            "language": i18n.current(),
            "script_texts": i18n.script_texts(),
        }


templates = Jinja2Templates(PACKAGE / "templates", context_processors=[shared_context])
templates.env.add_extension("jinja2.ext.i18n")
templates.env.policies["ext.i18n.trimmed"] = True
templates.env.install_gettext_callables(  # ty: ignore[missing-attribute]
    _, i18n.ngettext, newstyle=True
)
MODULES: dict[str, Any] = {  # for their limits and lists
    "accounts": accounts,
    "bands": band,
    "gigs": gigs,
    "material": material,
    "passwords": passwords,
    "setlists": setlists,
    "songs": songs,
    "youtube": youtube,
}
templates.env.globals.update(MODULES)
templates.env.filters["accent"] = band.readable
templates.env.filters["choices"] = format_choices
templates.env.filters["instrument"] = accounts.shown_instrument
templates.env.filters["label"] = format_label
templates.env.filters["day"] = format_day
templates.env.filters["date"] = format_date
templates.env.filters["counts"] = Counter
templates.env.filters["size"] = format_size
templates.env.filters["duration"] = format_duration


def creation_context(
    submission: str, separate: str, error: PortalError | None, original_id: int | None
) -> dict[str, str | int | None]:
    """Keep both IDs on validation errors. Only a consumed ID needs a new one."""
    if isinstance(error, AlreadyCreated):
        submission = separate or submission
        separate = uuid4().hex
        original_id = error.original_id
    return {
        "submission": submission or uuid4().hex,
        "separate": separate,
        "original_id": original_id,
    }


def member_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    template: str,
    context: dict[str, Any],
    error: PortalError | None = None,
) -> Response:
    """Show a page with the menu, and what the last form did or why it failed."""
    notice = NOTICES.get(request.query_params.get("done", ""))
    context = {
        "me": session,
        "votes_waiting": songs.count_to_vote(db, session.id),
        "notice": notice and _(notice).format(days=material.TRASH_DAYS),
        "error": error and error.message,
        **context,
    }
    status = error.status if error else 200
    return templates.TemplateResponse(request, template, context, status)


def see(path: str) -> RedirectResponse:
    """Redirect after a form."""
    return RedirectResponse(path, 303)


def sign_in(
    request: Request,
    db: sqlite3.Connection,
    config: Config,
    response: Response,
    token: str,
) -> Response:
    """Replace this browser's session with a new one."""
    if old := request.cookies.get(config.cookie):
        accounts.end_session(db, old)
    response.set_cookie(
        config.cookie,
        token,
        max_age=accounts.SESSION_LIFETIME,
        secure=config.secure,
        httponly=True,
        samesite="lax",
    )
    return response


def error_response(
    request: Request,
    message: str,
    status: int,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """Explain an error as JSON to our script, or as a page to everyone else."""
    path = request.url.path
    if path.startswith(("/passkeys/", "/uploads/")) or path == "/band/logo/remove":
        return JSONResponse({"error": message}, status, headers)
    return templates.TemplateResponse(
        request, "error.html", {"message": message}, status, headers
    )
