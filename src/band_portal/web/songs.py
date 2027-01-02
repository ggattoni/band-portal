"""Home, and everything about songs."""

import sqlite3
from typing import Annotated, NamedTuple

from fastapi import APIRouter, Depends, Form, Request
from starlette.responses import Response

from band_portal import accounts, gigs, material, setlists, songs, youtube
from band_portal.accounts import CurrentMember
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.songs import Choice, SimilarSongsError, Song, Stage
from band_portal.web.dependencies import Db, RowId, Session, Wake, sent
from band_portal.web.responses import member_page, see

router = APIRouter()
RECENT = 5  # files shown on the home screen


class DetailsForm(NamedTuple):
    """What the form for a song's title and artist holds."""

    title: str = ""
    artist: str = ""
    stage: Stage = "proposed"
    version: int = 0  # of the details it may replace
    link: str = ""


class RefusedNote(NamedTuple):
    """The text of a note that couldn't be saved."""

    note: str
    is_shared: bool
    version: int = 0  # of the shared note it may replace


class PartForm(NamedTuple):
    """What a stem or sheet is for, when the change was refused."""

    file_id: int
    instrument: str
    label: str
    version: int


def similar_songs(error: PortalError | None) -> list[Song]:
    """Return the songs to show if a title was refused because others have it."""
    return error.similar if isinstance(error, SimilarSongsError) else []


def new_song_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    form: DetailsForm,
    error: PortalError | None = None,
) -> Response:
    """Show the form for a new song, and the songs it might repeat."""
    context = {
        "form": form,
        "similar": similar_songs(error),
    }
    return member_page(request, db, session, "new_song.html", context, error)


def song_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    song_id: int,
    error: PortalError | None = None,
    *,
    details: DetailsForm | None = None,
    refused: RefusedNote | None = None,
    part: PartForm | None = None,
) -> Response:
    """Show a song, with what a refused form held put back."""
    song = songs.find(db, song_id)
    files = material.list_files(db, song_id)
    plays = {name.casefold() for name in accounts.instruments(db, session.id)}
    own = []
    others: dict[material.Kind, list[material.File]] = {
        kind: [] for kind in material.KINDS
    }
    for file in files:
        if file.instrument.casefold() in plays:
            own.append(file)
        else:
            others[file.kind].append(file)
    reference = next(iter(others["reference"]), None)
    missing_download = bool(
        reference
        and reference.video
        and not (request.app.state.config.files / reference.stored).is_file()
    )
    context = {
        "song": song,
        "votes": songs.votes(db, song_id, session.id),
        "moves": songs.list_moves(db, song_id),
        "personal_note": songs.personal_note(db, song_id, session.id),
        "details": details,
        "refused": refused,
        "similar": similar_songs(error),
        "reference": reference,
        "missing_download": missing_download,
        "link": youtube.find(db, song_id),
        "youtube_on": request.app.state.config.youtube,
        "own": own,
        "others": others,
        "stem_count": sum(file.kind == "stem" for file in files),
        "odd_lengths": material.odd_lengths(files),
        "trash": material.list_files(db, song_id, deleted=True),
        "part": part,
        "instruments": material.instruments(db),
        "setlists_with_it": setlists.containing(db, song_id),
    }
    return member_page(request, db, session, "song.html", context, error)


@router.get("/")
def home(request: Request, db: Db, session: Session) -> Response:
    proposals = songs.to_vote(db, session.id)
    plays = accounts.instruments(db, session.id)
    parts = material.rehearsal_parts(db, plays)
    to_learn = [
        (song, parts.get(song.id, [])) for song in songs.list_songs(db, "rehearsing")
    ]
    with transaction(db, read_only=True):
        next_gig = gigs.next_gig(db)
        to_play = (
            setlists.entries(db, next_gig.shown_id)
            if next_gig and next_gig.shown_id
            else []
        )
    context = {
        "next_gig": next_gig,
        "not_ready": setlists.not_ready(to_play),
        "plays": plays,
        "to_learn": to_learn,
        "recent": material.recent(db, RECENT),
        "proposals": [(s, songs.votes(db, s.id, session.id)) for s in proposals],
    }
    return member_page(request, db, session, "home.html", context)


@router.get("/songs")
def list_songs(
    request: Request, db: Db, session: Session, stage: Stage = "proposed"
) -> Response:
    context = {
        "stage": stage,
        "counts": songs.count_stages(db),
        "shown": songs.list_songs(db, stage),
        "to_vote": {song.id for song in songs.to_vote(db, session.id)},
    }
    return member_page(request, db, session, "songs.html", context)


@router.get("/songs/new")
def new_song(
    request: Request, db: Db, session: Session, stage: Stage = "proposed"
) -> Response:
    return new_song_page(request, db, session, DetailsForm(stage=stage))


@router.post("/songs/new")
def add_song(
    request: Request,
    db: Db,
    session: Session,
    wake: Wake,
    title: Annotated[str, Form()] = "",
    artist: Annotated[str, Form()] = "",
    stage: Annotated[Stage, Form()] = "proposed",
    warned: Annotated[str, Form()] = "",
    link: Annotated[str, Form()] = "",
) -> Response:
    form = DetailsForm(title, artist, stage, link=link)
    try:
        video = youtube.video_in(link) if link.strip() else None
        song_id = songs.add(db, session, title, artist, stage, warned, video=video)
    except PortalError as error:
        return new_song_page(request, db, session, form, error)
    if video:
        wake()
    return see(f"/songs/{song_id}?done=added")


@router.get("/songs/{song_id}")
def song(request: Request, db: Db, session: Session, song_id: RowId) -> Response:
    return song_page(request, db, session, song_id)


@router.post("/songs/{song_id}/details")
def edit_details(
    request: Request,
    db: Db,
    session: Session,
    song_id: RowId,
    version: Annotated[int, Form()],
    title: Annotated[str, Depends(sent("title"))],
    artist: Annotated[str, Depends(sent("artist"))],
    warned: Annotated[str, Form()] = "",
) -> Response:
    try:
        songs.edit(db, song_id, title, artist, version, warned)
    except PortalError as error:
        if error.status == 409 and not similar_songs(error):
            # They now see the newer details, so may replace them.
            version = songs.find(db, song_id).details_version
        form = DetailsForm(title, artist, version=version)
        return song_page(request, db, session, song_id, error, details=form)
    return see(f"/songs/{song_id}?done=details")


@router.post("/songs/{song_id}/move")
def move(
    db: Db, session: Session, song_id: RowId, stage: Annotated[Stage, Form()]
) -> Response:
    songs.move(db, session, song_id, stage)
    return see(f"/songs/{song_id}?done=moved")


@router.post("/songs/{song_id}/vote")
def vote(
    request: Request,
    db: Db,
    session: Session,
    song_id: RowId,
    choice: Annotated[Choice, Form()],
    from_home: Annotated[bool, Form()] = False,
) -> Response:
    try:
        songs.vote(db, session, song_id, choice)
    except PortalError as error:
        return song_page(request, db, session, song_id, error)
    return see("/?done=voted" if from_home else f"/songs/{song_id}?done=voted")


@router.post("/songs/{song_id}/shared-note")
def save_shared_note(
    request: Request,
    db: Db,
    session: Session,
    song_id: RowId,
    version: Annotated[int, Form()],
    note: Annotated[str, Depends(sent("note"))],
) -> Response:
    try:
        songs.save_shared_note(db, session, song_id, note, version)
    except PortalError as error:
        if error.status == 409:  # they now see the newer note, so may replace it
            version = songs.find(db, song_id).note_version
        refused = RefusedNote(note, is_shared=True, version=version)
        return song_page(request, db, session, song_id, error, refused=refused)
    return see(f"/songs/{song_id}?done=note")


@router.post("/songs/{song_id}/personal-note")
def save_personal_note(
    request: Request,
    db: Db,
    session: Session,
    song_id: RowId,
    note: Annotated[str, Depends(sent("note"))],
) -> Response:
    try:
        songs.save_personal_note(db, session, song_id, note)
    except PortalError as error:
        refused = RefusedNote(note, is_shared=False)
        return song_page(request, db, session, song_id, error, refused=refused)
    return see(f"/songs/{song_id}?done=note")
