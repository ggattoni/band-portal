"""Material: the recordings, sheets and other files kept with a song."""

import io
import logging
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
import zipfile
from collections.abc import Buffer, Collection, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
from threading import BoundedSemaphore, Lock
from typing import Literal, get_args
from uuid import uuid4

from band_portal import accounts, songs
from band_portal.accounts import DAY, CurrentMember
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _
from band_portal.i18n import in_every_language
from band_portal.text import form_length

type Kind = Literal["reference", "stem", "sheet", "attachment"]
KINDS: tuple[Kind, ...] = get_args(Kind.__value__)

AUDIO = {
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
}
# Only these open in the browser. Everything else is just a download.
OPENS = AUDIO | {".pdf": "application/pdf"}
FORMATS: dict[Kind, tuple[str, ...]] = {
    "reference": tuple(AUDIO),
    "stem": tuple(AUDIO),
    "sheet": (".pdf", ".musicxml", ".mxl", ".xml"),
    "attachment": (),  # any
}

# Other words for the usual instruments, to guess what a file is for.
ALIASES = {
    **dict.fromkeys(("vox", "vocal", "voice", "voci", "canto", "cori"), "Vocals"),
    **dict.fromkeys(("gtr", "chitarre", "chit"), "Guitar"),
    **dict.fromkeys(("drum", "batt"), "Drums"),
    **dict.fromkeys(("piano", "pianoforte", "keys", "synth", "tastiera"), "Keyboards"),
    "sax": "Saxophone",
}

# Forms read these limits.
MAX_LABEL = 60
MAX_NAME = 200

TRASH_DAYS = 30
SPARE_SPACE = 500 * 1024 * 1024  # left free, so that the database can still grow
SAME_LENGTH = 0.5  # seconds; formats such as MP3 add a little silence
PART = ".part"  # ends the names of files that aren't complete yet
PENDING = ".pending"
CHUNK = 1024 * 1024
PARSE_TIME = 2  # seconds of work a recording may take to measure

# After its time in the trash a file may be deleted at any moment, so it can't be
# listed or restored any more.
EXPIRED = f"deleted_at <= unixepoch() - {TRASH_DAYS * DAY}"
IN_TRASH = f"deleted_at > unixepoch() - {TRASH_DAYS * DAY}"

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class File:
    """A file kept with a song. Members are given by username."""

    id: int
    song_id: int
    song_title: str
    kind: Kind
    video: str | None  # the YouTube video it was downloaded from
    instrument: str  # empty for a full score, and for kinds without one
    label: str
    name: str
    size: int
    seconds: float | None
    stored: str
    version: int
    added_by_id: int
    added_by: str
    added_at: int
    deleted_at: int | None

    @property
    def title(self) -> str:
        """What to call the file on a page."""
        if self.kind in ("reference", "attachment"):
            return self.name
        what = accounts.shown_instrument(self.instrument) or _("Full score")
        return f"{what}, {self.label}" if self.label else what

    @property
    def extension(self) -> str:
        """The end of the file's name, such as `.wav`."""
        return extension(self.name)

    @property
    def media_type(self) -> str | None:
        """How the browser may open the file, if it may."""
        return None if self.kind == "attachment" else OPENS.get(self.extension)

    @property
    def days_left(self) -> int:
        """How many days the file stays in the trash."""
        assert self.deleted_at is not None
        left = self.deleted_at + TRASH_DAYS * DAY - time.time()
        return max(0, -int(-left // DAY))

    def can_change(self, member: CurrentMember) -> bool:
        """Whether a member may change, replace, delete or restore the file."""
        return member.can_manage or member.id == self.added_by_id


@dataclass(frozen=True)
class NewFile:
    """What a member says about a file they are adding."""

    name: str
    kind: Kind
    instrument: str = ""
    label: str = ""
    replaces: int | None = None  # id of the file it takes the place of
    version: int | None = None  # part edit version or song's manual reference version
    upload_id: str | None = None


FILE = """
    SELECT files.id, song_id, songs.title AS song_title, kind, video, instrument,
        label, name, size, seconds, stored, version, files.added_by AS added_by_id,
        username AS added_by, files.added_at, deleted_at
    FROM files JOIN songs ON songs.id = song_id
    JOIN members ON members.id = files.added_by
"""


def extension(name: str) -> str:
    """Return the end of a file's name, such as `.wav`."""
    return Path(name).suffix.lower()


# Looking up


def find(
    db: sqlite3.Connection, file_id: int, *, deleted: bool = False, song_id: int = 0
) -> File:
    """Return a file, or one in the trash if `deleted`."""
    row = db.execute(
        f"{FILE} WHERE files.id = ?"
        f" AND {IN_TRASH if deleted else 'deleted_at IS NULL'}",
        (file_id,),
    ).fetchone()
    if row is None or song_id not in (0, row["song_id"]):
        raise PortalError(_("This file isn't here any more."), 404)
    return File(**row)


def list_files(
    db: sqlite3.Connection, song_id: int, *, deleted: bool = False
) -> list[File]:
    """List a song's files, or those in its trash if `deleted`."""
    rows = db.execute(
        f"{FILE} WHERE song_id = ?"
        f" AND {IN_TRASH if deleted else 'deleted_at IS NULL'}"
        " ORDER BY instrument COLLATE NOCASE, label COLLATE NOCASE, files.id",
        (song_id,),
    )
    return [File(**row) for row in rows]


def reference(db: sqlite3.Connection, song_id: int) -> File | None:
    """Return a song's reference track."""
    row = db.execute(
        f"{FILE} WHERE song_id = ? AND kind = 'reference' AND deleted_at IS NULL",
        (song_id,),
    ).fetchone()
    return File(**row) if row else None


def recent(db: sqlite3.Connection, limit: int) -> list[File]:
    """List the files added last."""
    rows = db.execute(
        f"{FILE} WHERE deleted_at IS NULL ORDER BY files.id DESC LIMIT ?", (limit,)
    )
    return [File(**row) for row in rows]


def rehearsal_parts(
    db: sqlite3.Connection, plays: Collection[str]
) -> dict[int, list[File]]:
    """Group the member's parts for all songs being rehearsed."""
    if not plays:
        return {}
    wanted = {name.casefold() for name in plays}
    parts: dict[int, list[File]] = {}
    rows = db.execute(
        f"{FILE} WHERE songs.stage = 'rehearsing' AND deleted_at IS NULL"
        " AND instrument != '' ORDER BY instrument COLLATE NOCASE,"
        " label COLLATE NOCASE, files.id"
    )
    for row in rows:
        if row["instrument"].casefold() in wanted:
            parts.setdefault(row["song_id"], []).append(File(**row))
    return parts


def instruments(db: sqlite3.Connection) -> list[str]:
    """List instruments to suggest: the usual ones, and those the band uses."""
    rows = db.execute(
        "SELECT instrument FROM member_instruments"
        " UNION SELECT instrument FROM files WHERE instrument != ''"
    )
    used = {row["instrument"].casefold(): row["instrument"] for row in rows}
    known = {name.casefold(): name for name in accounts.INSTRUMENTS}
    return list((known | {k: v for k, v in used.items() if k not in known}).values())


def instrument_words(db: sqlite3.Connection) -> dict[str, str]:
    """Map words in file names to the instrument they mean, as it's shown."""
    words = dict(ALIASES)
    for name in instruments(db):
        usual = name in accounts.INSTRUMENTS
        words |= dict.fromkeys(in_every_language(name) if usual else [name], name)
    return {word: accounts.shown_instrument(name) for word, name in words.items()}


def odd_lengths(files: list[File]) -> set[int]:
    """Flag outliers, or the conflicting lengths when there's no clear outlier."""
    lengths = {f.id: f.seconds for f in files if f.kind == "stem" and f.seconds}
    if not lengths:
        return set()
    shortest, longest = min(lengths.values()), max(lengths.values())
    if longest - shortest <= SAME_LENGTH:
        return set()
    outliers = {
        file_id
        for file_id, one in lengths.items()
        if 2 * sum(abs(one - other) <= SAME_LENGTH for other in lengths.values())
        <= len(lengths)
    }
    remaining = {i: s for i, s in lengths.items() if i not in outliers}
    if not remaining:
        return outliers
    shortest, longest = min(remaining.values()), max(remaining.values())
    return outliers | {
        file_id
        for file_id, duration in remaining.items()
        if max(longest - duration, duration - shortest) > SAME_LENGTH
    }


# Adding


def clean_name(name: str) -> str:
    """Make a file name safe to offer for download, keeping it recognizable."""
    name = unicodedata.normalize("NFC", name).replace("\\", "/").rpartition("/")[2]

    def printable(text: str) -> str:
        return "".join(c for c in text if c.isprintable() and c not in '<>:"|?*')

    name = name.strip()
    suffix = Path(name).suffix
    stem = printable(name.removesuffix(suffix)).strip().lstrip(".") or "file"
    if PureWindowsPath(stem).is_reserved():
        stem = "_" + stem
    return _fit_name(stem, printable(suffix).rstrip(". "))


def _fit_name(stem: str, end: str) -> str:
    # Leave room for the extension and duplicate counter even in a UTF-8 ZIP.
    end = end[: MAX_NAME - 4]
    while form_length(end) > MAX_NAME - 4 or len(end.encode()) > 251:
        end = end[:-1]
    stem = stem[:MAX_NAME]
    while form_length(stem + end) > MAX_NAME or len((stem + end).encode()) > 255:
        stem = stem[:-1]
    return stem + end


def archive_name(title: str) -> str:
    """Keep both sides of separators in a title, unlike an uploaded path."""
    return title.replace("/", "-").replace("\\", "-")


def _clean_part(
    db: sqlite3.Connection, kind: Kind, instrument: str, label: str
) -> tuple[str, str]:
    """Check what a stem or sheet is for. Other kinds have neither."""
    if kind not in ("stem", "sheet"):
        return "", ""
    instrument, label = " ".join(instrument.split()), " ".join(label.split())
    if kind == "stem" and not instrument:
        raise PortalError(_("Choose the instrument the stem is for."))
    if "," in instrument:
        raise PortalError(
            _("Use one instrument without commas. Add details in the label.")
        )
    if form_length(instrument) > accounts.MAX_INSTRUMENT:
        raise PortalError(
            _("Use at most {limit} characters for the instrument.").format(
                limit=accounts.MAX_INSTRUMENT
            )
        )
    if form_length(label) > MAX_LABEL:
        raise PortalError(
            _("Use at most {limit} characters for the label.").format(limit=MAX_LABEL)
        )
    instrument = accounts.stored_instrument(instrument)
    known = {name.casefold(): name for name in instruments(db)}
    return known.get(instrument.casefold(), instrument), label


def _replaced(
    db: sqlite3.Connection, member: CurrentMember, song_id: int, new: NewFile
) -> File | None:
    """Return the file that a new one takes the place of, if the member may."""
    if new.kind == "reference":
        old = reference(db, song_id)
        # A download that finished since the form opened still yields to an upload.
        if (old.id if old else None) != new.replaces and not (old and old.video):
            raise PortalError(
                _("The reference track changed. Check the song before trying again."),
                409,
            )
    elif new.replaces is not None:
        old = find(db, new.replaces, song_id=song_id)
        if old.kind != new.kind:
            raise PortalError(_("A file can only replace one of the same kind."))
    else:
        return None
    # An uploaded recording always wins over a downloaded one.
    if old and not old.video and not old.can_change(member):
        raise PortalError(
            _("{member} added this file. Only they or an admin can replace it.").format(
                member=old.added_by
            ),
            403,
        )
    if new.kind == "reference":
        if songs.find(db, song_id).reference_version != (new.version or 0):
            raise PortalError(
                _("The reference track changed. Check the song before trying again."),
                409,
            )
    elif old and old.kind in ("stem", "sheet") and old.version != new.version:
        raise PortalError(
            _("This file changed. Check the song before replacing it."), 409
        )
    return old


def _saved_upload(
    db: sqlite3.Connection, member: CurrentMember, song_id: int, new: NewFile, size: int
) -> int | None:
    if not new.upload_id:
        return None
    row = db.execute(
        "SELECT id, name, kind, size, instrument, label, deleted_at FROM files"
        " WHERE added_by = ? AND song_id = ? AND upload_id = ?",
        (member.id, song_id, new.upload_id),
    ).fetchone()
    if not row:
        return None
    if row["deleted_at"] is not None or (row["name"], row["kind"], row["size"]) != (
        new.name,
        new.kind,
        size,
    ):
        raise PortalError(_("This upload already finished. Check the song."), 409)
    if (row["instrument"], row["label"]) != (new.instrument, new.label):
        raise PortalError(
            _(
                "This upload already finished with different details."
                " Edit it on the song."
            ),
            409,
        )
    return row["id"]


def check(
    db: sqlite3.Connection, member: CurrentMember, song_id: int, new: NewFile, size: int
) -> NewFile | int:
    """Validate an upload before receiving the file."""
    songs.find(db, song_id)
    name = clean_name(new.name)
    allowed = FORMATS[new.kind]
    if allowed and extension(name) not in allowed:
        formats = ", ".join(end[1:].upper() for end in allowed)
        raise PortalError(
            _("Use one of these formats: {formats}.").format(formats=formats), 415
        )
    instrument, label = _clean_part(db, new.kind, new.instrument, new.label)
    new = replace(new, name=name, instrument=instrument, label=label)
    # Keep the receipt and replacement checks on the same snapshot.
    db.execute("BEGIN")
    with db:
        if saved := _saved_upload(db, member, song_id, new, size):
            return saved
        _replaced(db, member, song_id, new)
    return new


def new_part(folder: Path) -> Path:
    """Choose where to write a file until it's complete."""
    ensure_folder(folder)
    return folder / f"{uuid4().hex}{PART}"


@contextmanager
def upload_part(folder: Path, size: int) -> Generator[Path]:
    """Keep space reserved through the commit and cleanup."""
    part = new_part(folder)
    with reserve(folder, size):
        try:
            yield part
        finally:
            part.unlink(missing_ok=True)


def _sync_directory(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ensure_folder(folder: Path) -> None:
    """Persist the files directory itself before committing its first file."""
    if not folder.is_dir():
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        _sync_directory(folder.parent)


_reserving = Lock()
_reserved: list[int] = []  # sizes of the files being written now


@contextmanager
def reserve(folder: Path, size: int) -> Generator[None]:
    """Hold disk space while a file is written, or refuse if it would fill the disk.

    What is already written counts twice until the file is complete. That can only
    refuse a file too early, never too late.
    """
    with _reserving:
        free = shutil.disk_usage(folder).free - sum(_reserved)
        if free < size + SPARE_SPACE:
            raise PortalError(
                _("The server's disk is almost full. Tell your admin."), 507
            )
        _reserved.append(size)
    try:
        yield
    finally:
        with _reserving:
            _reserved.remove(size)


MEASURE = """
import sys
from contextlib import redirect_stdout
from tinytag import TinyTag, TinyTagException

try:
    with redirect_stdout(sys.stderr):
        duration = TinyTag.get(sys.argv[1], tags=False).duration
except TinyTagException:
    duration = None
if duration is not None:
    print(duration)
"""
_measurement_slots = BoundedSemaphore(3)  # one measuring, two waiting
_measuring = Lock()


def _measure(path: Path, deadline: float) -> float | None:
    command = [sys.executable, "-c", MEASURE, path]

    def remaining() -> float:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise subprocess.TimeoutExpired(command, PARSE_TIME)
        return seconds

    remaining()
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        try:
            output, _ = process.communicate(timeout=remaining())
        except subprocess.TimeoutExpired:
            process.kill()
            raise
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command)
        if not output:
            return None
        try:
            duration = float(output)
        except ValueError:
            log.warning("Invalid recording duration: expected a number")
            return None
        if not math.isfinite(duration) or duration < 0:
            log.warning("Invalid recording duration: %s", duration)
            return None
        return duration


def _length(path: Path) -> float | None:
    """Return the length of a recording in seconds, if it can be read.

    A file made to be slow to read would hold up everyone's pages, so there is a time
    limit, and only one is read at once.
    """
    deadline = time.monotonic() + PARSE_TIME
    if not _measurement_slots.acquire(blocking=False):
        log.warning("Skipping recording duration: measurement queue full")
        return None
    try:
        if not _measuring.acquire(timeout=max(0, deadline - time.monotonic())):
            log.warning("Timed out waiting to measure a recording")
            return None
        try:
            return _measure(path, deadline)
        finally:
            _measuring.release()
    except subprocess.TimeoutExpired:
        log.warning("Timed out measuring a recording")
        return None
    except (OSError, subprocess.CalledProcessError):
        log.exception("Could not measure a recording")
        return None
    finally:
        _measurement_slots.release()


@dataclass(frozen=True)
class Prepared:
    """A complete file ready to be renamed inside a short transaction."""

    part: Path
    stored: Path
    size: int
    seconds: float | None


@contextmanager
def prepare(part: Path, kind: Kind) -> Generator[Prepared]:
    """Do slow work before locking, and undo a rename if the transaction fails."""
    seconds = _length(part) if kind in ("reference", "stem") else None
    with part.open("rb") as file:
        os.fsync(file.fileno())
    stored = part.with_suffix("")
    # A process crash between rename and COMMIT skips the rollback below.
    marker = stored.with_suffix(PENDING)
    marker.touch(exist_ok=False)
    try:
        yield Prepared(part, stored, part.stat().st_size, seconds)
    except BaseException:
        stored.unlink(missing_ok=True)
        marker.unlink()
        raise
    try:
        marker.unlink()
    except OSError:
        log.exception("Couldn't remove %s. Retrying at startup.", marker)


def _insert(
    db: sqlite3.Connection,
    song_id: int,
    new: NewFile,
    member_id: int,
    video: str | None,
    ready: Prepared,
) -> int:
    ready.part.rename(ready.stored)
    _sync_directory(ready.stored.parent)
    return db.execute(
        "INSERT INTO files (song_id, kind, video, instrument, label, name, size,"
        " seconds, stored, added_by, added_at, upload_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (
            song_id,
            new.kind,
            video,
            new.instrument,
            new.label,
            new.name,
            ready.size,
            ready.seconds,
            ready.stored.name,
            member_id,
            int(time.time()),
            new.upload_id,
        ),
    ).fetchone()[0]


def _reference_changed(db: sqlite3.Connection, song_id: int) -> None:
    db.execute(
        "UPDATE songs SET reference_version = reference_version + 1 WHERE id = ?",
        (song_id,),
    )


def _trash(db: sqlite3.Connection, file_id: int) -> None:
    db.execute(
        "UPDATE files SET deleted_at = ? WHERE id = ?", (int(time.time()), file_id)
    )


def check_sender(db: sqlite3.Connection, member: CurrentMember) -> CurrentMember:
    """Check that who is uploading is still signed in."""
    current = accounts.session_by_hash(db, member.token_hash)
    if current is None:
        raise PortalError(_("You were signed out. Sign in again, then upload."), 403)
    return current


def add(
    db: sqlite3.Connection,
    member: CurrentMember,
    song_id: int,
    new: NewFile,
    part: Path,
) -> int:
    """Keep a complete upload. A file it replaces goes to the trash."""
    with prepare(part, new.kind) as ready, transaction(db):
        member = check_sender(db, member)
        if saved := _saved_upload(db, member, song_id, new, ready.size):
            return saved
        if old := _replaced(db, member, song_id, new):
            _trash(db, old.id)
        if new.kind == "reference":
            _reference_changed(db, song_id)
        return _insert(db, song_id, new, member.id, None, ready)


def add_download(
    db: sqlite3.Connection,
    song_id: int,
    name: str,
    member_id: int,
    video: str,
    ready: Prepared,
) -> None:
    """Keep a downloaded reference track, inside the caller's transaction."""
    new = NewFile(clean_name(name), "reference")
    if old := reference(db, song_id):
        _trash(db, old.id)
    _insert(db, song_id, new, member_id, video, ready)


# Changing


def _find_own(
    db: sqlite3.Connection, member: CurrentMember, file_id: int, deleted: bool = False
) -> File:
    file = find(db, file_id, deleted=deleted)
    if not file.can_change(member):
        raise PortalError(
            _("{member} added this file. Only they or an admin can change it.").format(
                member=file.added_by
            ),
            403,
        )
    return file


def edit(
    db: sqlite3.Connection,
    member: CurrentMember,
    file_id: int,
    instrument: str,
    label: str,
    version: int,
) -> None:
    """Correct what a stem or sheet is for, if it's still the `version` edited."""
    with transaction(db):
        file = _find_own(db, member, file_id)
        instrument, label = _clean_part(db, file.kind, instrument, label)
        if (file.instrument, file.label) == (instrument, label):
            return
        if file.version != version:
            raise PortalError(
                _(
                    "Someone changed this file while you were editing. It's now"
                    " “{title}”. Yours isn't saved yet."
                ).format(title=file.title),
                409,
            )
        db.execute(
            "UPDATE files SET instrument = ?, label = ?, version = version + 1"
            " WHERE id = ?",
            (instrument, label, file_id),
        )


def delete(db: sqlite3.Connection, member: CurrentMember, file_id: int) -> File:
    """Move a file to its song's trash."""
    with transaction(db):
        file = _find_own(db, member, file_id)
        _trash(db, file_id)
        if file.kind == "reference":
            _reference_changed(db, file.song_id)
    return file


def restore(
    db: sqlite3.Connection, member: CurrentMember, file_id: int, folder: Path
) -> File:
    """Take a file back out of the trash."""
    with transaction(db):
        file = _find_own(db, member, file_id, deleted=True)
        if not (folder / file.stored).is_file():
            raise PortalError(
                _("This file is missing on the server. Tell your admin."), 404
            )
        if file.kind == "reference":
            if reference(db, file.song_id):
                raise PortalError(
                    _(
                        "The song has another reference track now."
                        " Delete that one first."
                    ),
                    409,
                )
            _reference_changed(db, file.song_id)
        if file.video:
            # A new link revision also invalidates a worker already fetching it.
            db.execute(
                "INSERT OR REPLACE INTO youtube"
                " (song_id, video, state, message, external_message,"
                " tries, next_at, added_by)"
                " SELECT song_id, video, CASE WHEN state = 'waiting' THEN 'done'"
                " ELSE state END, CASE WHEN state = 'waiting' THEN '' ELSE message END,"
                " external_message, tries, next_at, added_by"
                " FROM youtube WHERE song_id = ?",
                (file.song_id,),
            )
        db.execute("UPDATE files SET deleted_at = NULL WHERE id = ?", (file_id,))
    return file


# Cleaning up


def empty_trash(db: sqlite3.Connection, folder: Path) -> None:
    """Remove files that have been in the trash for long enough.

    The database forgets a file only once it's gone, so whatever fails or is
    interrupted is tried again next time, without affecting other files.
    """
    # Only a constant is added.
    # nosemgrep: formatted-sql-query  # noqa: ERA001
    for row in db.execute(f"SELECT id FROM files WHERE {EXPIRED}").fetchall():
        try:
            with transaction(db):
                # A restore may have committed since the initial scan.
                expired = db.execute(
                    f"SELECT stored FROM files WHERE id = ? AND {EXPIRED}",
                    (row["id"],),
                ).fetchone()
                if expired:
                    (folder / expired["stored"]).unlink(missing_ok=True)
                    db.execute("DELETE FROM files WHERE id = ?", (row["id"],))
        except OSError:
            log.exception("A file in the trash couldn't be deleted. Trying later.")


def remove_parts(db: sqlite3.Connection, folder: Path) -> None:
    """Remove what unfinished uploads and downloads left when the portal stopped."""
    # An older database restored from backup can legitimately lack unmarked files.
    for marker in folder.glob(f"*{PENDING}"):
        if not re.fullmatch("[0-9a-f]{32}", marker.stem):
            continue
        row = db.execute("SELECT 1 FROM files WHERE stored = ?", (marker.stem,))
        if row.fetchone() is None:
            marker.with_suffix("").unlink(missing_ok=True)
        marker.unlink()
    for part in folder.glob(f"*{PART}"):
        if part.is_dir():
            shutil.rmtree(part)
        else:
            part.unlink()


# Downloading together


class _Chunks(io.RawIOBase):
    """A file that hands over what was written to it."""

    def __init__(self) -> None:
        self.written: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data: Buffer) -> int:
        self.written.append(bytes(data))
        return len(self.written[-1])

    def take(self) -> bytes:
        data, self.written = b"".join(self.written), []
        return data


def zip_stems(files: list[File], folder: Path) -> Iterator[bytes]:
    """Write a ZIP of a song's stems, without keeping it in memory or on disk."""
    names: set[str] = set()
    numbers: dict[str, int] = {}  # the next one to try for a repeated title
    out = _Chunks()
    # Recordings barely shrink, so level 0 only packs them. Plain "stored" entries
    # can't be read by every program when their size comes after them.
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=0) as archive:
        for file in files:
            suffix = file.extension
            name = clean_name(archive_name(file.title) + suffix)
            key = name.casefold()
            stem = name.removesuffix(suffix)
            number = numbers.get(key, 2)
            while name.casefold() in names:
                name = _fit_name(stem, f" {number}{suffix}")
                number += 1
            numbers[key] = number
            names.add(name.casefold())
            large = file.size >= zipfile.ZIP64_LIMIT // 2
            with (
                (folder / file.stored).open("rb") as source,
                archive.open(name, "w", force_zip64=large) as entry,
            ):
                while chunk := source.read(CHUNK):
                    entry.write(chunk)
                    yield out.take()
    yield out.take()
