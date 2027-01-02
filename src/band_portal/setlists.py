"""Setlists: reusable, ordered lists of songs for gigs."""

import sqlite3
from dataclasses import dataclass

from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _
from band_portal.text import form_length

# Forms read this limit.
MAX_NAME = 100


@dataclass(frozen=True)
class Setlist:
    """A list that gigs can share, or the one a past gig keeps for itself."""

    id: int
    name: str
    version: int  # of everything in it
    gig_id: int | None  # the gig whose own copy it is


SETLIST = "SELECT id, name, version, gig_id FROM setlists"


# Reading


def find(db: sqlite3.Connection, setlist_id: int) -> Setlist:
    """Return a setlist."""
    row = db.execute(f"{SETLIST} WHERE id = ?", (setlist_id,)).fetchone()
    if row is None:
        raise PortalError(_("This setlist doesn't exist."), 404)
    return Setlist(**row)


def list_shared(db: sqlite3.Connection) -> list[Setlist]:
    """List the setlists any gig can use by name."""
    rows = db.execute(
        f"{SETLIST} WHERE gig_id IS NULL ORDER BY name COLLATE NOCASE, id"
    )
    return [Setlist(**row) for row in rows]


# Changing


def _start_change(db: sqlite3.Connection, setlist_id: int, version: int | None) -> None:
    """Prepare for a change. Call it in the transaction, before the first write.

    `version` is the one the member saw. Without it, any will do.
    """
    if version not in (None, find(db, setlist_id).version):
        raise PortalError(
            _(
                "Someone changed this setlist while you were editing. You now see the"
                " new one. Your change isn't saved yet."
            ),
            409,
        )
    db.execute("UPDATE setlists SET version = version + 1 WHERE id = ?", (setlist_id,))


def clean_name(name: str) -> str:
    """Tidy and check a setlist's name."""
    name = " ".join(name.split())
    if not name:
        raise PortalError(_("Give the setlist a name."))
    if form_length(name) > MAX_NAME:
        raise PortalError(
            _("Use at most {limit} characters for the name.").format(limit=MAX_NAME)
        )
    return name


def create(db: sqlite3.Connection, name: str) -> int:
    """Start an empty setlist."""
    return db.execute(
        "INSERT INTO setlists (name) VALUES (?) RETURNING id", (clean_name(name),)
    ).fetchone()[0]


def rename(db: sqlite3.Connection, setlist_id: int, name: str, version: int) -> None:
    """Change the name."""
    name = clean_name(name)
    with transaction(db):
        if find(db, setlist_id).name == name:
            return
        _start_change(db, setlist_id, version)
        db.execute("UPDATE setlists SET name = ? WHERE id = ?", (name, setlist_id))
