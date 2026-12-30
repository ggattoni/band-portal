"""What pages share when they answer: templates, notices, redirects and errors."""

import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from band_portal import accounts, material, passwords, songs, youtube
from band_portal.accounts import CurrentMember
from band_portal.config import Config
from band_portal.errors import PortalError

PACKAGE = Path(__file__).parent.parent  # templates/ and static/ are next to web/
NOTICES = {
    "again": "Your change wasn't made. Now that you've signed in, make it again.",
    "instruments": "Instruments saved.",
    "password": "Password changed. You're signed out everywhere else.",
    "passkey": "Passkey added.",
    "removed": "Passkey removed.",
    "renamed": "Passkey name saved.",
    "others": "You're signed out everywhere else.",
    "members": "Saved.",
    "added": "Song added.",
    "details": "Song saved.",
    "moved": "Song moved.",
    "voted": "Vote saved. You can change it while the song is a proposal.",
    "note": "Note saved.",
    "files": "Files added.",
    "file": "File saved.",
    "trash": f"File moved to the trash. It stays there for {material.TRASH_DAYS} days.",
    "restored": "File restored.",
    "link": "Link saved.",
    "unlinked": "Link removed.",
}


def format_day(seconds: int) -> str:
    """Write a date like 5 Jan 2027, in the time zone the host set with TZ."""
    day = datetime.fromtimestamp(seconds, UTC).astimezone()
    return f"{day.day} {day:%b %Y}"


def format_size(size: int) -> str:
    """Write a file size like 45.2 MB, or 200 MB."""
    if size < 1024**2:
        return f"{max(1, round(size / 1024))} KB"
    return f"{size / 1024**2:.1f}".removesuffix(".0") + " MB"


def format_duration(seconds: float) -> str:
    """Write the length of a recording like 3:05."""
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}:{rest:02}"


def attachment(name: str) -> str:
    """Write the header that makes a browser save a file under a name."""
    return f"attachment; filename*=UTF-8''{quote(name)}"


templates = Jinja2Templates(PACKAGE / "templates")
MODULES: dict[str, Any] = {  # for their limits and lists
    "accounts": accounts,
    "material": material,
    "passwords": passwords,
    "songs": songs,
    "youtube": youtube,
}
templates.env.globals.update(MODULES)
templates.env.filters["day"] = format_day
templates.env.filters["size"] = format_size
templates.env.filters["duration"] = format_duration


def member_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    template: str,
    context: dict[str, Any],
    error: PortalError | None = None,
) -> Response:
    """Show a page with the menu, and what the last form did or why it failed."""
    context = {
        "me": session,
        "votes_waiting": songs.count_to_vote(db, session.id),
        "notice": NOTICES.get(request.query_params.get("done", "")),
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
    if request.url.path.startswith(("/passkeys/", "/uploads/")):
        return JSONResponse({"error": message}, status, headers)
    return templates.TemplateResponse(
        request, "error.html", {"message": message}, status, headers
    )
