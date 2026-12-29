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
def transaction(db: sqlite3.Connection) -> Generator[None]:
    """Hold the write lock, so checks and the writes they guard are one step."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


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
