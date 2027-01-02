"""Setlists: reusable, ordered lists of songs for gigs."""

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from band_portal import songs
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _
from band_portal.songs import Stage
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


@dataclass(frozen=True)
class Entry:
    """A song with its note, or a divider such as "Encore"."""

    id: int
    text: str  # the note, or what the divider says
    song_id: int | None  # None for a divider, like what follows
    title: str
    artist: str
    stage: Stage | None
    seconds: float | None  # of the song's reference track


@dataclass(frozen=True)
class Length:
    """How long some songs last, as far as it's known."""

    seconds: float
    missing: int  # songs without a length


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


def entries(db: sqlite3.Connection, setlist_id: int) -> list[Entry]:
    """List what is in a setlist, in order."""
    rows = db.execute(
        "SELECT setlist_entries.id, text, setlist_entries.song_id,"
        " coalesce(title, '') AS title, coalesce(artist, '') AS artist, stage, seconds"
        " FROM setlist_entries LEFT JOIN songs ON songs.id = setlist_entries.song_id"
        " LEFT JOIN files ON files.song_id = songs.id AND kind = 'reference'"
        " AND deleted_at IS NULL WHERE setlist_id = ? ORDER BY position",
        (setlist_id,),
    )
    return [Entry(**row) for row in rows]


def length(entries: Iterable[Entry]) -> Length:
    """Add up the songs."""
    known = [entry.seconds for entry in entries if entry.song_id]
    return Length(sum(filter(None, known)), sum(not seconds for seconds in known))


def part_lengths(entries: list[Entry]) -> dict[int, Length]:
    """Add up the songs between each divider, by its id, and the next one."""
    parts: dict[int, list[Entry]] = {}
    for entry in entries:
        if entry.song_id is None:
            parts[entry.id] = []
        elif parts:
            parts[next(reversed(parts))].append(entry)
    return {divider: length(part) for divider, part in parts.items()}


def not_ready(entries: Iterable[Entry]) -> int:
    """Count the songs that aren't in the repertoire."""
    return sum(entry.stage not in (None, "repertoire") for entry in entries)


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


def add_songs(db: sqlite3.Connection, setlist_id: int, song_ids: list[int]) -> None:
    """Add songs at the end, except those already there.

    This can't undo anyone's change, so it works from an old page too.
    """
    with transaction(db):
        find(db, setlist_id)
        found = entries(db, setlist_id)
        there = {entry.song_id for entry in found}
        new = [song_id for song_id in dict.fromkeys(song_ids) if song_id not in there]
        for song_id in new:
            songs.find(db, song_id)
        if not new:
            return
        _start_change(db, setlist_id, None)
        db.executemany(
            "INSERT INTO setlist_entries (setlist_id, position, song_id, text)"
            " VALUES (?, ?, ?, '')",
            [(setlist_id, at, song_id) for at, song_id in enumerate(new, len(found))],
        )
