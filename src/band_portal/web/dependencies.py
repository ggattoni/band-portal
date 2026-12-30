"""What a request needs before a page runs: settings, database and who is asking."""

import sqlite3
import time
from collections.abc import Awaitable, Callable, Iterator
from typing import Annotated

from fastapi import Depends, Path, Request
from fastapi.exceptions import RequestValidationError

from band_portal import accounts, i18n
from band_portal.accounts import CurrentMember
from band_portal.config import Config
from band_portal.db import connect
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _

FRESH_FOR = 15 * 60  # how long after signing in sensitive changes are allowed
FORM_TIME = 5 * 60  # how long a page leaves to fill in a sensitive form


class GoTo(Exception):
    """Stop handling the request and send the browser elsewhere."""

    def __init__(self, path: str) -> None:
        """Keep the path to go to."""
        self.path = path


def get_config(request: Request) -> Config:
    """Return the app's settings."""
    return request.app.state.config


Settings = Annotated[Config, Depends(get_config)]


def get_db(config: Settings) -> Iterator[sqlite3.Connection]:
    """Open a database connection for one request."""
    db = connect(config.database)
    try:
        yield db
    finally:
        db.close()


def get_wake(request: Request) -> Callable[[], None]:
    """Return what makes the background work look for something to do."""
    return request.app.state.jobs.wake


Wake = Annotated[Callable[[], None], Depends(get_wake)]


def sent(field: str) -> Callable[[Request], Awaitable[str]]:
    """Read a form field that may be empty but not missing.

    FastAPI treats both the same. Use this where saving an empty field erases
    something, so that a broken or partial form can't do it by accident.
    """

    async def read(request: Request) -> str:
        value = (await request.form()).get(field)
        if not isinstance(value, str):
            raise RequestValidationError([])
        return value

    return read


# An id in a path. SQLite can't look up numbers over 64 bits.
RowId = Annotated[int, Path(ge=1, le=2**63 - 1)]
Db = Annotated[sqlite3.Connection, Depends(get_db)]


def signed_in(request: Request, db: Db, config: Settings) -> CurrentMember:
    """Require a signed-in member."""
    session = accounts.find_session(db, request.cookies.get(config.cookie, ""))
    if session is None:
        raise GoTo("/login")
    i18n.use(session.language)
    return session


Session = Annotated[CurrentMember, Depends(signed_in)]


def needs_passkey_login(session: CurrentMember) -> bool:
    """Whether an admin with a passkey is signed in with only a password."""
    return (
        session.is_admin and session.passkey_count > 0 and session.method != "passkey"
    )


def is_fresh(session: CurrentMember, spare: int = 0) -> bool:
    """Whether sensitive changes are allowed now and for `spare` more seconds."""
    expires_at = session.authenticated_at + FRESH_FOR
    return expires_at >= time.time() + spare and not needs_passkey_login(session)


def recently_signed_in(request: Request, session: Session) -> CurrentMember:
    """Require a recent sign-in, so an unattended phone can't change access."""
    if not is_fresh(session):
        page = "/members" if request.url.path.startswith("/members") else "/account"
        raise GoTo(f"/login?next={page}?done=again")
    return session


def admin(request: Request, session: Session) -> CurrentMember:
    """Require an admin who signed in with a passkey."""
    if not session.is_admin:
        raise PortalError(_("Only admins can see this page."), 403)
    if session.passkey_count == 0:
        raise GoTo("/account")
    if needs_passkey_login(session):
        page = "/members" if request.url.path.startswith("/members") else "/band"
        raise GoTo(f"/login?next={page}")
    return session


FreshSession = Annotated[CurrentMember, Depends(recently_signed_in)]
Admin = Annotated[CurrentMember, Depends(admin)]


def fresh_admin(session: Admin, _: FreshSession) -> CurrentMember:
    """Require an admin who signed in recently."""
    return session


FreshAdmin = Annotated[CurrentMember, Depends(fresh_admin)]
