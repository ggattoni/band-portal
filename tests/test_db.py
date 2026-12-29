"""Creating and upgrading the database."""

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from band_portal import db as database
from band_portal.cli import app as cli
from band_portal.db import SchemaError, connect, migrate

FIRST = "CREATE TABLE songs (title TEXT) STRICT;"
SECOND = "ALTER TABLE songs ADD COLUMN artist TEXT;"
BROKEN = "CREATE TABLE extra (id INTEGER) STRICT; INSERT INTO missing VALUES (1);"


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "band-portal.db"


def run(path: Path, sql: str) -> list[tuple]:
    db = connect(path)
    try:
        return [tuple(row) for row in db.execute(sql)]
    finally:
        db.close()


def version(path: Path) -> int:
    return run(path, "PRAGMA user_version")[0][0]


def test_a_new_database_gets_every_migration(path, monkeypatch) -> None:
    monkeypatch.setattr(database, "MIGRATIONS", [FIRST, SECOND])
    migrate(path)
    assert version(path) == 2
    assert run(path, "SELECT title, artist FROM songs") == []


def test_an_upgrade_runs_only_what_is_new_and_keeps_data(path, monkeypatch) -> None:
    monkeypatch.setattr(database, "MIGRATIONS", [FIRST])
    migrate(path)
    run(path, "INSERT INTO songs VALUES ('Hey Jude')")
    monkeypatch.setattr(database, "MIGRATIONS", [FIRST, SECOND])
    for _ in range(2):  # The second time there is nothing left to do.
        migrate(path)
        assert version(path) == 2
        assert run(path, "SELECT * FROM songs") == [("Hey Jude", None)]


def test_a_failed_migration_leaves_nothing_behind(path, monkeypatch) -> None:
    monkeypatch.setattr(database, "MIGRATIONS", [FIRST, BROKEN])
    with pytest.raises(sqlite3.OperationalError):
        migrate(path)
    assert version(path) == 1
    assert run(path, "SELECT name FROM sqlite_schema") == [("songs",)]


def test_a_newer_database_is_refused(path, monkeypatch) -> None:
    newer = len(database.MIGRATIONS) + 1
    migrate(path)
    run(path, f"PRAGMA user_version = {newer}")
    with pytest.raises(SchemaError):
        migrate(path)
    monkeypatch.setenv("BAND_PORTAL_DATA", str(path.parent))
    for command in (["serve"], ["reset-login", "anna"]):
        result = CliRunner().invoke(cli, command)
        assert result.exit_code == 1
        assert "newer version" in result.stderr
    assert version(path) == newer


@pytest.mark.parametrize("column", ["is_admin", "is_active"])
def test_flags_are_only_zero_or_one(path, column) -> None:
    migrate(path)
    with pytest.raises(sqlite3.IntegrityError, match=column):
        run(
            path,
            "INSERT INTO members (username, password_hash, passkey_handle, created_at,"
            f" {column}) VALUES ('anna', '', x'00', 0, 2)",
        )
