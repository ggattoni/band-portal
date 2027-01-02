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

    @property
    def pick(self) -> Pick:
        """The choice that changes nothing."""
        return "keep" if self.copy_id else self.setlist_id or "none"


class WouldDropCopy(PortalError):
    """Saving loses what was played, and the member hasn't confirmed it."""

    def __init__(self, version: int) -> None:
        """Keep the version of the copy, which is what they can confirm."""
        super().__init__(
            _(
                "This gig has its own record of what was played. Saving these changes"
                " deletes it for good."
            ),
            409,
        )
        self.version = version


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


def next_gig(db: sqlite3.Connection) -> Gig | None:
    """Return the first gig from today on, among those with a date."""
    return next((gig for gig in upcoming(db) if gig.date), None)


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


def was_played(db: sqlite3.Connection, setlist_id: int) -> bool:
    """Whether a past gig used a shared setlist."""
    return any(gig.setlist_id == setlist_id for gig in past(db))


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


def _choose(
    db: sqlite3.Connection, gig: Gig, details: Details, pick: Pick, drop: int | None
) -> int | None:
    """Return the shared setlist the gig will use, and settle what it keeps itself.

    Only a past gig has its own copy. `drop` is the version of it that the member
    agreed to lose.
    """
    past = _is_past(details.date)
    if gig.copy_id:
        if pick == "keep" and past:
            return gig.setlist_id
        if pick == "keep" and not gig.setlist_id:
            # There's nothing to go back to, so gigs can share this one from now on.
            db.execute("UPDATE setlists SET gig_id = NULL WHERE id = ?", (gig.copy_id,))
            return gig.copy_id
        version = setlists.find(db, gig.copy_id).version
        if drop != version:
            raise WouldDropCopy(version)
        db.execute("DELETE FROM setlists WHERE id = ?", (gig.copy_id,))
        if pick == "keep":
            return gig.setlist_id
    if pick == "keep":
        raise PortalError(_("Choose one of the setlists."))
    if pick == "none":
        return None
    if pick == "new":
        made = setlists.create(db, details.name, gig.id if past else None)
        return None if past else made
    if setlists.find(db, pick).gig_id:
        raise PortalError(_("This setlist belongs to another gig."), 404)
    return pick


def add(db: sqlite3.Connection, details: Details, pick: Pick) -> int:
    """Add a gig. Only its name is required."""
    details = _clean(details)
    with transaction(db):
        gig_id = db.execute(
            "INSERT INTO gigs (name, place, date, time, note)"
            " VALUES (?, ?, nullif(?, ''), nullif(?, ''), ?) RETURNING id",
            details,
        ).fetchone()[0]
        setlist_id = _choose(db, find(db, gig_id), details, pick, None)
        db.execute("UPDATE gigs SET setlist_id = ? WHERE id = ?", (setlist_id, gig_id))
        return gig_id


def edit(
    db: sqlite3.Connection,
    gig_id: int,
    details: Details,
    pick: Pick,
    version: int,
    drop: int | None = None,
    seen: Pick | None = None,
) -> None:
    """Change a gig, if it's still the `version` being edited.

    `seen` is what the form offered as the current pick. Leaving it as it was changes
    nothing, even if the gig got its own copy since.
    `drop` is the version of its own copy that the member agreed to lose.
    """
    details = _clean(details)
    with transaction(db):
        gig = find(db, gig_id)
        if pick == seen:
            pick = gig.pick
        now = Details(gig.name, gig.place, gig.date or "", gig.time or "", gig.note)
        if now == details and pick == gig.pick:
            return
        if gig.version != version:
            raise PortalError(
                _(
                    "Someone changed this gig while you were editing. What you see"
                    " above is new. Yours isn't saved yet."
                ),
                409,
            )
        setlist_id = _choose(db, gig, details, pick, drop)
        db.execute(
            "UPDATE gigs SET name = ?, place = ?, date = nullif(?, ''),"
            " time = nullif(?, ''), note = ?, setlist_id = ?, version = version + 1"
            " WHERE id = ?",
            (*details, setlist_id, gig_id),
        )


def correct(db: sqlite3.Connection, gig_id: int) -> int:
    """Return a past gig's own setlist, to change what was played only there."""
    with transaction(db):
        gig = find(db, gig_id)
        if not gig.is_past or not gig.shown_id:
            raise PortalError(
                _("Only a past gig with a setlist can be corrected."), 409
            )
        if gig.copy_id:
            return gig.copy_id
        source = setlists.find(db, gig.shown_id)
        return setlists.copy(db, source, source.name, gig_id)


def delete(db: sqlite3.Connection, gig_id: int) -> None:
    """Delete a gig for good, with its own copy of the setlist."""
    with transaction(db):
        find(db, gig_id)
        db.execute("DELETE FROM gigs WHERE id = ?", (gig_id,))
