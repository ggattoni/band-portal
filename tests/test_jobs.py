"""Background work: the nightly backup, and starting and stopping."""

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Event, current_thread
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from band_portal import jobs, material, youtube
from band_portal.errors import PortalError
from tests.test_songs import add
from tests.test_youtube import save


def test_retries_retention_without_another_backup(db, config):
    day = datetime(2027, 1, 10, 3)
    jobs.back_up(db, config.backups, day)
    for number in range(1, 8):
        (config.backups / f"band-portal-2027-01-0{number}.db").touch()
    jobs.back_up(db, config.backups, day)
    assert len(list(config.backups.iterdir())) == 7
    assert not (config.backups / "band-portal-2027-01-01.db").exists()


def test_seven_nightly_backups_are_kept(member, db, config) -> None:
    add(member, "Slow Tide")
    config.backups.mkdir()
    (config.backups / "my own copy.db").touch()
    day = datetime(2027, 1, 1, 3)
    for number in range(9):
        jobs.back_up(db, config.backups, day + timedelta(days=number))
    kept = sorted(path.name for path in config.backups.iterdir())
    assert kept == [f"band-portal-2027-01-0{n}.db" for n in range(3, 10)] + [
        "my own copy.db"
    ]
    copy = config.backups / kept[-2]
    assert copy.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(copy)) as saved:
        assert saved.execute("SELECT title FROM songs").fetchall() == [("Slow Tide",)]
    # The copy of the day isn't replaced.
    add(member, "Northbound")
    jobs.back_up(db, config.backups, day + timedelta(days=8, hours=9))
    with closing(sqlite3.connect(copy)) as saved:
        assert saved.execute("SELECT count(*) FROM songs").fetchone() == (1,)


def test_a_missed_backup_is_made_up_for_before_the_next(db, config) -> None:
    def copies(day: int, hour: int, minute: int = 0) -> list[str]:
        jobs.back_up(db, config.backups, datetime(2027, 1, day, hour, minute))
        return sorted(path.name[-5:-3] for path in config.backups.iterdir())

    assert copies(4, 3) == ["04"]
    assert copies(5, 2, 59) == ["04"]  # not due yet
    # Off from then on, and back two nights later, before 3:00.
    assert copies(7, 1) == ["04", "06"]
    assert copies(7, 2) == ["04", "06"]
    assert copies(7, 3) == ["04", "06", "07"]


def test_backup_reserves_the_snapshot_including_wal_pages(db, config, monkeypatch):
    db.execute("CREATE TABLE blobs (data BLOB)")
    db.execute("INSERT INTO blobs VALUES (zeroblob(65536))")
    size = (
        db.execute("PRAGMA page_count").fetchone()[0]
        * db.execute("PRAGMA page_size").fetchone()[0]
    )
    assert size > config.database.stat().st_size
    space = SimpleNamespace(free=material.SPARE_SPACE + size)
    monkeypatch.setattr(material.shutil, "disk_usage", lambda _: space)
    day = datetime(2027, 1, 1, 3)
    with material.reserve(config.files, 1), pytest.raises(PortalError, match="full"):
        jobs.back_up(db, config.backups, day)
    assert not list(config.backups.iterdir())
    assert not db.in_transaction

    def grow_during_reservation(folder):
        assert folder == config.backups
        with closing(jobs.connect(config.database)) as writer:
            writer.execute("INSERT INTO blobs VALUES (zeroblob(65536))")
        return space

    monkeypatch.setattr(material.shutil, "disk_usage", grow_during_reservation)
    jobs.back_up(db, config.backups, day)
    assert (config.backups / "band-portal-2027-01-01.db").stat().st_size == size
    assert not db.in_transaction


def test_abandoned_backup_is_removed_before_reserving_space(db, config, monkeypatch):
    folder = config.backups
    folder.mkdir()
    for suffix in ("", "-journal", "-wal", "-shm"):
        (folder / f"band-portal-2027-01-01.part{suffix}").touch()
    (folder / "personal.part").touch()

    def space(path):
        assert list(path.iterdir()) == [folder / "personal.part"]
        return SimpleNamespace(free=material.SPARE_SPACE + 1024**2)

    monkeypatch.setattr(material.shutil, "disk_usage", space)
    jobs.back_up(db, folder, datetime(2027, 1, 2, 3))
    assert (folder / "band-portal-2027-01-02.db").exists()


def test_failed_backup_removes_partial_copy(db, config, monkeypatch):
    def fail(*_):
        raise sqlite3.OperationalError("disk")

    day = datetime(2027, 1, 1, 3)
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", fail)
        with pytest.raises(sqlite3.OperationalError, match="disk"):
            jobs.back_up(db, config.backups, day)
    assert not list(config.backups.iterdir())
    assert not db.in_transaction
    jobs.back_up(db, config.backups, day)
    assert (config.backups / "band-portal-2027-01-01.db").exists()


def test_the_same_application_can_start_again(app) -> None:
    for _ in range(2):
        with TestClient(app):
            assert app.state.jobs.thread.is_alive()
            assert app.state.jobs.maintenance.is_alive()
        assert not app.state.jobs.thread.is_alive()
        assert not app.state.jobs.maintenance.is_alive()


def test_a_new_link_wakes_the_background_work(app, member, db, monkeypatch) -> None:
    idle = Event()
    finished = Event()
    download_next = youtube.download_next

    def download(*args):
        more = download_next(*args)
        if more:
            finished.set()
        else:
            idle.set()
        return more

    def fetch(*_):
        raise youtube.Failed("Seen")

    monkeypatch.setattr(youtube, "fetch", fetch)
    monkeypatch.setattr(youtube, "download_next", download)
    song = add(member, "Slow Tide")
    with TestClient(app):
        assert idle.wait(5)
        save(member, song)
        assert finished.wait(5)
        link = youtube.find(db, song)
        assert link
        assert link.state == "failed"
        assert link.message == "Seen"
    assert not app.state.jobs.thread.is_alive()


def test_one_failure_does_not_stop_the_rest(app, monkeypatch, caplog) -> None:
    trash = Event()
    downloaded = Event()

    def fail(*_) -> None:
        raise OSError("disk")

    monkeypatch.setattr(jobs, "back_up", fail)
    monkeypatch.setattr(material, "empty_trash", lambda *_: trash.set())
    monkeypatch.setattr(youtube, "download_next", lambda *_: downloaded.set())
    with TestClient(app):
        assert trash.wait(5)
        assert downloaded.wait(5)
    assert "Background work failed" in caplog.text


def test_maintenance_runs_during_a_blocked_download(app, monkeypatch) -> None:
    downloading = Event()
    maintained = Event()
    connections = []

    def download(db, _folder, _size, stop):
        connections.append(db)
        downloading.set()
        stop.wait(10)
        return False

    def backup(db, *_):
        if downloading.wait(5):
            connections.append(db)

    monkeypatch.setattr(youtube, "download_next", download)
    monkeypatch.setattr(jobs, "back_up", backup)
    monkeypatch.setattr(material, "empty_trash", lambda *_: maintained.set())
    with TestClient(app):
        assert maintained.wait(5)
        assert len(connections) == 2
        assert connections[0] is not connections[1]


def test_downloads_continue_without_waiting_a_minute(app, monkeypatch) -> None:
    done = []
    enough = Event()

    def download(*_) -> bool:
        done.append(current_thread())
        if len(done) == 3:
            enough.set()
        return len(done) < 3

    monkeypatch.setattr(youtube, "download_next", download)
    with TestClient(app):
        assert enough.wait(5)
    assert done == [app.state.jobs.thread] * 3


@pytest.mark.parametrize("cancel", [True, False])
def test_both_threads_always_stop(app, cancel) -> None:
    started = asyncio.Event()

    async def run() -> None:
        async with app.router.lifespan_context(app):
            assert app.state.jobs.thread.is_alive()
            assert app.state.jobs.maintenance.is_alive()
            started.set()
            if not cancel:
                raise RuntimeError
            await asyncio.Event().wait()

    async def main() -> None:
        task = asyncio.create_task(run())
        await asyncio.wait_for(started.wait(), 5)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else RuntimeError):
            await task

    try:
        asyncio.run(main())
        assert not app.state.jobs.thread.is_alive()
        assert not app.state.jobs.maintenance.is_alive()
    finally:
        app.state.jobs.stop()


def test_stop_while_clearing_wake_does_not_sleep(config, db, monkeypatch) -> None:
    worker = jobs.Jobs(config)
    clear = worker.waiting.clear

    def stop_before_clear():
        worker.stopping.set()
        worker.waiting.set()
        clear()

    monkeypatch.setattr(worker.waiting, "clear", stop_before_clear)
    monkeypatch.setattr(worker.waiting, "wait", lambda _: pytest.fail("lost stop"))
    worker._run()


def test_downloads_can_be_turned_off(member, db, config, monkeypatch) -> None:
    save(member, add(member, "Slow Tide"))
    monkeypatch.setattr(youtube, "fetch", None)
    jobs.Jobs(replace(config, youtube=False))._download(db)
    link = youtube.find(db, 1)
    assert link
    assert link.state == "waiting"
