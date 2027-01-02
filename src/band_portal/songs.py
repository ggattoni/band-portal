"""Songs: their stages, votes and notes."""

import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from typing import Literal, get_args

from band_portal.accounts import CurrentMember
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _
from band_portal.text import form_length

type Stage = Literal[
    "proposed", "approved", "rehearsing", "repertoire", "archived", "retired"
]
type Choice = Literal["yes", "maybe", "no"]
STAGES: tuple[Stage, ...] = get_args(Stage.__value__)
CHOICES: tuple[Choice, ...] = get_args(Choice.__value__)

# Forms read these limits.
MAX_TITLE = 200
MAX_ARTIST = 200
MAX_NOTE = 5000  # fits web.MAX_BODY even when every character is encoded


@dataclass(frozen=True)
class Song:
    """A song and its shared note. Members are given by username."""

    id: int
    title: str
    artist: str
    stage: Stage
    added_by: str
    added_at: int
    details_version: int
    reference_version: int
    shared_note: str
    note_version: int
    note_by: str | None
    note_at: int | None


@dataclass(frozen=True)
class Votes:
    """The votes on a proposal, as one member sees them."""

    count: dict[Choice, int]
    mine: Choice | None
    waiting_for: list[str]  # other members who can still vote


class SimilarSongsError(PortalError):
    """Other songs have the same title, and the member hasn't confirmed it."""

    def __init__(self, similar: list[Song]) -> None:
        """Keep the songs to show."""
        super().__init__("The band already has a song with this title.", 409)
        self.similar = similar


SONG = """
    SELECT songs.id, title, artist, stage, adder.username AS added_by, added_at,
        details_version, reference_version, shared_note, note_version,
        editor.username AS note_by, note_at
    FROM songs JOIN members AS adder ON adder.id = songs.added_by
    LEFT JOIN members AS editor ON editor.id = songs.note_by
"""
NEEDS_VOTE = """
    stage = 'proposed' AND NOT EXISTS (
        SELECT 1 FROM votes WHERE song_id = songs.id AND member_id = ?
    )
"""


# Reading


def find(db: sqlite3.Connection, song_id: int) -> Song:
    """Return a song."""
    row = db.execute(f"{SONG} WHERE songs.id = ?", (song_id,)).fetchone()
    if row is None:
        raise PortalError(_("This song doesn't exist."), 404)
    return Song(**row)


def list_songs(db: sqlite3.Connection, stage: Stage) -> list[Song]:
    """List the songs in a stage by title."""
    rows = db.execute(
        f"{SONG} WHERE stage = ? ORDER BY title COLLATE NOCASE, songs.id", (stage,)
    )
    return [Song(**row) for row in rows]


def count_stages(db: sqlite3.Connection) -> dict[Stage, int]:
    """Count the songs in every stage."""
    found = dict(
        db.execute("SELECT stage, count(*) FROM songs GROUP BY stage").fetchall()
    )
    return {stage: found.get(stage, 0) for stage in STAGES}


def to_vote(db: sqlite3.Connection, member_id: int) -> list[Song]:
    """List the proposals a member hasn't voted on, oldest first."""
    rows = db.execute(f"{SONG} WHERE {NEEDS_VOTE} ORDER BY songs.id", (member_id,))
    return [Song(**row) for row in rows]


def count_to_vote(db: sqlite3.Connection, member_id: int) -> int:
    """Count the proposals a member hasn't voted on."""
    query = f"SELECT count(*) FROM songs WHERE {NEEDS_VOTE}"
    return db.execute(query, (member_id,)).fetchone()[0]


def votes(db: sqlite3.Connection, song_id: int, member_id: int) -> Votes:
    """Sum up the votes on a song. Blocked members don't count."""
    rows = db.execute(
        "SELECT members.id, username, choice FROM members LEFT JOIN votes"
        " ON member_id = members.id AND song_id = ? WHERE is_active"
        " ORDER BY username",
        (song_id,),
    ).fetchall()
    cast = [row["choice"] for row in rows]
    return Votes(
        count={choice: cast.count(choice) for choice in CHOICES},
        mine=next((row["choice"] for row in rows if row["id"] == member_id), None),
        waiting_for=[
            row["username"]
            for row in rows
            if row["choice"] is None and row["id"] != member_id
        ],
    )


def list_moves(db: sqlite3.Connection, song_id: int) -> list[sqlite3.Row]:
    """List who moved a song and when, latest first."""
    return db.execute(
        "SELECT username, from_stage, to_stage, moved_at FROM moves"
        " JOIN members ON members.id = member_id WHERE song_id = ?"
        " ORDER BY moves.id DESC",
        (song_id,),
    ).fetchall()


def personal_note(db: sqlite3.Connection, song_id: int, member_id: int) -> str:
    """Return a member's own note about a song."""
    row = db.execute(
        "SELECT note FROM personal_notes WHERE song_id = ? AND member_id = ?",
        (song_id, member_id),
    ).fetchone()
    return row["note"] if row else ""


# Adding and changing


def _sounds_like(title: str) -> str:
    """Reduce a title to what makes it the same song: no case, accents or signs."""
    plain = unicodedata.normalize("NFKD", title).casefold()
    return "".join(c for c in plain if c.isalnum()) or plain.strip()


def _check_similar(db: sqlite3.Connection, title: str, *accepted: str) -> None:
    """Refuse a title another song has, unless it's one of the `accepted` ones."""
    wanted = _sounds_like(title)
    if wanted in map(_sounds_like, accepted):
        return
    # Only a constant is added.
    # nosemgrep: formatted-sql-query  # noqa: ERA001
    rows = db.execute(f"{SONG} ORDER BY songs.id")
    if similar := [Song(**row) for row in rows if _sounds_like(row["title"]) == wanted]:
        raise SimilarSongsError(similar)


def _clean_details(title: str, artist: str) -> tuple[str, str]:
    title, artist = " ".join(title.split()), " ".join(artist.split())
    if not title:
        raise PortalError(_("Give the song a title."))
    if form_length(title) > MAX_TITLE or form_length(artist) > MAX_ARTIST:
        raise PortalError(
            _(
                "Use at most {title} characters for the title"
                " and {artist} for the artist."
            ).format(title=MAX_TITLE, artist=MAX_ARTIST)
        )
    return title, artist


def add(
    db: sqlite3.Connection,
    member: CurrentMember,
    title: str,
    artist: str,
    stage: Stage = "proposed",
    warned: str = "",
    *,
    video: str | None = None,
) -> int:
    """Add a song. Proposing it counts as a yes, which can be changed.

    `warned` is the title the member was told another song has.
    """
    title, artist = _clean_details(title, artist)
    if stage != "proposed" and not member.can_manage:
        raise PortalError(_("Only admins can add a song in another stage."), 403)
    with transaction(db):
        _check_similar(db, title, warned)
        song_id = db.execute(
            "INSERT INTO songs (title, artist, stage, added_by, added_at)"
            " VALUES (?, ?, ?, ?, ?) RETURNING id",
            (title, artist, stage, member.id, int(time.time())),
        ).fetchone()[0]
        if stage == "proposed":
            db.execute("INSERT INTO votes VALUES (?, ?, 'yes')", (song_id, member.id))
        if video:
            db.execute(
                "INSERT INTO youtube (song_id, video, state, added_by)"
                " VALUES (?, ?, 'waiting', ?)",
                (song_id, video, member.id),
            )
    return song_id


def edit(
    db: sqlite3.Connection,
    song_id: int,
    title: str,
    artist: str,
    version: int,
    warned: str = "",
) -> None:
    """Correct the title and artist, if they're still the `version` being edited.

    `warned` is the title the member was told another song has.
    """
    title, artist = _clean_details(title, artist)
    with transaction(db):
        song = find(db, song_id)
        if (song.title, song.artist) == (title, artist):
            return
        if song.details_version != version:
            raise PortalError(
                _(
                    "Someone changed this song while you were editing. The title and"
                    " artist above are the new ones. Yours aren't saved yet."
                ),
                409,
            )
        _check_similar(db, title, song.title, warned)
        db.execute(
            "UPDATE songs SET title = ?, artist = ?,"
            " details_version = details_version + 1 WHERE id = ?",
            (title, artist, song_id),
        )


def move(
    db: sqlite3.Connection, member: CurrentMember, song_id: int, stage: Stage
) -> None:
    """Move a song to a stage and record it. Its votes are kept."""
    with transaction(db):
        current = find(db, song_id).stage
        if current == stage:
            return
        db.execute("UPDATE songs SET stage = ? WHERE id = ?", (stage, song_id))
        db.execute(
            "INSERT INTO moves (song_id, member_id, from_stage, to_stage, moved_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (song_id, member.id, current, stage, int(time.time())),
        )


def vote(
    db: sqlite3.Connection, member: CurrentMember, song_id: int, choice: Choice
) -> None:
    """Vote on a proposal, or change an earlier vote."""
    with transaction(db):
        if find(db, song_id).stage != "proposed":
            raise PortalError(_("This song is no longer open for votes."), 409)
        db.execute(
            "INSERT INTO votes VALUES (?, ?, ?)"
            " ON CONFLICT DO UPDATE SET choice = excluded.choice",
            (song_id, member.id, choice),
        )


def clean_note(note: str, limit: int = MAX_NOTE) -> str:
    """Keep a note as typed, since chords depend on spaces. Blank means no note."""
    note = note.replace("\r\n", "\n") if note.strip() else ""  # forms send \r\n
    if form_length(note) > limit:
        raise PortalError(
            _("Use at most {limit} characters for a note.").format(limit=limit)
        )
    return note


def save_shared_note(
    db: sqlite3.Connection,
    member: CurrentMember,
    song_id: int,
    note: str,
    version: int,
) -> None:
    """Replace the shared note, if it's still the `version` the member edited."""
    note = clean_note(note)
    with transaction(db):
        song = find(db, song_id)
        if song.shared_note == note:
            return
        if song.note_version != version:
            raise PortalError(
                _(
                    "{member} changed the shared note while you were writing."
                    " Yours isn't saved yet. Combine the two in your text,"
                    " then save it."
                ).format(member=song.note_by),
                409,
            )
        db.execute(
            "UPDATE songs SET shared_note = ?, note_version = note_version + 1,"
            " note_by = ?, note_at = ? WHERE id = ?",
            (note, member.id, int(time.time()), song_id),
        )


def save_personal_note(
    db: sqlite3.Connection, member: CurrentMember, song_id: int, note: str
) -> None:
    """Replace a member's own note. An empty one is removed."""
    note = clean_note(note)
    with transaction(db):
        find(db, song_id)
        if note:
            db.execute(
                "INSERT INTO personal_notes VALUES (?, ?, ?)"
                " ON CONFLICT DO UPDATE SET note = excluded.note",
                (song_id, member.id, note),
            )
        else:
            db.execute(
                "DELETE FROM personal_notes WHERE song_id = ? AND member_id = ?",
                (song_id, member.id),
            )
