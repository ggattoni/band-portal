"""Everything about gigs."""

import sqlite3
from typing import Annotated, Literal, NamedTuple

from fastapi import APIRouter, Depends, Form, Request
from starlette.responses import Response

from band_portal import gigs, setlists
from band_portal.accounts import CurrentMember
from band_portal.errors import PortalError
from band_portal.gigs import Details, Pick
from band_portal.i18n import gettext as _
from band_portal.web.dependencies import Db, RowId, Session, sent
from band_portal.web.responses import format_date, member_page, see
from band_portal.web.setlists import setlist_context

router = APIRouter()


class GigForm(NamedTuple):
    """What the form for a gig holds."""

    details: Details
    setlist: str = "none"
    version: int = 0  # of the gig it may replace
    seen: str = ""  # the setlist it offered as the current one
    drop: int | None = None  # version of the gig's own copy that saving loses


def read_pick(setlist: str) -> Pick:
    """Understand which setlist was chosen."""
    if setlist in ("none", "new", "keep"):
        return setlist
    if not (setlist.isascii() and setlist.isdigit()):
        raise PortalError(_("Choose one of the setlists."))
    # SQLite can't look up longer numbers, and no setlist has one.
    return int(setlist) if len(setlist) <= 18 else 0


def new_gig_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    form: GigForm,
    error: PortalError | None = None,
) -> Response:
    """Show the form for a new gig."""
    context = {"form": form, "shared": setlists.list_shared(db)}
    return member_page(request, db, session, "new_gig.html", context, error)


def gig_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    gig_id: int,
    error: PortalError | None = None,
    form: GigForm | None = None,
) -> Response:
    """Show a gig, with what a refused form held put back."""
    gig = gigs.find(db, gig_id)
    if form and error and error.status == 409:
        # They now see the newer gig and what would be lost, so may save again.
        drop = error.version if isinstance(error, gigs.WouldDropCopy) else None
        form = form._replace(version=gig.version, drop=drop)
    shared = setlists.list_shared(db)
    pick = str(gig.pick)
    if form:
        # Show the current setlist unless they chose another that can still be chosen.
        offered = {"none", "new", pick, *(str(one.id) for one in shared)}
        kept = form.setlist == form.seen or form.setlist not in offered
        form = form._replace(setlist=pick if kept else form.setlist, seen=pick)
    saved = GigForm(
        Details(gig.name, gig.place, gig.date or "", gig.time or "", gig.note),
        pick,
        gig.version,
        pick,
    )
    context = {
        "gig": gig,
        "form": form or saved,
        "refused": form is not None,
        "shared": shared,
        **setlist_context(db, gig.shown_id, past=gig.is_past),
    }
    return member_page(request, db, session, "gig.html", context, error)


@router.get("/gigs")
def list_gigs(
    request: Request,
    db: Db,
    session: Session,
    when: Literal["upcoming", "past"] = "upcoming",
) -> Response:
    found = gigs.past(db) if when == "past" else gigs.upcoming(db)
    context = {
        "when": when,
        "dated": [gig for gig in found if gig.date],
        "undated": [gig for gig in found if not gig.date],
    }
    return member_page(request, db, session, "gigs.html", context)


@router.get("/gigs/new")
def new_gig(request: Request, db: Db, session: Session) -> Response:
    return new_gig_page(request, db, session, GigForm(Details("")))


@router.post("/gigs/new")
def add_gig(
    request: Request,
    db: Db,
    session: Session,
    name: Annotated[str, Form()] = "",
    place: Annotated[str, Form()] = "",
    date: Annotated[str, Form()] = "",
    time: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    setlist: Annotated[str, Form()] = "none",
) -> Response:
    details = Details(name, place, date, time, note)
    try:
        gig_id = gigs.add(db, details, read_pick(setlist))
    except PortalError as error:
        form = GigForm(details, setlist)
        return new_gig_page(request, db, session, form, error)
    return saved_gig(db, gig_id, setlist)


def saved_gig(db: sqlite3.Connection, gig_id: int, setlist: str) -> Response:
    """Go to the gig, or to the setlist it just got, to fill it in."""
    if setlist == "new":
        return see(f"/setlists/{gigs.find(db, gig_id).shown_id}?done=gig")
    return see(f"/gigs/{gig_id}?done=gig")


@router.get("/gigs/{gig_id}")
def gig(request: Request, db: Db, session: Session, gig_id: RowId) -> Response:
    return gig_page(request, db, session, gig_id)


@router.post("/gigs/{gig_id}")
def edit_gig(
    request: Request,
    db: Db,
    session: Session,
    gig_id: RowId,
    version: Annotated[int, Form()],
    place: Annotated[str, Depends(sent("place"))],
    date: Annotated[str, Depends(sent("date"))],
    time: Annotated[str, Depends(sent("time"))],
    note: Annotated[str, Depends(sent("note"))],
    setlist: Annotated[str, Depends(sent("setlist"))],
    name: Annotated[str, Form()] = "",
    drop: Annotated[int | None, Form()] = None,
    seen: Annotated[str, Form()] = "",
) -> Response:
    details = Details(name, place, date, time, note)
    try:
        was = read_pick(seen) if seen else None
        gigs.edit(db, gig_id, details, read_pick(setlist), version, drop, was)
    except PortalError as error:
        form = GigForm(details, setlist, version, seen)
        return gig_page(request, db, session, gig_id, error, form)
    return saved_gig(db, gig_id, setlist)


@router.post("/gigs/{gig_id}/correct")
def correct_gig(db: Db, _session: Session, gig_id: RowId) -> Response:
    return see(f"/setlists/{gigs.correct(db, gig_id)}")


@router.post("/gigs/{gig_id}/delete")
def delete_gig(db: Db, _session: Session, gig_id: RowId) -> Response:
    gigs.delete(db, gig_id)
    return see("/gigs?done=gig-deleted")


@router.get("/gigs/{gig_id}/print")
def print_gig(request: Request, db: Db, session: Session, gig_id: RowId) -> Response:
    gig = gigs.find(db, gig_id)
    when = [format_date(gig.date) if gig.date else "", gig.time or ""]
    context = {
        "heading": gig.name,
        "lines": [line for line in (gig.place, ", ".join(filter(None, when))) if line],
        "entries": setlists.entries(db, gig.shown_id) if gig.shown_id else [],
        "back": f"/gigs/{gig_id}",
    }
    return member_page(request, db, session, "print.html", context)
