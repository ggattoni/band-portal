"""Work the portal does by itself: downloads, emptying the trash and backups."""

import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Thread

from band_portal import material, youtube
from band_portal.config import Config
from band_portal.db import connect

BACKUP_HOUR = 3  # in the band's time zone, or as soon as the portal runs after it
BACKUPS = 7
PAUSE = 60  # seconds between looking for work, unless woken up

log = logging.getLogger(__name__)


class Jobs:
    """Run downloads one at a time, independently of periodic maintenance."""

    def __init__(self, config: Config) -> None:
        """Prepare the workers without starting them."""
        self.config = config
        self.stopping = Event()
        self.waiting = Event()
        self.thread = Thread(target=self._run, name="downloads")
        self.maintenance = Thread(target=self._maintain, name="maintenance")

    def start(self) -> None:
        """Start working. Call it once, before any request is handled."""
        with closing(connect(self.config.database)) as db:
            material.remove_parts(db, self.config.files)
        self.thread.start()
        try:
            self.maintenance.start()
        except BaseException:
            self.stopping.set()
            self.waiting.set()
            self.thread.join()
            raise

    def wake(self) -> None:
        """Look for work now."""
        self.waiting.set()

    def stop(self) -> None:
        """Stop, giving up on a download that is running. It starts again later."""
        self.stopping.set()
        self.waiting.set()
        self.thread.join()
        self.maintenance.join()

    def _run(self) -> None:
        while True:
            self.waiting.clear()
            if self.stopping.is_set():
                return
            more = False
            try:
                with closing(connect(self.config.database)) as db:
                    more = self._download(db)
            except youtube.Stopped:
                return
            except Exception:
                log.exception("Download failed. Trying again later.")
            if not more:
                self.waiting.wait(PAUSE)

    def _maintain(self) -> None:
        while not self.stopping.is_set():
            for job in (self._back_up, self._empty_trash):
                try:
                    with closing(connect(self.config.database)) as db:
                        job(db)
                except Exception:
                    log.exception("Background work failed. It will be tried again.")
            self.stopping.wait(PAUSE)

    def _back_up(self, db: sqlite3.Connection) -> None:
        back_up(db, self.config.backups, datetime.now().astimezone())

    def _empty_trash(self, db: sqlite3.Connection) -> None:
        material.empty_trash(db, self.config.files)

    def _download(self, db: sqlite3.Connection) -> bool:
        return self.config.youtube and youtube.download_next(
            db, self.config.files, self.config.max_file, self.stopping
        )


def back_up(db: sqlite3.Connection, folder: Path, now: datetime) -> None:
    """Copy the database once a night, and keep the latest copies.

    A copy is named after the night it was due, even if it's made later.
    """
    night = now - timedelta(hours=BACKUP_HOUR)  # until then, it's still the last one
    copy = folder / f"band-portal-{night:%Y-%m-%d}.db"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _prune(folder)
    if not copy.exists():
        _copy_database(db, copy)
        _prune(folder)


def _copy_database(db: sqlite3.Connection, copy: Path) -> None:
    part = copy.with_suffix(material.PART)
    # Count and copy the same snapshot, including pages still in the WAL.
    db.execute("BEGIN")
    with db:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        size = pages * db.execute("PRAGMA page_size").fetchone()[0]
        with material.reserve(copy.parent, size):
            try:
                part.touch(mode=0o600)
                with closing(sqlite3.connect(part)) as target:
                    db.backup(target)
                    target.execute("PRAGMA journal_mode = DELETE")  # one file, no -wal
                part.rename(copy)
            finally:
                part.unlink(missing_ok=True)


def _prune(folder: Path) -> None:
    prefix = r"band-portal-\d{4}-\d\d-\d\d\."
    copies = []
    for path in sorted(folder.iterdir()):
        if re.fullmatch(prefix + "db", path.name):
            copies.append(path)
        elif re.fullmatch(prefix + r"part(?:-journal|-wal|-shm)?", path.name):
            path.unlink()
    for old in copies[:-BACKUPS]:
        old.unlink()
