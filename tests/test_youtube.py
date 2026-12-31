"""YouTube links and their downloads. Nothing here uses the internet."""

import json
import os
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread, Timer

import pytest

from band_portal import material, youtube
from band_portal.errors import PortalError
from tests.conftest import Browser
from tests.test_material import names, reference_form, upload, wav

VIDEO = "dQw4w9WgXcQ"
LINK = f"https://www.youtube.com/watch?v={VIDEO}"
MB = 1024 * 1024


def revision(browser: Browser, song: int) -> str:
    page = browser.get(f"/songs/{song}").text
    current = re.search(r'name="link_id" value="(\d+)"', page)
    return current[1] if current else "0"


def save(browser: Browser, song: int, link: str = LINK):
    data = {"link": link, "link_id": revision(browser, song)}
    return browser.post(f"/songs/{song}/youtube", data=data)


def remove(browser: Browser, song: int):
    data = {"link_id": revision(browser, song)}
    return browser.post(f"/songs/{song}/youtube/remove", data=data)


def test_link_length(member, song):
    link = (LINK + "&t=").ljust(youtube.MAX_LINK, "1")
    assert save(member, song, link).status_code == 303
    assert save(member, song, link + "1").status_code == 400


@pytest.mark.parametrize("running", [True, False])
def test_restore_cancels_pending_download(member, song, db, run, running):
    save(member, song)
    assert run()
    track = material.reference(db, song)
    assert track
    member.post(f"/files/{track.id}/delete")
    newer = "https://youtu.be/aaaaaaaaaaa"
    save(member, song, newer)

    def restore():
        assert member.post(f"/files/{track.id}/restore").status_code == 303

    if running:
        assert run(meanwhile=restore)
    else:
        restore()
    assert not run()
    assert material.reference(db, song) == track
    page = member.get(f"/songs/{song}").text
    assert LINK in page and "Download again" in page
    save(member, song, newer)
    assert run()


@pytest.mark.parametrize("failed", [False, True])
def test_restore_invalidates_old_link_form(member, song, db, run, failed):
    save(member, song)
    assert run()
    first = material.reference(db, song)
    assert first
    member.post(f"/files/{first.id}/delete")
    newer = "https://youtu.be/aaaaaaaaaaa"
    save(member, song, newer)
    assert run(youtube.Failed("Gone") if failed else None)
    if not failed:
        second = material.reference(db, song)
        assert second
        member.post(f"/files/{second.id}/delete")
    stale = {"link_id": revision(member, song), "link": newer}
    assert member.post(f"/files/{first.id}/restore").status_code == 303
    assert member.post(f"/songs/{song}/youtube", data=stale).status_code == 409
    assert not run()
    assert material.reference(db, song) == first


def test_resaving_completed_link_under_upload(member, song, run):
    save(member, song)
    assert run()
    before = revision(member, song)
    reply = upload(member, song, "Mix.wav", "reference", wav())
    assert reply.status_code == 200
    assert save(member, song).status_code == 303
    assert revision(member, song) == before
    member.post(f"/files/{reply.json()['id']}/delete")
    assert not run()


def test_broken_job_yields_to_next_song(member, song, db, run):
    save(member, song)
    member.post("/songs/new", data={"title": "Another", "link": LINK})
    db.execute(
        "CREATE TRIGGER broken BEFORE INSERT ON files WHEN NEW.song_id = 1"
        " BEGIN SELECT RAISE(ABORT, 'cannot insert'); END"
    )
    assert run()
    assert run()
    assert material.reference(db, 2)
    assert not run()


@pytest.mark.parametrize("change", ["remove", "replace", "upload"])
def test_obsolete_process_stops(member, song, config, db, monkeypatch, change):
    save(member, song)
    monkeypatch.setattr(youtube, "LIMITED", "import time; time.sleep(5)")

    class ChangeDuringWait(Event):
        changed = False

        def wait(self, timeout=None):
            if not self.changed:
                self.changed = True
                if change == "remove":
                    assert remove(member, song).status_code == 303
                elif change == "replace":
                    assert save(member, song, "youtu.be/aaaaaaaaaaa").status_code == 303
                else:
                    assert reference_form(member, song)("Mix.wav").status_code == 200
            return super().wait(timeout)

    started = time.monotonic()
    assert youtube.download_next(db, config.files, MB, ChangeDuringWait())
    assert time.monotonic() - started < 3
    assert not list(config.files.glob("*.part"))
    if change != "remove":
        link = youtube.find(db, song)
        assert link and link.state == "waiting" and link.tries == 0


def test_missing_recording_can_be_downloaded(member, song, config, db, run):
    save(member, song)
    assert run()
    track = material.reference(db, song)
    assert track
    (config.files / track.stored).unlink()
    assert "Download again" in member.get(f"/songs/{song}").text
    save(member, song)
    assert run()
    new = material.reference(db, song)
    assert new and (config.files / new.stored).is_file()


def test_stale_link_changes(member, song, db):
    save(member, song)
    stale = {"link": LINK, "link_id": revision(member, song)}
    newer = "https://youtu.be/aaaaaaaaaaa"
    save(member, song, newer)
    for suffix in ("", "/remove"):
        reply = member.post(f"/songs/{song}/youtube{suffix}", data=stale)
        assert reply.status_code == 409
        current = youtube.find(db, song)
        assert current and current.video == "aaaaaaaaaaa"


def test_failed_link_rolls_back_proposal(member, db):
    db.execute(
        "CREATE TRIGGER reject BEFORE INSERT ON youtube BEGIN "
        "SELECT RAISE(ABORT, 'cannot save link'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="cannot save link"):
        member.post("/songs/new", data={"title": "Slow Tide", "link": LINK})
    assert db.execute("SELECT * FROM songs").fetchone() is None
    assert db.execute("SELECT * FROM votes").fetchone() is None


@pytest.fixture
def run(db, config, monkeypatch):
    """Run the next download, with an answer in place of YouTube's."""

    def run(answer: Exception | None = None, meanwhile=lambda: None) -> bool:
        def fetch(video: str, work: Path, *_) -> Path:
            meanwhile()
            if answer:
                raise answer
            found = work / f"Video {video}.m4a"
            found.write_bytes(wav())
            return found

        monkeypatch.setattr(youtube, "fetch", fetch)
        active = set(config.files.glob("*.part"))
        done = youtube.download_next(db, config.files, MB, Event())
        assert set(config.files.glob("*.part")) == active
        return done

    return run


@pytest.mark.parametrize(
    "link",
    [
        LINK,
        f"  {LINK}&list=PL123&t=42s ",
        f"youtu.be/{VIDEO}?si=abc",
        f"http://m.youtube.com/watch?app=desktop&v={VIDEO}",
        f"https://music.youtube.com/watch?v={VIDEO}",
        f"https://www.youtube.com/shorts/{VIDEO}",
        f"https://www.youtube.com/live/{VIDEO}?feature=share",
    ],
)
def test_links_to_a_video(link) -> None:
    assert youtube.video_in(link) == VIDEO


@pytest.mark.parametrize(
    "link",
    [
        "",
        "--exec=reboot",
        f"https://youtube.com.example.com/watch?v={VIDEO}",
        f"https://example.com/watch?v={VIDEO}",
        f"https://youtube.com@example.com/watch?v={VIDEO}",
        f"file://youtube.com/watch?v={VIDEO}",
        "https://www.youtube.com/playlist?list=PL123",
        "https://www.youtube.com/watch?v=--exec",
        f"https://www.youtube.com/watch?v={VIDEO}x",
        "https://[broken",
        "http://169.254.169.254/latest",
    ],
)
def test_other_links_are_refused(link) -> None:
    with pytest.raises(PortalError):
        youtube.video_in(link)


def test_a_link_becomes_the_reference_track(member, db, song, run) -> None:
    refused = save(member, song, "https://example.com/x")
    assert refused.status_code == 400
    assert 'value="https://example.com/x"' in refused.text
    assert not run()
    assert save(member, song).status_code == 303
    assert "Downloading in the background" in member.get(f"/songs/{song}").text
    assert run()
    assert not run()
    track = material.reference(db, song)
    assert track
    assert (track.name, track.video) == (f"Video {VIDEO}.m4a", VIDEO)
    assert track.seconds == 1
    page = member.get(f"/songs/{song}").text
    assert "Downloading" not in page
    assert "From YouTube" in page


@pytest.mark.parametrize("failure", ["update", "commit"])
def test_failed_download_transaction_leaves_no_file(
    member, db, config, song, run, failure
) -> None:
    save(member, song)

    def authorize(action, arg, *_):
        if (
            failure == "commit"
            and action == sqlite3.SQLITE_TRANSACTION
            and arg == "COMMIT"
        ):
            return sqlite3.SQLITE_DENY
        if failure == "update" and action == sqlite3.SQLITE_UPDATE and arg == "youtube":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    db.set_authorizer(authorize)
    if failure == "update":  # Even scheduling the retry is blocked.
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            run()
    else:
        assert run()
        assert not run()  # Commit failed, but the retry was scheduled.
    db.set_authorizer(None)
    assert not list(config.files.iterdir())
    assert not db.in_transaction
    assert material.reference(db, song) is None
    db.execute("UPDATE youtube SET next_at = 0")
    assert material.reference(db, song) is None
    assert run()


def test_download_preparation_does_not_lock_writers(member, db, song, run, monkeypatch):
    save(member, song)
    length, sync = material._length, os.fsync
    locked = []

    def measure(path):
        locked.append(db.in_transaction)
        return length(path)

    def flush(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            locked.append(db.in_transaction)
        sync(fd)

    monkeypatch.setattr(material, "_length", measure)
    monkeypatch.setattr(os, "fsync", flush)
    assert run()
    assert locked == [False, False]


def test_a_link_can_come_with_the_proposal(member, db) -> None:
    form = {"title": "Slow Tide", "link": "nonsense"}
    refused = member.post("/songs/new", data=form)
    assert refused.status_code == 400
    assert 'value="nonsense"' in refused.text
    assert member.post("/songs/new", data={**form, "link": LINK}).status_code == 303
    assert db.execute("SELECT count(*) FROM songs").fetchone()[0] == 1
    link = youtube.find(db, 1)
    assert link
    assert link.url == LINK


def test_no_connection_is_tried_again(member, db, song, run) -> None:
    save(member, song)
    for tries in range(1, 9):
        assert run(youtube.Offline("YouTube can't be reached."))
        assert not run()  # not yet
        pause = db.execute("SELECT next_at FROM youtube").fetchone()[0] - time.time()
        assert pause <= min(60 * 2 ** (tries - 1), 60 * 60)
        db.execute("UPDATE youtube SET next_at = 0")
    assert "can&#39;t be reached. Trying again" in member.get(f"/songs/{song}").text
    assert run()
    assert material.reference(db, song)


def test_a_download_that_takes_too_long_is_tried_again(member, db, song, run) -> None:
    save(member, song)
    assert run(youtube.Offline("The download took too long."))
    page = member.get(f"/songs/{song}").text
    assert "took too long. Trying again later" in page
    db.execute("UPDATE youtube SET next_at = 0")
    assert run()
    assert material.reference(db, song)


@pytest.mark.parametrize(
    ("output", "shown"),
    [
        (["ERROR: Download"], "Download"),
        (["ERROR: The download failed."], "The download failed."),
        ([], "Il download non è riuscito."),
    ],
)
def test_only_portal_errors_are_translated(
    member, song, db, config, monkeypatch, output, shown
) -> None:
    save(member, song)
    monkeypatch.setattr(youtube, "_run", lambda *_: (1, output))
    assert youtube.download_next(db, config.files, MB, Event())
    page = member.get(f"/songs/{song}", headers={"accept-language": "it"})
    assert f"Motivo: {shown}" in page.text


def test_an_unavailable_video_stops_with_the_reason(
    member, other, db, song, run
) -> None:
    save(member, song)
    assert run(youtube.Failed("Video unavailable"))
    db.execute("UPDATE youtube SET next_at = 0")
    assert not run()
    assert "Video unavailable" in member.get(f"/songs/{song}").text
    # Anyone can fix it.
    assert save(other, song).status_code == 303
    assert run()
    assert material.reference(db, song)


def test_an_uploaded_recording_always_wins(member, other, db, song, run) -> None:
    def add(name: str, browser: Browser = member) -> None:
        assert reference_form(browser, song)(name).status_code == 200

    # Uploaded while the download runs.
    save(member, song)
    assert run(meanwhile=lambda: add("Ours.wav"))
    assert names(db, song) == ["Ours.wav"]
    assert names(db, song, deleted=True) == []
    # Uploaded before: the link waits until the recording is gone.
    assert not run()
    assert "is used instead" in member.get(f"/songs/{song}").text
    track = material.reference(db, song)
    assert track
    member.post(f"/files/{track.id}/delete")
    assert run()
    # Uploaded after, by someone else: the download goes to the trash.
    add("Theirs.wav", other)
    assert names(db, song) == ["Theirs.wav"]
    assert f"Video {VIDEO}.m4a" in names(db, song, deleted=True)
    assert not run()


def test_download_finishing_during_upload_still_yields_to_it(
    member, db, song, run, monkeypatch
) -> None:
    save(member, song)
    add_file = material.add

    def finish_download(*args):
        assert run()
        return add_file(*args)

    monkeypatch.setattr(material, "add", finish_download)
    assert upload(member, song, "Ours.wav", "reference", wav()).status_code == 200
    assert names(db, song) == ["Ours.wav"]
    assert names(db, song, deleted=True) == [f"Video {VIDEO}.m4a"]


def test_a_link_changed_during_the_download(member, db, song, run) -> None:
    save(member, song)
    newer = "https://youtu.be/aaaaaaaaaaa"
    assert run(meanwhile=lambda: save(member, song, newer))
    assert material.reference(db, song) is None
    assert run()
    assert names(db, song) == ["Video aaaaaaaaaaa.m4a"]
    save(member, song)
    assert run()
    assert names(db, song) == [f"Video {VIDEO}.m4a"]
    save(member, song)
    assert not run()  # the same link again changes nothing
    save(member, song, newer)
    assert run(meanwhile=lambda: remove(member, song))
    assert youtube.find(db, song) is None
    assert names(db, song) == [f"Video {VIDEO}.m4a"]


def test_a_link_added_again_belongs_to_who_added_it(
    member, other, db, song, run
) -> None:
    def swap() -> None:
        assert remove(member, song).status_code == 303
        assert save(other, song).status_code == 303

    save(member, song)
    assert run(meanwhile=swap)
    assert material.reference(db, song) is None  # the first download is stale
    save(other, song)
    assert run(youtube.Failed("Gone"), meanwhile=lambda: None)
    save(member, song)
    # Nor may a stale failure count against the new link.
    assert run(youtube.Failed("Stale"), meanwhile=swap)
    link = youtube.find(db, song)
    assert link
    assert (link.state, link.added_by) == ("waiting", "luca")
    assert run()
    track = material.reference(db, song)
    assert track
    assert track.added_by == "luca"


def test_a_full_disk_is_tried_again(member, db, song, run, monkeypatch) -> None:
    save(member, song)
    with monkeypatch.context() as patch:
        patch.setattr(material, "SPARE_SPACE", 2**70)
        assert run()
    link = youtube.find(db, song)
    assert link
    assert link.state == "waiting"
    assert "almost full" in link.message


def test_a_deleted_download_can_be_fetched_again(member, db, song, run) -> None:
    save(member, song)
    run()
    track = material.reference(db, song)
    assert track
    member.post(f"/files/{track.id}/delete")
    assert not run()  # deleting it doesn't bring it back
    page = member.get(f"/songs/{song}").text
    assert "Download again" in page and "no recording" in page
    save(member, song)
    assert run()
    assert material.reference(db, song)


def test_a_restored_download_of_another_video_is_replaced(
    member, db, song, run
) -> None:
    newer = "https://youtu.be/aaaaaaaaaaa"
    save(member, song)
    assert run()
    save(member, song, newer)
    assert run()
    [first] = material.list_files(db, song, deleted=True)
    second = material.reference(db, song)
    assert second
    member.post(f"/files/{second.id}/delete")
    member.post(f"/files/{first.id}/restore")
    assert names(db, song) == [f"Video {VIDEO}.m4a"]
    page = member.get(f"/songs/{song}").text
    assert "different video" in page and "Download again" in page
    save(member, song, newer)
    assert run()
    assert names(db, song) == ["Video aaaaaaaaaaa.m4a"]
    save(member, song, newer)
    assert not run()


def test_links_belong_to_who_added_them(member, other, admin, db, song) -> None:
    save(member, song)
    assert save(other, song, "https://youtu.be/aaaaaaaaaaa").status_code == 403
    data = {"link_id": revision(member, song)}
    assert other.post(f"/songs/{song}/youtube/remove", data=data).status_code == 403
    assert remove(admin, song).status_code == 303
    assert youtube.find(db, song) is None


# Running the downloader


@pytest.fixture(autouse=True)
def no_probe(monkeypatch):
    monkeypatch.setattr(socket, "create_connection", lambda *_: pytest.fail("probe"))


# FFmpeg 6 reports zero decoded time for a one-second WAV at 1 kHz.
RECORDING = wav(rate=44_100)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """Put a shell script in place of yt-dlp."""
    work = tmp_path / "work"
    work.mkdir()

    (tmp_path / "recording").write_bytes(RECORDING)

    def fake(script: str, *, stop: Event | None = None) -> Path:
        program = tmp_path / "python"
        program.write_text(f'#!/bin/sh\ncd "{work}"\n{script}\n')
        program.chmod(0o700)
        monkeypatch.setattr(sys, "executable", str(program))
        return youtube.fetch(VIDEO, work, len(RECORDING), stop or Event())

    return fake


def test_empty_recording_is_refused(fake) -> None:
    with pytest.raises(youtube.Failed, match="empty"):
        fake("touch empty.m4a")


def test_exact_limit_recording(fake):
    assert fake("cp ../recording song.m4a").stat().st_size == len(RECORDING)
    with pytest.raises(youtube.Failed, match="larger"):
        fake("cp ../recording song.m4a; exit 1")


def test_unreadable_recording_is_refused(fake):
    with pytest.raises(youtube.Failed, match="read"):
        fake("echo nonsense > song.m4a")


def test_fetching(fake) -> None:
    found = fake('cp ../recording "A song.m4a"')
    assert found.name == "A song.m4a"
    found.unlink()
    unavailable = f"ERROR: [youtube] {VIDEO}: Video unavailable. It was removed"
    with pytest.raises(youtube.Failed, match=r"^Video unavailable. It was removed$"):
        fake(f'echo "{unavailable}" >&2; exit 1')
    with pytest.raises(youtube.Failed, match=r"^The download failed\.$"):
        fake("exit 1")
    with pytest.raises(youtube.Failed, match="larger"):
        fake("rm -f *.m4a")
    with pytest.raises(youtube.Failed, match="larger"):
        fake("cat ../recording ../recording > a.m4a")


GOT = "ERROR: \\r[download] Got error:"
API = "Unable to download API page:"


@pytest.mark.parametrize(
    ("said", "temporary"),
    [
        (f"{GOT} HTTP Error 503: Service Unavailable. Giving up", True),
        (f"{GOT} HTTP Error 429: Too Many Requests. Giving up", True),
        ("ERROR: [youtube] x: HTTP Error 503: Service Unavailable", True),
        ("ERROR: [youtube] x: HTTP Error 404: Not Found", False),
        (f"{GOT} Read timed out. Giving up\\nERROR: fragment 2 not found", True),
        ("ERROR: content too short (expected 9 bytes and served 3)", True),
        ("ERROR: Did not get any data blocks", True),
        ("ERROR: [youtube] x: [Errno 8] nodename nor servname provided", True),
        (f"ERROR: [youtube] x: {API} (caused by TransportError('timed out'))", True),
        (
            f"ERROR: [youtube] x: {API} HTTP Error 502: Bad (caused by <HTTPError>)",
            True,
        ),
        (
            f"WARNING: [youtube] {API} HTTP Error 503: No (caused by <HTTPError 503:"
            " No>)\\nERROR: [youtube] x: Failed to extract any player response",
            True,
        ),
        ("ERROR: [youtube] x: Failed to extract any player response", False),
        (f"{GOT} HTTP Error 403: Forbidden. Giving up", False),
        ("ERROR: [youtube] x: Bad data (caused by KeyError('x'))", False),
        (
            f"WARNING: [youtube] {API} (caused by TransportError('timed out'))"
            "\\nERROR: [youtube] x: Video unavailable",
            False,
        ),
    ],
)
def test_outages_are_told_from_other_failures(fake, said, temporary) -> None:
    with pytest.raises(youtube.Offline if temporary else youtube.Failed):
        fake(f"printf '%b\\n' \"{said}\" >&2; exit 1")


def test_a_running_download_can_be_stopped(fake, monkeypatch) -> None:
    stop = Event()
    Timer(0.2, stop.set).start()
    started = time.monotonic()
    with pytest.raises(youtube.Stopped):
        fake("sleep 30 & sleep 30", stop=stop)
    monkeypatch.setattr(youtube, "TIME_LIMIT", 0)
    with pytest.raises(youtube.Offline, match="too long"):
        fake("sleep 30")
    assert time.monotonic() - started < 10


MASTER = b"""#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="a",URI="audio.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=9,CODECS="avc1.4d401e,mp4a.40.2",AUDIO="a"
video.m3u8
"""


@pytest.fixture
def media(monkeypatch) -> Iterator[dict[str, bytes | int | None]]:
    """Point the real downloader at a media server on this computer.

    It gives these answers: data, an error, or None for data that never ends.
    """
    answers: dict[str, bytes | int | None] = {}

    class Media(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.strip("/")
            answer = answers.get(path, 404)
            if isinstance(answer, int):
                return self.send_error(answer)
            kind = {".m4a": "audio/mp4", ".mp4": "video/mp4"}.get(
                Path(path).suffix, "application/x-mpegurl"
            )
            self.send_response(200)
            self.send_header("Content-Type", kind)
            if answer is not None:
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)
                return None
            self.end_headers()  # no length, and it never ends
            try:
                while True:
                    self.wfile.write(bytes(64 * 1024))
            except OSError:
                return None

        do_HEAD = do_GET

        def log_message(self, format: str, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Media)
    server.daemon_threads = True
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        youtube,
        "video_url",
        lambda name: f"http://127.0.0.1:{server.server_port}/{name}",
    )
    yield answers
    server.shutdown()
    server.server_close()


@pytest.fixture
def recording(media, tmp_path, monkeypatch):
    """Let yt-dlp choose among local formats with YouTube-like metadata."""
    info = tmp_path / "info.json"
    monkeypatch.setattr(
        youtube,
        "LIMITED",
        f"import sys\nsys.argv[-2:] = ['--load-info-json', {str(info)!r}]\n"
        + youtube.LIMITED,
    )

    def fetch(*, combined=False, note=None, limit=MB, alternative=None, **metadata):
        name = "song.mp4" if combined else "song.m4a"
        path = tmp_path / name
        video = ["-f", "lavfi", "-i", "color=s=32x32:d=1", "-c:v", "mpeg4"]
        subprocess.run(
            [
                *("ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1"),
                *(video if combined else []),
                str(path),
            ],
            check=True,
        )
        media[name] = path.read_bytes()
        fmt = {
            "url": youtube.video_url(name),
            "vcodec": "mpeg4" if combined else "none",
            "acodec": "aac",
            "format_note": note,
        }
        formats = [fmt]
        if alternative:
            formats.append({"acodec": "aac", **alternative})
        data = {"id": VIDEO, "extractor": "youtube", "title": "Local"}
        info.write_text(json.dumps({**data, "formats": formats, **metadata}))
        work = tmp_path / "work"
        work.mkdir()
        return youtube.fetch(VIDEO, work, limit, Event())

    return fetch


@pytest.mark.parametrize(
    "metadata",
    [
        {"note": "medium, DAMAGED"},
        {"note": "medium (incomplete)"},
        {"note": "medium (Last 2 hours)"},
        {"live_status": "post_live"},
        {"duration": 120},
    ],
)
def test_partial_recordings_are_refused(recording, metadata):
    with pytest.raises(youtube.Failed):
        recording(**metadata)


@pytest.mark.parametrize("metadata", [{}, {"duration": 1.5}, {"combined": True}])
def test_complete_recordings_are_accepted(recording, metadata):
    found = recording(**metadata)
    assert found.name == "Local.m4a"
    assert material._length(found) == pytest.approx(1, abs=0.1)


def test_audio_only_precedes_combined(recording):
    combined = {"url": youtube.video_url("missing.mp4"), "vcodec": "mpeg4"}
    assert recording(alternative=combined).is_file()


def test_smaller_format_under_limit(recording):
    oversized = {
        "url": youtube.video_url("missing.m4a"),
        "vcodec": "none",
        "filesize": MB * 2,
        "preference": 10,
    }
    assert recording(alternative=oversized).is_file()


def test_combined_beats_damaged_audio(recording):
    damaged = {
        "url": youtube.video_url("missing.m4a"),
        "vcodec": "none",
        "format_note": "DAMAGED",
    }
    assert recording(combined=True, alternative=damaged).is_file()


def test_combined_recording_still_has_a_size_limit(recording):
    with pytest.raises(youtube.Failed, match="larger"):
        recording(combined=True, limit=4096)


def segments(count: int) -> bytes:
    lines = [f"#EXTINF:1,\n{number}.ts" for number in range(count)]
    start = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n"
    return (start + "\n".join(lines) + "\n#EXT-X-ENDLIST\n").encode()


def test_a_recording_with_a_missing_piece_is_refused(media, tmp_path) -> None:
    pieces = {"0.ts": b"a" * 99, "1.ts": 404, "2.ts": b"c" * 99}
    media.update({"song": MASTER, "audio.m3u8": segments(3), **pieces})
    with pytest.raises(youtube.Failed, match="404"):
        youtube.fetch("song", tmp_path, MB, Event())
    media["1.ts"] = 503
    with pytest.raises(youtube.Offline):
        youtube.fetch("song", tmp_path, MB, Event())


@pytest.mark.parametrize("name", ["song.m4a", "song"])
def test_a_download_of_unknown_size_stops_at_the_limit(media, tmp_path, name) -> None:
    pieces = {f"{number}.ts": bytes(600 * 1024) for number in range(20)}
    media.update({"song": MASTER, "audio.m3u8": segments(20), **pieces})
    media["song.m4a"] = None
    with pytest.raises(youtube.Failed, match="larger than this server allows"):
        youtube.fetch(name, tmp_path, MB, Event())
    assert sum(path.stat().st_size for path in tmp_path.iterdir()) <= 2 * MB


def test_the_real_downloader_accepts_the_options(tmp_path, monkeypatch) -> None:
    """Options change between versions. A video id that can't exist needs no network."""
    monkeypatch.setattr(youtube, "video_url", lambda _: "nonsense:")
    with pytest.raises(youtube.Failed, match="nonsense"):
        youtube.fetch(VIDEO, tmp_path, MB, Event())
