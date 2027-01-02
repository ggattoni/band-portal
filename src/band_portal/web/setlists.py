"""Everything about setlists."""

import sqlite3
from typing import Annotated, Any, Literal, NamedTuple
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, Query, Request
from pydantic import Field
from starlette.responses import Response

from band_portal import gigs, setlists, songs
from band_portal.accounts import CurrentMember
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.songs import Stage
from band_portal.web.dependencies import Db, RowId, Session, sent
from band_portal.web.responses import creation_context, member_page, see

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
    submission: str = ""
    separate: str = ""
    baseline: str = ""
    review: bool = False


def setlists_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    name: str = "",
    error: PortalError | None = None,
    submission: str = "",
    separate: str = "",
) -> Response:
    """Show the shared setlists, and the form for a new one."""
    context = {
        "shown": setlists.list_shared(db),
        "name": name,
        **creation_context(
            submission,
            separate,
            error,
            setlists.original_setlist(db, submission) if separate else None,
        ),
    }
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
    gig_id: int | None = None,
) -> Response:
    """Show a setlist, with what a refused form held put back."""
    submission = refused.submission if refused else ""
    separate = refused.separate if refused else ""
    with transaction(db, read_only=True):
        try:
            setlist = setlists.find(db, setlist_id)
        except PortalError as missing:
            if missing.status != 404 or not refused:
                raise
            return member_page(
                request,
                db,
                session,
                "error.html",
                {"message": missing.message, "draft": refused.text},
                missing,
            )
        contents = setlist_context(db, setlist_id, past=setlist.gig_id is not None)
        played_at = gigs.find(db, setlist.gig_id) if setlist.gig_id else None
        used_by = gigs.using(db, setlist_id)
        was_played = gigs.was_played(db, setlist_id)
        saved_gig = gigs.find(db, gig_id) if gig_id else None
        original_id = (
            setlists.original_divider(db, setlist_id, submission) if separate else None
        )
    if refused and refused.version != setlist.version:
        saved = None
        if refused.form == "name":
            saved = setlist.name
        elif refused.form == "text":
            saved = next(
                (
                    entry.text
                    for entry in contents["entries"]
                    if entry.id == refused.entry_id
                ),
                None,
            )
        if saved is not None and setlists.field_stamp(saved) != refused.baseline:
            # Keep the old version unless the member checks the reviewed revision.
            refused = refused._replace(review=True)
        elif error and error.status == 409:
            refused = refused._replace(version=setlist.version)
    context = {
        "setlist": setlist,
        "played_at": played_at,
        "saved_gig": saved_gig,
        "used_by": used_by,
        "was_played": was_played,
        "refused": refused,
        "duplicate_id": uuid4().hex,
        **creation_context(submission, separate, error, original_id),
        **contents,
    }
    return member_page(request, db, session, "setlist.html", context, error)


@router.get("/setlists")
def list_setlists(request: Request, db: Db, session: Session) -> Response:
    return setlists_page(request, db, session)


@router.post("/setlists/new")
def create(
    request: Request,
    db: Db,
    session: Session,
    name: Annotated[str, Form()] = "",
    submission: Annotated[str, Form(pattern="^[0-9a-f]{32}$")] = "",
    separate: Annotated[str, Form(pattern="^[0-9a-f]{32}$")] = "",
) -> Response:
    try:
        setlist_id = setlists.create_shared(db, name, separate or submission)
    except PortalError as error:
        return setlists_page(request, db, session, name, error, submission, separate)
    return see(f"/setlists/{setlist_id}")


@router.get("/setlists/{setlist_id}")
def setlist(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    gig: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
) -> Response:
    return setlist_page(request, db, session, setlist_id, gig_id=gig)


@router.post("/setlists/{setlist_id}/rename")
def rename(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    version: Annotated[int, Form()],
    name: Annotated[str, Form()] = "",
    baseline: Annotated[str, Form()] = "",
    overwrite: Annotated[int | None, Form()] = None,
) -> Response:
    try:
        setlists.rename(
            db, setlist_id, name, overwrite if overwrite is not None else version
        )
    except PortalError as error:
        refused = Refused("name", name, version, baseline=baseline)
        return setlist_page(request, db, session, setlist_id, error, refused=refused)
    return see(f"/setlists/{setlist_id}?done=setlist")


@router.get("/setlists/{setlist_id}/add")
def pick_songs(
    request: Request, db: Db, session: Session, setlist_id: RowId
) -> Response:
    with transaction(db, read_only=True):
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
    submission: Annotated[str, Form(pattern="^[0-9a-f]{32}$")] = "",
    separate: Annotated[str, Form(pattern="^[0-9a-f]{32}$")] = "",
) -> Response:
    try:
        added = setlists.add_divider(
            db, setlist_id, text, version, separate or submission
        )
    except PortalError as error:
        refused = Refused(
            "divider", text, version, submission=submission, separate=separate
        )
        return setlist_page(request, db, session, setlist_id, error, refused=refused)
    return see(f"/setlists/{setlist_id}?done=setlist&added={added}")


@router.post("/setlists/{setlist_id}/entries/{entry_id}/text")
def set_text(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    entry_id: RowId,
    version: Annotated[int, Form()],
    text: Annotated[str, Depends(sent("text"))],
    baseline: Annotated[str, Form()] = "",
    overwrite: Annotated[int | None, Form()] = None,
) -> Response:
    try:
        setlists.set_text(
            db,
            setlist_id,
            entry_id,
            text,
            overwrite if overwrite is not None else version,
        )
    except PortalError as error:
        refused = Refused("text", text, version, entry_id, baseline=baseline)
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
    confirm: Annotated[Literal["yes"] | None, Form()] = None,
) -> Response:
    try:
        setlists.remove(db, setlist_id, entry_id, version, confirmed=confirm == "yes")
    except PortalError as error:
        return setlist_page(request, db, session, setlist_id, error)
    return see(f"/setlists/{setlist_id}?done=setlist")


@router.post("/setlists/{setlist_id}/duplicate")
def duplicate(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    version: Annotated[int, Form()],
    duplicate_id: Annotated[str, Form(pattern="^[0-9a-f]{32}$")],
) -> Response:
    try:
        made = setlists.duplicate(db, setlist_id, version, duplicate_id)
    except PortalError as error:
        return setlist_page(request, db, session, setlist_id, error)
    return see(f"/setlists/{made}?done=duplicated")


@router.post("/setlists/{setlist_id}/delete")
def delete(
    request: Request,
    db: Db,
    session: Session,
    setlist_id: RowId,
    version: Annotated[int, Form()],
    confirm: Annotated[Literal["yes"], Form()],  # noqa: ARG001 - validated by FastAPI
) -> Response:
    try:
        setlists.delete(db, setlist_id, version)
    except PortalError as error:
        return setlist_page(request, db, session, setlist_id, error)
    return see("/setlists?done=setlist-deleted")


@router.get("/setlists/{setlist_id}/print")
def print_setlist(
    request: Request, db: Db, session: Session, setlist_id: RowId
) -> Response:
    with transaction(db, read_only=True):
        heading = setlists.find(db, setlist_id).label
        entries = setlists.entries(db, setlist_id)
    context = {
        "heading": heading,
        "lines": [],
        "entries": entries,
        "back": f"/setlists/{setlist_id}",
    }
    return member_page(request, db, session, "print.html", context)
