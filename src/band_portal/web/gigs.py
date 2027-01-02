"""Everything about gigs."""

import sqlite3
from typing import Annotated, Literal, NamedTuple
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, Request
from starlette.responses import Response

from band_portal import gigs, setlists
from band_portal.accounts import CurrentMember
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.gigs import Details, Pick
from band_portal.i18n import gettext as _
from band_portal.web.dependencies import Db, RowId, Session, sent
from band_portal.web.responses import creation_context, format_date, member_page, see
from band_portal.web.setlists import setlist_context

router = APIRouter()


class GigForm(NamedTuple):
    """What the form for a gig holds."""

    details: Details
    setlist: str = "none"
    version: int = 0  # of the gig it may replace
    seen: str = ""  # the setlist it offered as the current one
    drop: int | None = None  # version of the gig's own copy under review
    destination_id: int | None = None


def read_pick(setlist: str) -> Pick:
    """Understand which setlist was chosen."""
    if setlist in ("none", "new", "keep"):
        return setlist
    if not (setlist.isascii() and setlist.isdigit()):
        raise PortalError(_("Choose one of the setlists."))
    # SQLite can't look up longer numbers, and no setlist has one.
    return int(setlist) if len(setlist) <= 18 else 0


def available_choice(
    form: GigForm, shared: list[setlists.Setlist], current: str = "none"
) -> GigForm:
    """Leave a vanished choice blank rather than silently selecting another."""
    if form.setlist not in {"none", "new", current, *(str(one.id) for one in shared)}:
        return form._replace(setlist="")
    return form


def new_gig_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    form: GigForm,
    error: PortalError | None = None,
    submission: str = "",
    separate: str = "",
) -> Response:
    """Show the form for a new gig."""
    shared = setlists.list_shared(db)
    context = {
        "form": available_choice(form, shared),
        **creation_context(
            submission,
            separate,
            error,
            gigs.original_gig(db, submission) if separate else None,
        ),
        "shared": shared,
        "baseline": {**Details("")._asdict(), "setlist": "none"},
    }
    return member_page(request, db, session, "new_gig.html", context, error)


def gig_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    gig_id: int,
    error: PortalError | None = None,
    form: GigForm | None = None,
    submission: str = "",
) -> Response:
    """Show a gig, with what a refused form held put back."""
    with transaction(db, read_only=True):
        try:
            gig = gigs.find(db, gig_id)
        except PortalError as missing:
            if missing.status != 404 or not form:
                raise
            choices = {str(item.id): item.label for item in setlists.list_shared(db)}
            choices.update(
                {
                    "keep": _("Keep what was played"),
                    "none": _("None yet"),
                    "new": _("Start a new one"),
                }
            )
            pick = choices.get(form.setlist, form.setlist)
            draft = "\n".join(
                (*form.details[:4], f"{_('Setlist')}: {pick}", form.details.note)
            )
            return member_page(
                request,
                db,
                session,
                "error.html",
                {"message": missing.message, "draft": draft},
                missing,
            )
        shared = setlists.list_shared(db)
        contents = setlist_context(db, gig.shown_id, past=gig.is_past)
    if form and error and error.status == 409:
        # They now see the newer gig and what would be lost, so may save again.
        if isinstance(error, gigs.CopyWarning) and error.snapshot != (
            gig.version,
            gig.copy_id,
            gig.copy_version,
            gig.setlist_id,
        ):
            error = gigs.changed_gig()
        drop = gig.copy_version if isinstance(error, gigs.CopyWarning) else None
        form = form._replace(version=gig.version, drop=drop)
    pick = str(gig.pick)
    fresh_edit = isinstance(error, gigs.AlreadyUpdated)
    if fresh_edit and form:
        submission = ""
        form = form._replace(setlist=pick)
    if form:
        if form.setlist == form.seen and form.seen:
            form = form._replace(setlist=pick)
        form = available_choice(form, shared, pick)
        # A blank selector has no untouched choice, even if the member later
        # explicitly chooses the association the gig used to have.
        form = form._replace(seen=pick if form.setlist and form.seen else "")
    saved = GigForm(
        Details(gig.name, gig.place, gig.date or "", gig.time or "", gig.note),
        pick,
        gig.version,
        pick,
    )
    destination = None
    warning = error if isinstance(error, gigs.CopyWarning) else None
    if warning and not warning.promote and form and form.setlist == "keep":
        destination = next(one.label for one in shared if one.id == gig.setlist_id)
    context = {
        "gig": gig,
        "destination": destination,
        "warning": warning,
        "destination_id": gig.setlist_id or (form.destination_id if form else None),
        "submission": submission or uuid4().hex,
        "form": form or saved,
        "baseline": {**saved.details._asdict(), "setlist": saved.setlist},
        "refused": form is not None,
        "fresh_edit": fresh_edit,
        "shared": shared,
        **contents,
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
    setlist: Annotated[str, Form()] = "",
    submission: Annotated[str, Form(pattern="^[0-9a-f]{32}$")] = "",
    separate: Annotated[str, Form(pattern="^[0-9a-f]{32}$")] = "",
) -> Response:
    if not (submission or separate or setlist):
        setlist = "none"
    details = Details(name, place, date, time, note)
    try:
        saved = gigs.add(db, details, read_pick(setlist), separate or submission)
    except PortalError as error:
        form = GigForm(details, setlist)
        return new_gig_page(request, db, session, form, error, submission, separate)
    return saved_gig(request, saved, setlist)


def saved_gig(request: Request, saved: gigs.Gig, setlist: str) -> Response:
    """Go to the gig, or to the setlist it just got, to fill it in."""
    path = f"/setlists/{saved.shown_id}" if setlist == "new" else f"/gigs/{saved.id}"
    query = "?done=gig"
    if request.headers.get("X-Editor"):
        query += f"&saved={saved.version}"
        if setlist == "new":
            query += f"&gig={saved.id}"
    return see(path + query)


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
    drop_id: Annotated[int | None, Form()] = None,
    drop_choice: Annotated[str, Form()] = "",
    destination_id: Annotated[int | None, Form()] = None,
    submission: Annotated[str, Form(pattern="^[0-9a-f]{32}$")] = "",
    seen: Annotated[str, Form()] = "",
) -> Response:
    details = Details(name, place, date, time, note)
    try:
        was = read_pick(seen) if seen else None
        saved = gigs.edit(
            db,
            gig_id,
            details,
            read_pick(setlist),
            version,
            drop,
            was,
            drop_id,
            submission,
            drop_choice,
            destination_id,
        )
    except PortalError as error:
        form = GigForm(details, setlist, version, seen, destination_id=destination_id)
        return gig_page(request, db, session, gig_id, error, form, submission)
    return saved_gig(request, saved, setlist)


@router.post("/gigs/{gig_id}/correct")
def correct_gig(
    request: Request,
    db: Db,
    session: Session,
    gig_id: RowId,
    version: Annotated[int, Form()],
    shown_id: Annotated[int, Form()],
) -> Response:
    try:
        copy_id = gigs.correct(db, gig_id, version, shown_id)
    except PortalError as error:
        return gig_page(request, db, session, gig_id, error)
    return see(f"/setlists/{copy_id}")


@router.post("/gigs/{gig_id}/delete")
def delete_gig(
    request: Request,
    db: Db,
    session: Session,
    gig_id: RowId,
    version: Annotated[int, Form()],
    confirm: Annotated[Literal["yes"], Form()],  # noqa: ARG001 - validated by FastAPI
    copy_id: Annotated[int | None, Form()] = None,
    copy_version: Annotated[int | None, Form()] = None,
) -> Response:
    try:
        gigs.delete(db, gig_id, version, copy_id, copy_version)
    except PortalError as error:
        return gig_page(request, db, session, gig_id, error)
    return see("/gigs?done=gig-deleted")


@router.get("/gigs/{gig_id}/print")
def print_gig(request: Request, db: Db, session: Session, gig_id: RowId) -> Response:
    with transaction(db, read_only=True):
        gig = gigs.find(db, gig_id)
        entries = setlists.entries(db, gig.shown_id) if gig.shown_id else []
    when = [format_date(gig.date) if gig.date else "", gig.time or ""]
    context = {
        "heading": gig.name,
        "lines": [line for line in (gig.place, ", ".join(filter(None, when))) if line],
        "entries": entries,
        "back": f"/gigs/{gig_id}",
    }
    return member_page(request, db, session, "print.html", context)
