"""Everything about setlists."""

import sqlite3
from typing import Annotated, Any, Literal, NamedTuple

from fastapi import APIRouter, Depends, Form, Request
from pydantic import Field
from starlette.responses import Response

from band_portal import gigs, setlists, songs
from band_portal.accounts import CurrentMember
from band_portal.errors import PortalError
from band_portal.songs import Stage
from band_portal.web.dependencies import Db, RowId, Session, sent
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

    form: Literal["name", "divider", "text"]
    text: str
    version: int  # of the setlist it may change
    entry_id: int | None = None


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


def setlist_context(
    db: sqlite3.Connection, setlist_id: int | None, *, past: bool
) -> dict[str, Any]:
    """Collect what is in a setlist. Stages don't matter once it was played."""
    found = setlists.entries(db, setlist_id) if setlist_id else []
    return {
        "entries": found,
        "length": setlists.length(found),
        "parts_of": setlists.part_lengths(found),
        "not_ready": 0 if past else setlists.not_ready(found),
        "marks": not past,
    }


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
    context = {
        "setlist": setlist,
        "played_at": gigs.find(db, setlist.gig_id) if setlist.gig_id else None,
        "used_by": gigs.using(db, setlist_id),
        "was_played": gigs.was_played(db, setlist_id),
        "refused": refused,
        **setlist_context(db, setlist_id, past=setlist.gig_id is not None),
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


@router.post("/setlists/{setlist_id}/dividers")
def add_divider(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    version: Annotated[int, Form()],
    text: Annotated[str, Form()] = "",
) -> Response:
    try:
        setlists.add_divider(db, setlist_id, text, version)
    except PortalError as error:
        refused = Refused("divider", text, version)
        return setlist_page(request, db, session, setlist_id, error, refused=refused)
    return see(f"/setlists/{setlist_id}?done=setlist")


@router.post("/setlists/{setlist_id}/entries/{entry_id}/text")
def set_text(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    entry_id: RowId,
    version: Annotated[int, Form()],
    text: Annotated[str, Depends(sent("text"))],
) -> Response:
    try:
        setlists.set_text(db, setlist_id, entry_id, text, version)
    except PortalError as error:
        refused = Refused("text", text, version, entry_id)
        return setlist_page(request, db, session, setlist_id, error, refused=refused)
    return see(f"/setlists/{setlist_id}?done=setlist#entry-{entry_id}")


@router.post("/setlists/{setlist_id}/entries/{entry_id}/move")
def move(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    entry_id: RowId,
    to: Annotated[int, Form()],
    version: Annotated[int, Form()],
) -> Response:
    try:
        setlists.move(db, setlist_id, entry_id, to, version)
    except PortalError as error:
        return setlist_page(request, db, session, setlist_id, error)
    return see(f"/setlists/{setlist_id}#entry-{entry_id}")


@router.post("/setlists/{setlist_id}/entries/{entry_id}/remove")
def remove(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    entry_id: RowId,
    version: Annotated[int, Form()],
) -> Response:
    try:
        setlists.remove(db, setlist_id, entry_id, version)
    except PortalError as error:
        return setlist_page(request, db, session, setlist_id, error)
    return see(f"/setlists/{setlist_id}?done=setlist")


@router.post("/setlists/{setlist_id}/duplicate")
def duplicate(db: Db, _session: Session, setlist_id: RowId) -> Response:
    return see(f"/setlists/{setlists.duplicate(db, setlist_id)}?done=duplicated")


@router.post("/setlists/{setlist_id}/delete")
def delete(request: Request, db: Db, session: Session, setlist_id: RowId) -> Response:
    try:
        setlists.delete(db, setlist_id)
    except PortalError as error:
        return setlist_page(request, db, session, setlist_id, error)
    return see("/setlists?done=setlist-deleted")


@router.get("/setlists/{setlist_id}/print")
def print_setlist(
    request: Request, db: Db, session: Session, setlist_id: RowId
) -> Response:
    context = {
        "heading": setlists.find(db, setlist_id).name,
        "lines": [],
        "entries": setlists.entries(db, setlist_id),
        "back": f"/setlists/{setlist_id}",
    }
    return member_page(request, db, session, "print.html", context)
