"""Setlists: reusable, ordered lists of songs for gigs."""

import hashlib
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from band_portal import songs
from band_portal.db import transaction
from band_portal.errors import AlreadyCreated, PortalError
from band_portal.i18n import gettext as _
from band_portal.songs import Stage
from band_portal.text import form_length

# Forms read these limits.
MAX_NAME = 100
MAX_DIVIDER = 100
MAX_NOTE = 500


@dataclass(frozen=True)
class Setlist:
    """A list that gigs can share, or the one a past gig keeps for itself."""

    id: int
    name: str
    version: int  # of everything in it
    gig_id: int | None  # the gig whose own copy it is
    label: str  # the name, disambiguated for display only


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


# A literal name can already include "(#1)". Keep adding the same unique suffix
# until the proposed label is not a shared name, even for a chain of collisions.
LABELED = """
    SELECT id, name, version, gig_id,
        CASE WHEN gig_id IS NULL AND name IN (
            SELECT name FROM setlists WHERE gig_id IS NULL
            GROUP BY name HAVING count(*) > 1
        ) THEN (
            WITH RECURSIVE candidates(label) AS (
                SELECT name || ' (#' || id || ')'
                UNION ALL
                SELECT label || ' (#' || id || ')' FROM candidates
                WHERE label IN (SELECT name FROM setlists WHERE gig_id IS NULL)
            )
            SELECT label FROM candidates ORDER BY length(label) DESC LIMIT 1
        ) ELSE name END AS label
    FROM setlists
"""


def today(now: float | None = None) -> str:
    """Return the day like 2027-07-10, in the time zone the host set with TZ."""
    moment = time.time() if now is None else now
    return datetime.fromtimestamp(moment, UTC).astimezone().date().isoformat()


# Reading


def find(db: sqlite3.Connection, setlist_id: int) -> Setlist:
    """Return a setlist."""
    # Only a constant is added.
    # nosemgrep: sqlalchemy-execute-raw-query  # noqa: ERA001
    row = db.execute(f"{LABELED} WHERE id = ?", (setlist_id,)).fetchone()
    if row is None:
        raise PortalError(_("This setlist doesn't exist."), 404)
    return Setlist(**row)


def list_shared(db: sqlite3.Connection) -> list[Setlist]:
    """List the setlists any gig can use by name."""
    # Only a constant is added.
    # nosemgrep: formatted-sql-query, sqlalchemy-execute-raw-query
    rows = db.execute(
        f"{LABELED} WHERE gig_id IS NULL ORDER BY name COLLATE NOCASE, id"
    )
    return [Setlist(**row) for row in rows]


def containing(db: sqlite3.Connection, song_id: int) -> list[Setlist]:
    """List the shared setlists with a song by name."""
    rows = db.execute(
        f"{LABELED} WHERE gig_id IS NULL AND id IN"
        " (SELECT setlist_id FROM setlist_entries WHERE song_id = ?)"
        " ORDER BY name COLLATE NOCASE, id",
        (song_id,),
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


def _check_version(current: Setlist, version: int) -> None:
    if current.version != version:
        raise PortalError(
            _(
                "Someone changed this setlist while you were editing. You now see the"
                " new one. Your change isn't saved yet."
            ),
            409,
        )


def _start_change(db: sqlite3.Connection, setlist_id: int, version: int | None) -> None:
    """Prepare for a change inside the transaction, checking any submitted version."""
    if version is not None:
        _check_version(find(db, setlist_id), version)
    _keep_played(db, setlist_id)
    db.execute("UPDATE setlists SET version = version + 1 WHERE id = ?", (setlist_id,))


def _keep_played(db: sqlite3.Connection, setlist_id: int) -> None:
    """Give past gigs that still show a shared setlist their own copy of it.

    Call it before anything about the setlist changes. Until then, both are the same.
    """
    played = db.execute(
        "SELECT id FROM gigs WHERE setlist_id = ? AND date < ? AND NOT EXISTS"
        " (SELECT 1 FROM setlists WHERE gig_id = gigs.id)",
        (setlist_id, today()),
    ).fetchall()
    if not played:
        return
    source = find(db, setlist_id)
    for gig in played:
        copy(db, source, source.name, gig["id"])


def field_stamp(value: str) -> str:
    """Compare a refused form's original field with the current saved value."""
    return hashlib.sha256(value.encode()).hexdigest()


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


def create(db: sqlite3.Connection, name: str, gig_id: int | None = None) -> int:
    """Start an empty setlist, for a past gig to keep if given."""
    return db.execute(
        "INSERT INTO setlists (name, gig_id) VALUES (?, ?) RETURNING id",
        (clean_name(name), gig_id),
    ).fetchone()[0]


def original_setlist(db: sqlite3.Connection, submission: str) -> int | None:
    """Find a still available setlist for the separate creation form."""
    row = db.execute(
        "SELECT s.id FROM setlist_submissions JOIN setlists s ON s.id = setlist_id"
        " WHERE submission = ?",
        (submission,),
    ).fetchone()
    return row[0] if row else None


def original_divider(
    db: sqlite3.Connection, setlist_id: int, submission: str
) -> int | None:
    """Find the original divider if it is still in this setlist."""
    row = db.execute(
        "SELECT e.id FROM divider_submissions d JOIN setlist_entries e"
        " ON e.id = d.entry_id WHERE d.submission = ? AND e.setlist_id = ?",
        (submission, setlist_id),
    ).fetchone()
    return row[0] if row else None


def create_shared(db: sqlite3.Connection, name: str, submission: str) -> int:
    """Replay a submitted form without deduplicating intentionally equal names."""
    if not submission:
        return create(db, name)
    name = clean_name(name)
    fingerprint = hashlib.sha256(name.encode()).digest()
    with transaction(db):
        receipt = db.execute(
            "SELECT * FROM setlist_submissions WHERE submission = ?", (submission,)
        ).fetchone()
        if receipt:
            try:
                saved = find(db, receipt["setlist_id"])
            except PortalError as error:
                if error.status != 404:
                    raise
                raise AlreadyCreated(error.message, None, 404) from error
            if receipt["fingerprint"] != fingerprint or saved.name != name:
                raise AlreadyCreated(
                    _("This setlist was already created. Check it before editing."),
                    saved.id,
                )
            return saved.id
        made = create(db, name)
        db.execute(
            "INSERT INTO setlist_submissions VALUES (?, ?, ?)",
            (submission, fingerprint, made),
        )
        return made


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


def _clean_divider(text: str) -> str:
    text = " ".join(text.split())
    if not text:
        raise PortalError(_("Write something on the divider, such as “Encore”."))
    if form_length(text) > MAX_DIVIDER:
        raise PortalError(
            _("Use at most {limit} characters for a divider.").format(limit=MAX_DIVIDER)
        )
    return text


def add_divider(
    db: sqlite3.Connection,
    setlist_id: int,
    text: str,
    version: int,
    submission: str = "",
) -> int:
    """Add a divider at the end and return its ID for the refreshed editor."""
    text = _clean_divider(text)
    with transaction(db):
        if submission:
            fingerprint = hashlib.sha256(text.encode()).digest()
            # The first insertion advanced the version, so check its receipt first.
            receipt = db.execute(
                "SELECT * FROM divider_submissions WHERE submission = ?", (submission,)
            ).fetchone()
            if receipt:
                row = db.execute(
                    "SELECT text FROM setlist_entries WHERE id = ? AND setlist_id = ?",
                    (receipt["entry_id"], setlist_id),
                ).fetchone()
                if (
                    not row
                    or receipt["fingerprint"] != fingerprint
                    or row["text"] != text
                ):
                    raise AlreadyCreated(
                        _(
                            "This divider was already added. Check the setlist"
                            " before adding another."
                        ),
                        receipt["entry_id"] if row else None,
                    )
                return receipt["entry_id"]
        _start_change(db, setlist_id, version)
        added = db.execute(
            "INSERT INTO setlist_entries (setlist_id, position, text)"
            " VALUES (?, (SELECT count(*) FROM setlist_entries WHERE setlist_id = ?),"
            " ?) RETURNING id",
            (setlist_id, setlist_id, text),
        ).fetchone()[0]
        if submission:
            db.execute(
                "INSERT INTO divider_submissions VALUES (?, ?, ?, ?)",
                (submission, setlist_id, added, fingerprint),
            )
        return added


def _find_entry(db: sqlite3.Connection, setlist_id: int, entry_id: int) -> Entry | None:
    found = entries(db, setlist_id)
    return next((entry for entry in found if entry.id == entry_id), None)


def _gone() -> PortalError:
    return PortalError(_("This isn't in the setlist any more."), 404)


def set_text(
    db: sqlite3.Connection, setlist_id: int, entry_id: int, text: str, version: int
) -> None:
    """Replace the note about a song, or what a divider says."""
    with transaction(db):
        entry = _find_entry(db, setlist_id, entry_id)
        if entry and entry.song_id is None:
            text = _clean_divider(text)
        else:
            text = songs.clean_note(text, MAX_NOTE)
        if entry and entry.text == text:
            return
        _start_change(db, setlist_id, version)  # first, as it may be why it's gone
        if not entry:
            raise _gone()
        db.execute("UPDATE setlist_entries SET text = ? WHERE id = ?", (text, entry_id))


def _save_order(db: sqlite3.Connection, order: list[int]) -> None:
    db.executemany(
        "UPDATE setlist_entries SET position = ? WHERE id = ?", list(enumerate(order))
    )


def move(
    db: sqlite3.Connection, setlist_id: int, entry_id: int, to: int, version: int
) -> None:
    """Move an entry so that it's number `to`, counting from 0."""
    with transaction(db):
        order = [entry.id for entry in entries(db, setlist_id)]
        to = min(max(to, 0), len(order) - 1)
        if entry_id in order and order.index(entry_id) == to:
            _check_version(find(db, setlist_id), version)
            return
        _start_change(db, setlist_id, version)
        if entry_id not in order:
            raise _gone()
        order.remove(entry_id)
        order.insert(to, entry_id)
        _save_order(db, order)


def remove(
    db: sqlite3.Connection,
    setlist_id: int,
    entry_id: int,
    version: int,
    *,
    confirmed: bool = False,
) -> None:
    """Take a song or a divider out of a setlist."""
    with transaction(db):
        found = entries(db, setlist_id)
        _start_change(db, setlist_id, version)
        target = next((entry for entry in found if entry.id == entry_id), None)
        if not target:
            raise _gone()
        if target.song_id and target.text and not confirmed:
            raise PortalError(_("Remove this song and its note from the setlist?"))
        db.execute("DELETE FROM setlist_entries WHERE id = ?", (entry_id,))
        _save_order(db, [entry.id for entry in found if entry.id != entry_id])


# Copying and deleting


def copy(
    db: sqlite3.Connection, source: Setlist, name: str, gig_id: int | None = None
) -> int:
    """Copy a setlist, for a gig to keep if given. Call it in a transaction."""
    copy_id = create(db, name, gig_id)
    db.execute(
        "INSERT INTO setlist_entries (setlist_id, position, song_id, text)"
        " SELECT ?, position, song_id, text FROM setlist_entries WHERE setlist_id = ?",
        (copy_id, source.id),
    )
    return copy_id


def duplicate(
    db: sqlite3.Connection, setlist_id: int, version: int, submission: str
) -> int:
    """Copy a setlist into a new one that any gig can use."""
    # Standalone creation fingerprints UTF-8 names, which never start with 0xff.
    fingerprint = hashlib.sha256(b"\xff" + f"{setlist_id}:{version}".encode()).digest()
    with transaction(db):
        receipt = db.execute(
            "SELECT * FROM setlist_submissions WHERE submission = ?", (submission,)
        ).fetchone()
        if receipt:
            if receipt["fingerprint"] != fingerprint:
                raise PortalError(
                    _("This setlist was already created. Check it before editing."), 409
                )
            return find(db, receipt["setlist_id"]).id
        source = find(db, setlist_id)
        _check_version(source, version)
        name = source.name
        while form_length(title := _("{name} (copy)").format(name=name)) > MAX_NAME:
            name = name[:-1]
        made = copy(db, source, title)
        db.execute(
            "INSERT INTO setlist_submissions VALUES (?, ?, ?)",
            (submission, fingerprint, made),
        )
        return made


def delete(db: sqlite3.Connection, setlist_id: int, version: int) -> None:
    """Delete a setlist for good, unless a gig to come uses it."""
    with transaction(db):
        current = find(db, setlist_id)
        _check_version(current, version)
        if current.gig_id:
            raise PortalError(
                _("A gig keeps this setlist as what was played. Change the gig."), 409
            )
        names = db.execute(
            "SELECT name FROM gigs WHERE setlist_id = ?"
            " AND (date IS NULL OR date >= ?) ORDER BY date IS NULL, date, id",
            (setlist_id, today()),
        ).fetchall()
        if names:
            raise PortalError(
                _(
                    "It can't be deleted while these gigs use it: {gigs}. Choose"
                    " another setlist there first."
                ).format(gigs=", ".join(row["name"] for row in names)),
                409,
            )
        _keep_played(db, setlist_id)
        db.execute("DELETE FROM setlists WHERE id = ?", (setlist_id,))
