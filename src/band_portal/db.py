"""SQLite connection, schema and transactions."""

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

# Append to this list to change the schema. Never edit a released entry.
MIGRATIONS = [
    """
    CREATE TABLE members (
        id INTEGER PRIMARY KEY,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        passkey_handle BLOB NOT NULL UNIQUE,
        is_admin INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0, 1)),
        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
        created_at INTEGER NOT NULL
    ) STRICT;
    CREATE TABLE member_instruments (
        member_id INTEGER NOT NULL REFERENCES members ON DELETE CASCADE,
        instrument TEXT NOT NULL COLLATE NOCASE,
        PRIMARY KEY (member_id, instrument)
    ) STRICT;
    CREATE TABLE passkeys (
        id INTEGER PRIMARY KEY,
        member_id INTEGER NOT NULL REFERENCES members ON DELETE CASCADE,
        credential_id BLOB NOT NULL UNIQUE,
        public_key BLOB NOT NULL,
        sign_count INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        last_used_at INTEGER
    ) STRICT;
    CREATE INDEX passkeys_member ON passkeys (member_id);
    CREATE TABLE sessions (
        token_hash BLOB PRIMARY KEY,
        member_id INTEGER NOT NULL REFERENCES members ON DELETE CASCADE,
        method TEXT NOT NULL CHECK (method IN ('password', 'passkey')),
        authenticated_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL
    ) STRICT;
    CREATE INDEX sessions_member ON sessions (member_id);
    CREATE TABLE links (
        id INTEGER PRIMARY KEY,
        token_hash BLOB NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK (kind IN ('setup', 'invite', 'reset')),
        member_id INTEGER REFERENCES members ON DELETE CASCADE,
        created_by INTEGER REFERENCES members ON DELETE CASCADE,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        CHECK ((kind = 'reset') = (member_id IS NOT NULL))
    ) STRICT;
    CREATE TABLE challenges (
        challenge BLOB PRIMARY KEY,
        member_id INTEGER REFERENCES members ON DELETE CASCADE,
        expires_at INTEGER NOT NULL
    ) STRICT;
    CREATE INDEX challenges_expiry ON challenges (expires_at);
    CREATE TABLE throttle (
        key TEXT PRIMARY KEY,
        failures INTEGER NOT NULL,
        last_at INTEGER NOT NULL,
        blocked_until INTEGER NOT NULL
    ) STRICT;
    """,
    "ALTER TABLE links ADD COLUMN label TEXT NOT NULL DEFAULT '';",
    "ALTER TABLE passkeys ADD COLUMN label TEXT NOT NULL DEFAULT '';",
    """
    CREATE TABLE songs (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL,
        artist TEXT NOT NULL,
        stage TEXT NOT NULL CHECK (stage IN ('proposed', 'approved', 'rehearsing',
            'repertoire', 'archived', 'retired')),
        added_by INTEGER NOT NULL REFERENCES members,
        added_at INTEGER NOT NULL,
        shared_note TEXT NOT NULL DEFAULT '',
        note_version INTEGER NOT NULL DEFAULT 0,
        note_by INTEGER REFERENCES members,
        note_at INTEGER
    ) STRICT;
    CREATE INDEX songs_stage ON songs (stage);
    CREATE TABLE moves (
        id INTEGER PRIMARY KEY,
        song_id INTEGER NOT NULL REFERENCES songs ON DELETE CASCADE,
        member_id INTEGER NOT NULL REFERENCES members,
        from_stage TEXT NOT NULL,
        to_stage TEXT NOT NULL,
        moved_at INTEGER NOT NULL
    ) STRICT;
    CREATE INDEX moves_song ON moves (song_id);
    CREATE TABLE votes (
        song_id INTEGER NOT NULL REFERENCES songs ON DELETE CASCADE,
        member_id INTEGER NOT NULL REFERENCES members,
        choice TEXT NOT NULL CHECK (choice IN ('yes', 'maybe', 'no')),
        PRIMARY KEY (song_id, member_id)
    ) STRICT;
    CREATE TABLE personal_notes (
        song_id INTEGER NOT NULL REFERENCES songs ON DELETE CASCADE,
        member_id INTEGER NOT NULL REFERENCES members,
        note TEXT NOT NULL,
        PRIMARY KEY (song_id, member_id)
    ) STRICT;
    """,
    "ALTER TABLE songs ADD COLUMN details_version INTEGER NOT NULL DEFAULT 0;",
    """
    CREATE TABLE files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,  -- old links never open other files
        song_id INTEGER NOT NULL REFERENCES songs,
        kind TEXT NOT NULL
            CHECK (kind IN ('reference', 'stem', 'sheet', 'attachment')),
        video TEXT,  -- id of the YouTube video it came from, NULL for an upload
        instrument TEXT NOT NULL,
        label TEXT NOT NULL,
        name TEXT NOT NULL,
        size INTEGER NOT NULL,
        seconds REAL,
        stored TEXT NOT NULL UNIQUE,
        version INTEGER NOT NULL DEFAULT 0,
        added_by INTEGER NOT NULL REFERENCES members,
        added_at INTEGER NOT NULL,
        deleted_at INTEGER
    ) STRICT;
    CREATE INDEX files_song ON files (song_id);
    CREATE UNIQUE INDEX files_one_reference ON files (song_id)
        WHERE kind = 'reference' AND deleted_at IS NULL;
    CREATE TABLE youtube (
        id INTEGER PRIMARY KEY AUTOINCREMENT,  -- new each time a link is saved
        song_id INTEGER NOT NULL UNIQUE REFERENCES songs,
        video TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('waiting', 'failed', 'done')),
        message TEXT NOT NULL DEFAULT '',
        tries INTEGER NOT NULL DEFAULT 0,
        next_at INTEGER NOT NULL DEFAULT 0,
        added_by INTEGER NOT NULL REFERENCES members
    ) STRICT;
    """,
    """
    ALTER TABLE files ADD COLUMN upload_id TEXT;
    CREATE UNIQUE INDEX files_upload ON files (added_by, song_id, upload_id)
        WHERE upload_id IS NOT NULL;
    """,
    "ALTER TABLE songs ADD COLUMN reference_restores INTEGER NOT NULL DEFAULT 0;",
    "ALTER TABLE songs RENAME COLUMN reference_restores TO reference_version;",
    """
    CREATE TABLE band (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        name TEXT NOT NULL,
        accent TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0,
        logo TEXT,  -- digest of the picture
        picture BLOB,
        CHECK ((logo IS NULL) = (picture IS NULL))
    ) STRICT;
    INSERT INTO band (id, name, accent) VALUES (1, 'Band Portal', '#93cfff');
    ALTER TABLE members ADD COLUMN language TEXT;  -- NULL follows the browser
    """,
    """
    -- Freeze the spellings at upgrade time, independent of future translations.
    CREATE TEMP TABLE spellings (english TEXT, italian TEXT);
    INSERT INTO spellings VALUES
        ('Vocals', 'Voce'), ('Guitar', 'Chitarra'),
        ('Acoustic guitar', 'Chitarra acustica'), ('Bass', 'Basso'),
        ('Drums', 'Batteria'), ('Percussion', 'Percussioni'),
        ('Keyboards', 'Tastiere'), ('Violin', 'Violino'),
        ('Saxophone', 'Sassofono'), ('Trumpet', 'Tromba'), ('Trombone', 'Trombone');
    -- A member may have listed both spellings of the same instrument.
    UPDATE OR REPLACE member_instruments SET instrument = english FROM spellings
        WHERE instrument COLLATE NOCASE IN (english, italian);
    UPDATE files SET instrument = english FROM spellings
        WHERE instrument COLLATE NOCASE IN (english, italian);
    DROP TABLE spellings;
    """,
    """
    ALTER TABLE youtube ADD COLUMN external_message INTEGER NOT NULL DEFAULT 0
        CHECK (external_message IN (0, 1));
    -- Old failures have no source marker. Recognize only our former messages.
    UPDATE youtube SET external_message = 1
        WHERE state = 'failed' AND message NOT IN (
            'The server couldn''t save the recording.',
            'The downloaded recording is empty.',
            'The downloaded recording couldn''t be read.',
            'The downloaded recording is incomplete.',
            'The download failed.',
            'It''s live, still being processed, or larger than this server allows.'
        ) AND message NOT GLOB
            'It''s live, still being processed, or larger than [0-9]* MB.';
    """,
    """
    CREATE TABLE gigs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        place TEXT NOT NULL,
        date TEXT,  -- 2027-07-10 in the band's time zone, NULL if not decided
        time TEXT,  -- 21:30
        note TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0,
        setlist_id INTEGER REFERENCES setlists ON DELETE SET NULL  -- the shared one
    ) STRICT;
    CREATE INDEX gigs_setlist ON gigs (setlist_id);
    CREATE TABLE setlists (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0,
        gig_id INTEGER UNIQUE REFERENCES gigs ON DELETE CASCADE  -- on a past gig's copy
    ) STRICT;
    CREATE TABLE setlist_entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        setlist_id INTEGER NOT NULL REFERENCES setlists ON DELETE CASCADE,
        position INTEGER NOT NULL,
        song_id INTEGER REFERENCES songs,  -- NULL for a divider
        text TEXT NOT NULL,  -- a song's note, or what the divider says
        UNIQUE (setlist_id, song_id),
        CHECK (song_id IS NOT NULL OR text != '')
    ) STRICT;
    """,
    """
    -- Keep the receipt even if the gig is deleted: retries must not recreate it.
    CREATE TABLE gig_submissions (
        submission TEXT PRIMARY KEY,
        fingerprint BLOB NOT NULL,
        gig_id INTEGER NOT NULL,
        shown_id INTEGER
    ) STRICT;
    """,
    """
    CREATE TABLE setlist_submissions (
        submission TEXT PRIMARY KEY,
        fingerprint BLOB NOT NULL,
        setlist_id INTEGER NOT NULL
    ) STRICT;
    """,
    """
    CREATE TABLE divider_submissions (
        submission TEXT PRIMARY KEY,
        setlist_id INTEGER NOT NULL REFERENCES setlists ON DELETE CASCADE,
        entry_id INTEGER NOT NULL,
        fingerprint BLOB NOT NULL
    ) STRICT;
    """,
]


class SchemaError(Exception):
    """The database can't be used by this version of the portal."""


def connect(path: Path) -> sqlite3.Connection:
    """Open the database. Each request uses its own connection."""
    # FastAPI may run one request's steps on different threads, never at once.
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 5000")
    return db


@contextmanager
def transaction(db: sqlite3.Connection, *, read_only: bool = False) -> Generator[None]:
    """Read one snapshot, taking the write lock up front unless only reading."""
    db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def migrate(path: Path) -> None:
    """Create or upgrade the database, readable only by the portal's user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600)
    db = connect(path)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise SchemaError(
                f"{path} was last used by a newer version of the portal"
                f" (database version {version}, this one knows {len(MIGRATIONS)})."
                " Run that version or a later one."
            )
        db.execute("PRAGMA journal_mode = WAL")
        for number, script in enumerate(MIGRATIONS[version:], version + 1):
            db.executescript(
                f"BEGIN IMMEDIATE; {script} PRAGMA user_version = {number}; COMMIT;"
            )
    finally:
        db.close()
