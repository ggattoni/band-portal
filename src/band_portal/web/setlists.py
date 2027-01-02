"""Everything about setlists."""

import sqlite3
from typing import Annotated, Literal, NamedTuple

from fastapi import APIRouter, Form, Request
from starlette.responses import Response

from band_portal import setlists
from band_portal.accounts import CurrentMember
from band_portal.errors import PortalError
from band_portal.web.dependencies import Db, RowId, Session
from band_portal.web.responses import member_page, see

router = APIRouter()


class Refused(NamedTuple):
    """What a form on the setlist's page held, when it was refused."""

    form: Literal["name"]
    text: str
    version: int  # of the setlist it may change


def setlists_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    name: str = "",
    error: PortalError | None = None,
) -> Response:
    """Show the shared setlists, and the form for a new one."""
    context = {"shown": setlists.list_shared(db), "name": name}
    return member_page(request, db, session, "setlists.html", context, error)


def setlist_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    setlist_id: int,
    error: PortalError | None = None,
    *,
    refused: Refused | None = None,
) -> Response:
    """Show a setlist, with what a refused form held put back."""
    setlist = setlists.find(db, setlist_id)
    if refused and error and error.status == 409:
        # They now see the newer setlist, so may change it.
        refused = refused._replace(version=setlist.version)
    context = {"setlist": setlist, "refused": refused}
    return member_page(request, db, session, "setlist.html", context, error)


@router.get("/setlists")
def list_setlists(request: Request, db: Db, session: Session) -> Response:
    return setlists_page(request, db, session)


@router.post("/setlists/new")
def create(
    request: Request, db: Db, session: Session, name: Annotated[str, Form()] = ""
) -> Response:
    try:
        setlist_id = setlists.create(db, name)
    except PortalError as error:
        return setlists_page(request, db, session, name, error)
    return see(f"/setlists/{setlist_id}")


@router.get("/setlists/{setlist_id}")
def setlist(request: Request, db: Db, session: Session, setlist_id: RowId) -> Response:
    return setlist_page(request, db, session, setlist_id)


@router.post("/setlists/{setlist_id}/rename")
def rename(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    version: Annotated[int, Form()],
    name: Annotated[str, Form()] = "",
) -> Response:
    try:
        setlists.rename(db, setlist_id, name, version)
    except PortalError as error:
        refused = Refused("name", name, version)
        return setlist_page(request, db, session, setlist_id, error, refused=refused)
    return see(f"/setlists/{setlist_id}?done=setlist")
