"""Gigs: where and when the band plays, and what."""

import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from typing import Literal, NamedTuple

from band_portal import setlists, songs
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _
from band_portal.text import form_length

# Forms read these limits.
MAX_NAME = 100
MAX_PLACE = 200
MAX_NOTE = 5000

# What to play: a shared setlist by id, none, a new one, or what it has now.
type Pick = int | Literal["none", "new", "keep"]


class Details(NamedTuple):
    """What a member says about a gig. Empty is not decided yet."""

    name: str
    place: str = ""
    date: str = ""  # 2027-07-10
    time: str = ""  # 21:30
    note: str = ""


@dataclass(frozen=True)
class Gig:
    """One live performance."""

    id: int
    name: str
    place: str
    date: str | None
    time: str | None
    note: str
    version: int
    setlist_id: int | None  # the shared one it uses
    copy_id: int | None  # its own, which shows what was played
    setlist_name: str | None  # of the one it shows

    @property
    def is_past(self) -> bool:
        """Whether its day is over."""
        return _is_past(self.date)

    @property
    def shown_id(self) -> int | None:
        """The setlist to show."""
        return self.copy_id or self.setlist_id


GIG = """
    SELECT gigs.id, gigs.name, place, date, time, note, gigs.version, setlist_id,
        own.id AS copy_id, shown.name AS setlist_name
    FROM gigs LEFT JOIN setlists AS own ON own.gig_id = gigs.id
    LEFT JOIN setlists AS shown ON shown.id = coalesce(own.id, setlist_id)
"""
SOONEST = "ORDER BY date IS NULL, date, time IS NULL, time, gigs.id"


def _is_past(day: str | None) -> bool:
    return bool(day) and day < setlists.today()


# Reading


def find(db: sqlite3.Connection, gig_id: int) -> Gig:
    """Return a gig."""
    row = db.execute(f"{GIG} WHERE gigs.id = ?", (gig_id,)).fetchone()
    if row is None:
        raise PortalError(_("This gig doesn't exist."), 404)
    return Gig(**row)


def upcoming(db: sqlite3.Connection) -> list[Gig]:
    """List the gigs to come, soonest first. Those without a date are last."""
    rows = db.execute(
        f"{GIG} WHERE date IS NULL OR date >= ? {SOONEST}", (setlists.today(),)
    )
    return [Gig(**row) for row in rows]


def past(db: sqlite3.Connection) -> list[Gig]:
    """List the gigs that were played, latest first."""
    rows = db.execute(
        f"{GIG} WHERE date < ? ORDER BY date DESC, time DESC, gigs.id DESC",
        (setlists.today(),),
    )
    return [Gig(**row) for row in rows]


def using(db: sqlite3.Connection, setlist_id: int) -> list[Gig]:
    """List the gigs to come that use a shared setlist."""
    return [gig for gig in upcoming(db) if gig.setlist_id == setlist_id]


# Changing


def _clean(details: Details) -> Details:
    name, place = " ".join(details.name.split()), " ".join(details.place.split())
    day, when = details.date.strip(), details.time.strip()
    if not name:
        raise PortalError(_("Give the gig a name."))
    if form_length(name) > MAX_NAME or form_length(place) > MAX_PLACE:
        raise PortalError(
            _(
                "Use at most {name} characters for the name and {place} for the place."
            ).format(name=MAX_NAME, place=MAX_PLACE)
        )
    if day:
        try:
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", day, re.ASCII):
                raise ValueError
            date.fromisoformat(day)
        except ValueError as error:
            raise PortalError(_("Write the date like 2027-07-10.")) from error
    if when and not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", when):
        raise PortalError(_("Write the time like 21:30."))
    return Details(name, place, day, when, songs.clean_note(details.note, MAX_NOTE))


def _pick(db: sqlite3.Connection, pick: Pick, name: str) -> int | None:
    """Return the shared setlist to use, after creating it if it's a new one."""
    if pick == "none":
        return None
    if pick == "new":
        return setlists.create(db, name)
    if pick == "keep" or setlists.find(db, pick).gig_id:
        raise PortalError(_("Choose one of the setlists."))
    return pick


def add(db: sqlite3.Connection, details: Details, pick: Pick) -> int:
    """Add a gig. Only its name is required."""
    details = _clean(details)
    with transaction(db):
        return db.execute(
            "INSERT INTO gigs (name, place, date, time, note, setlist_id)"
            " VALUES (?, ?, nullif(?, ''), nullif(?, ''), ?, ?) RETURNING id",
            (*details, _pick(db, pick, details.name)),
        ).fetchone()[0]


def edit(
    db: sqlite3.Connection, gig_id: int, details: Details, pick: Pick, version: int
) -> None:
    """Change a gig, if it's still the `version` being edited."""
    details = _clean(details)
    with transaction(db):
        gig = find(db, gig_id)
        now = Details(gig.name, gig.place, gig.date or "", gig.time or "", gig.note)
        if now == details and pick == (gig.setlist_id or "none"):
            return
        if gig.version != version:
            raise PortalError(
                _(
                    "Someone changed this gig while you were editing. What you see"
                    " above is new. Yours isn't saved yet."
                ),
                409,
            )
        db.execute(
            "UPDATE gigs SET name = ?, place = ?, date = nullif(?, ''),"
            " time = nullif(?, ''), note = ?, setlist_id = ?, version = version + 1"
            " WHERE id = ?",
            (*details, _pick(db, pick, details.name), gig_id),
        )


def delete(db: sqlite3.Connection, gig_id: int) -> None:
    """Delete a gig for good, with its own copy of the setlist."""
    with transaction(db):
        find(db, gig_id)
        db.execute("DELETE FROM gigs WHERE id = ?", (gig_id,))
