"""Reference tracks downloaded from YouTube."""

import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from band_portal import material, songs
from band_portal.accounts import CurrentMember
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import N_
from band_portal.i18n import gettext as _
from band_portal.text import form_length

type State = Literal["waiting", "failed", "done"]

MAX_LINK = 500  # the form reads it
HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
TIME_LIMIT = 20 * 60
MAX_PAUSE = 60 * 60

# yt-dlp deprioritizes damaged formats but can still select them.
FORMATS = (
    "(bestaudio[ext=m4a]/bestaudio/best)"
    "[format_note!~=?'(?i)damaged|incomplete|last 2 hours']"
)

# Runs yt-dlp with a limit on every file it or ffmpeg writes. Its own size limit
# misses downloads in pieces and those of unknown size.
LIMITED = """
import resource, runpy, sys
size = int(sys.argv.pop(1))
resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))
runpy.run_module("yt_dlp", run_name="__main__", alter_sys=True)
"""

# How yt-dlp words trouble with the connection or a server, at any stage.
NETWORK = re.compile(
    r"unable to download video data|\[download\] Got error|content too short"
    r"|Did not get any data blocks|network is unreachable|connection (reset|refused)"
    r"|timed out|name or service not known|temporary failure in name resolution"
    r"|nodename nor servname provided"
    r"|\(caused by <?(HTTPError|TransportError|IncompleteRead|SSLError|ProxyError)",
    re.IGNORECASE,
)
NO_ANSWER = "Failed to extract any player response"  # the warnings say why

log = logging.getLogger(__name__)


class Offline(Exception):
    """YouTube, or a server it keeps recordings on, can't be reached or is stuck."""


class Failed(Exception):
    """The download can't work, for a reason worth showing."""


class ExternalFailure(Failed):
    """A reason supplied by the downloader, not a portal translation key."""


class Stopped(Exception):
    """The portal is shutting down."""


class Obsolete(Exception):
    """The song no longer needs this download."""


@dataclass(frozen=True)
class Link:
    """A song's YouTube link, and how its download is going."""

    id: int  # another one each time a link is saved, even for the same video
    song_id: int
    video: str
    state: State
    message: str
    external_message: bool
    tries: int
    added_by_id: int
    added_by: str

    @property
    def url(self) -> str:
        """The video's address."""
        return video_url(self.video)

    @property
    def shown_message(self) -> str:
        """Translate only portal messages, including the old size-specific refusal."""
        if self.external_message:
            return self.message
        legacy = re.fullmatch(
            r"It's live, still being processed, or larger than ([0-9]+) MB\.",
            self.message,
        )
        if legacy:
            return _(
                "It's live, still being processed, or larger than {size} MB."
            ).format(size=legacy[1])
        return _(self.message) if self.message else ""

    def can_change(self, member: CurrentMember) -> bool:
        """Whether a member may change the link. Anyone may fix a failed one."""
        return (
            self.state == "failed" or member.can_manage or member.id == self.added_by_id
        )


def video_url(video: str) -> str:
    """Return the address of a video."""
    return f"https://www.youtube.com/watch?v={video}"


def video_in(link: str) -> str:
    """Return the id of the video a link is for.

    Only the id is kept, so nothing else in a link ever reaches the downloader.
    """
    if form_length(link) > MAX_LINK:
        raise PortalError(
            _("Use at most {limit} characters for the YouTube link.").format(
                limit=MAX_LINK
            )
        )
    link = link.strip()
    if "://" not in link:
        link = f"https://{link}"
    try:
        parts = urlsplit(link)
        host = parts.hostname
    except ValueError:
        parts, host = urlsplit(""), None
    folder, _slash, rest = parts.path.strip("/").partition("/")
    video = ""
    if host == "youtu.be":
        video = folder
    elif host in HOSTS and folder == "watch":
        video = parse_qs(parts.query).get("v", [""])[0]
    elif host in HOSTS and folder in ("shorts", "live", "embed"):
        video = rest
    if parts.scheme not in ("http", "https") or not VIDEO.fullmatch(video):
        raise PortalError(_("Paste the link of one YouTube video."))
    return video


# The link


def find(db: sqlite3.Connection, song_id: int) -> Link | None:
    """Return a song's link."""
    row = db.execute(
        "SELECT youtube.id, song_id, video, state, message, external_message, tries,"
        " added_by AS added_by_id, username AS added_by"
        " FROM youtube JOIN members ON members.id = added_by"
        " WHERE song_id = ?",
        (song_id,),
    ).fetchone()
    return Link(**row) if row else None


def _check_own(link: Link | None, member: CurrentMember, expected: int) -> None:
    if link and not link.can_change(member):
        raise PortalError(
            _("{member} added this link. Only they or an admin can change it.").format(
                member=link.added_by
            ),
            403,
        )
    if (link.id if link else 0) != expected:
        raise PortalError(
            _("The link changed. Check the song before trying again."), 409
        )


def save(
    db: sqlite3.Connection,
    member: CurrentMember,
    song_id: int,
    link: str,
    expected: int,
    folder: Path,
) -> None:
    """Save a song's link, to be downloaded soon."""
    with transaction(db):
        songs.find(db, song_id)
        old = find(db, song_id)
        _check_own(old, member, expected)
        video = video_in(link)
        if old and old.video == video:
            track = material.reference(db, song_id)
            if old.state == "done" and track and track.video is None:
                return
            has_it = (
                track is not None
                and track.video == video
                and (folder / track.stored).is_file()
            )
            if old.state == "waiting" or (old.state == "done" and has_it):
                return
        db.execute(
            "INSERT OR REPLACE INTO youtube (song_id, video, state, added_by)"
            " VALUES (?, ?, 'waiting', ?)",
            (song_id, video, member.id),
        )


def remove(
    db: sqlite3.Connection, member: CurrentMember, song_id: int, expected: int
) -> None:
    """Forget a song's link. A recording that was downloaded stays."""
    with transaction(db):
        _check_own(find(db, song_id), member, expected)
        db.execute("DELETE FROM youtube WHERE song_id = ?", (song_id,))


# The download


NEEDED = """
    state = 'waiting' AND NOT EXISTS (
        SELECT 1 FROM files WHERE files.song_id = youtube.song_id
        AND kind = 'reference' AND files.video IS NULL AND deleted_at IS NULL
    )
"""


def _next(db: sqlite3.Connection) -> Link | None:
    """Return a link to download now. Songs with an uploaded recording need none."""
    row = db.execute(
        f"SELECT song_id FROM youtube WHERE {NEEDED} AND next_at <= ?"
        " ORDER BY next_at, song_id LIMIT 1",
        (int(time.time()),),
    ).fetchone()
    link = find(db, row["song_id"]) if row else None
    return link if link and link.state == "waiting" else None


def _finish(
    db: sqlite3.Connection,
    link: Link,
    state: State,
    message: str = "",
    pause: int = 0,
    *,
    external: bool = False,
) -> None:
    """Record how a try went, unless the link was saved again meanwhile."""
    db.execute(
        "UPDATE youtube SET state = ?, message = ?, external_message = ?,"
        " tries = tries + 1, next_at = ?"
        " WHERE id = ? AND state = 'waiting'",
        (state, message, external, int(time.time()) + pause, link.id),
    )


def download_next(
    db: sqlite3.Connection, folder: Path, max_size: int, stop: Event
) -> bool:
    """Download one waiting recording. Return whether there was one."""
    link = _next(db)
    if link is None:
        return False

    def still_needed() -> bool:
        return (
            db.execute(
                f"SELECT 1 FROM youtube WHERE id = ? AND {NEEDED}", (link.id,)
            ).fetchone()
            is not None
        )

    try:
        material.ensure_folder(folder)
        # Reserve room for both the source and the repackaged copy until cleanup.
        with (
            material.reserve(folder, 2 * max_size),
            tempfile.TemporaryDirectory(dir=folder, suffix=material.PART) as work,
        ):
            found = fetch(link.video, Path(work), max_size, stop, still_needed)
            _keep(db, link, found, folder)
    except Stopped:
        raise
    except Obsolete:
        return True
    except Offline as error:
        pause = min(60 * 2 ** min(link.tries, 10), MAX_PAUSE)
        _finish(db, link, "waiting", str(error), pause)
    except PortalError as error:  # no space left
        _finish(db, link, "waiting", str(error), MAX_PAUSE)
    except Failed as error:
        _finish(
            db, link, "failed", str(error), external=isinstance(error, ExternalFailure)
        )
    except OSError:
        log.exception("The download for song %s failed", link.song_id)
        _finish(db, link, "failed", N_("The server couldn't save the recording."))
    except Exception:
        log.exception("Unexpected download failure for song %s", link.song_id)
        _finish(db, link, "waiting", N_("The server couldn't finish the download."), 60)
    return True


def _keep(db: sqlite3.Connection, link: Link, found: Path, folder: Path) -> None:
    """Make a download the reference track, if the song still needs it."""
    part = found.rename(material.new_part(folder))
    try:
        with material.prepare(part, "reference") as ready, transaction(db):
            now = find(db, link.song_id)
            if now is None or now.id != link.id:
                return
            current = material.reference(db, link.song_id)
            if current and not current.video:
                return
            material.add_download(
                db, link.song_id, found.name, link.added_by_id, link.video, ready
            )
            _finish(db, link, "done")
    finally:
        part.unlink(missing_ok=True)


def fetch(
    video: str,
    work: Path,
    max_size: int,
    stop: Event,
    still_needed: Callable[[], bool] | None = None,
) -> Path:
    """Download the sound of a video into an empty folder."""
    # A separate process can be stopped, and can't take the portal down with it.
    command = [
        *(sys.executable, "-c", LIMITED, str(max_size)),
        *("--ignore-config", "--no-plugin-dirs"),
        *("--no-cache-dir", "--no-remote-components", "--no-playlist"),
        *("--quiet", "--no-progress", "--color", "never"),
        *("--socket-timeout", "20"),
        *("--match-filters", "!is_live & live_status!=?post_live"),
        *("--max-filesize", str(max_size), "--abort-on-unavailable-fragments"),
        # M4A plays everywhere. ffmpeg repackages it, or phones get its length wrong.
        *("--format", f"{FORMATS}[filesize<=?{max_size}]"),
        *("--print", "after_move:duration=%(duration)s"),
        *("--extract-audio", "--audio-format", "m4a"),
        *("--paths", str(work), "--output", "%(title).100B.%(ext)s"),
        *("--", video_url(video)),
    ]
    deadline = time.monotonic() + TIME_LIMIT
    report = work / "errors"
    status, said = _run(command, report, stop, deadline, still_needed)
    largest = max(
        (path.stat().st_size for path in work.iterdir() if path != report),
        default=0,
    )
    # A failed write stops at RLIMIT_FSIZE; a successful file may fit exactly.
    full = largest > max_size or (status != 0 and largest == max_size)
    if status and not full:
        if _temporary(said):
            raise Offline(N_("YouTube can't be reached."))
        if reason := _reason(said):
            raise ExternalFailure(reason)
        raise Failed(N_("The download failed."))
    found = next(work.glob("*.m4a"), None)
    if full or found is None:
        raise Failed(
            N_("It's live, still being processed, or larger than this server allows.")
        )
    if found.stat().st_size == 0:
        raise Failed(N_("The downloaded recording is empty."))
    expected = _number(said, "duration")
    # Count decoded audio rather than trusting the container length or timestamp gaps.
    check = [
        *("ffmpeg", "-v", "quiet", "-xerror", "-protocol_whitelist", "file"),
        *("-i", f"file:{found}"),
        *("-map", "0:a:0", "-af", "asetpts=N/SR/TB", "-f", "null", "-"),
        *("-progress", "pipe:1"),
    ]
    status, progress = _run(check, report, stop, deadline, still_needed)
    decoded = _number(progress, "out_time_us")
    if status or not decoded:
        raise Failed(N_("The downloaded recording couldn't be read."))
    # Allow for YouTube rounding to whole seconds and for codec padding.
    if expected and decoded / 1_000_000 + 2 < expected:
        raise Failed(N_("The downloaded recording is incomplete."))
    return found


def _number(lines: list[str], key: str) -> float | None:
    """Read the final numeric value from yt-dlp or ffmpeg's progress report."""
    for line in reversed(lines):
        name, _equals, value = line.partition("=")
        if name == key and re.fullmatch(r"\d+(\.\d+)?", value):
            return float(value)
    return None


def _run(
    command: list[str],
    report: Path,
    stop: Event,
    deadline: float,
    still_needed: Callable[[], bool] | None,
) -> tuple[int, list[str]]:
    if still_needed and not still_needed():
        raise Obsolete
    with report.open("w+b") as errors:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=errors,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            while process.poll() is None:
                if stop.wait(0.5):
                    raise Stopped
                if still_needed and not still_needed():
                    raise Obsolete
                if time.monotonic() > deadline:
                    raise Offline(N_("The download took too long."))
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)  # with what it started
                process.wait()
        errors.seek(0)
        # Not splitlines(): some errors contain a carriage return.
        return process.returncode, errors.read().decode(errors="replace").split("\n")


def _temporary(said: list[str]) -> bool:
    """Return whether yt-dlp failed because of an outage, not because of the video."""
    errors = [line for line in said if line.startswith("ERROR:")]
    if any(NO_ANSWER in line for line in errors):
        errors = said
    for line in errors:
        status = re.search(r"HTTP Error (\d{3})", line)
        if status:
            if int(status[1]) >= 500 or status[1] in ("408", "429"):
                return True
        elif NETWORK.search(line):
            return True
    return False


def _reason(said: Iterable[str]) -> str:
    """Return the first error yt-dlp printed, without its technical parts."""
    errors = [line for line in said if line.startswith("ERROR:")]
    if not errors:
        return ""
    text = re.sub(r"^ERROR:\s*(\[[^]]*\] *)?([\w-]{11}: )?", "", errors[0])
    text = re.split(r"; please report|\. +Use --|\(caused by", text)[0].strip()
    return text[:200]
