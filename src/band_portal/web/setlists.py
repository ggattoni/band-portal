"""Everything about setlists."""

import sqlite3
from typing import Annotated, Literal, NamedTuple

from fastapi import APIRouter, Form, Request
from pydantic import Field
from starlette.responses import Response

from band_portal import setlists, songs
from band_portal.accounts import CurrentMember
from band_portal.errors import PortalError
from band_portal.songs import Stage
from band_portal.web.dependencies import Db, RowId, Session
from band_portal.web.responses import member_page, see

router = APIRouter()
# The likeliest songs first.
PICK_ORDER: tuple[Stage, ...] = (
    "repertoire",
    "rehearsing",
    "approved",
    "proposed",
    "retired",
    "archived",
)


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
    found = setlists.entries(db, setlist_id)
    context = {
        "setlist": setlist,
        "entries": found,
        "length": setlists.length(found),
        "parts_of": setlists.part_lengths(found),
        "not_ready": setlists.not_ready(found),
        "refused": refused,
    }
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


@router.get("/setlists/{setlist_id}/add")
def pick_songs(
    request: Request, db: Db, session: Session, setlist_id: RowId
) -> Response:
    context = {
        "setlist": setlists.find(db, setlist_id),
        "there": {entry.song_id for entry in setlists.entries(db, setlist_id)},
        "choices": {stage: songs.list_songs(db, stage) for stage in PICK_ORDER},
    }
    return member_page(request, db, session, "add_songs.html", context)


@router.post("/setlists/{setlist_id}/add")
def add_songs(
    db: Db,
    _session: Session,
    setlist_id: RowId,
    song: Annotated[
        list[Annotated[int, Field(ge=1, le=2**63 - 1)]] | None, Form()
    ] = None,
) -> Response:
    setlists.add_songs(db, setlist_id, song or [])
    return see(f"/setlists/{setlist_id}?done=setlist")
