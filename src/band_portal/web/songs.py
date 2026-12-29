"""Home, and everything about songs."""

import sqlite3
from typing import Annotated, NamedTuple

from fastapi import APIRouter, Depends, Form, Request
from starlette.responses import Response

from band_portal import accounts, songs
from band_portal.accounts import CurrentMember
from band_portal.errors import PortalError
from band_portal.songs import Choice, SimilarSongsError, Song, Stage
from band_portal.web.dependencies import Db, RowId, Session, sent
from band_portal.web.responses import member_page, see

router = APIRouter()


class DetailsForm(NamedTuple):
    """What the form for a song's title and artist holds."""

    title: str = ""
    artist: str = ""
    stage: Stage = "proposed"
    version: int = 0  # of the details it may replace


class RefusedNote(NamedTuple):
    """The text of a note that couldn't be saved."""

    note: str
    is_shared: bool
    version: int = 0  # of the shared note it may replace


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
    context = {"form": form, "similar": similar_songs(error)}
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
) -> Response:
    """Show a song, with what a refused form held put back."""
    song = songs.find(db, song_id)
    context = {
        "song": song,
        "votes": songs.votes(db, song_id, session.id),
        "moves": songs.list_moves(db, song_id),
        "personal_note": songs.personal_note(db, song_id, session.id),
        "details": details,
        "refused": refused,
        "similar": similar_songs(error),
    }
    return member_page(request, db, session, "song.html", context, error)


@router.get("/")
def home(request: Request, db: Db, session: Session) -> Response:
    proposals = songs.to_vote(db, session.id)
    context = {
        "plays": accounts.instruments(db, session.id),
        "to_learn": songs.list_songs(db, "rehearsing"),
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
    title: Annotated[str, Form()] = "",
    artist: Annotated[str, Form()] = "",
    stage: Annotated[Stage, Form()] = "proposed",
    warned: Annotated[str, Form()] = "",
) -> Response:
    form = DetailsForm(title, artist, stage)
    try:
        song_id = songs.add(db, session, title, artist, stage, warned)
    except PortalError as error:
        return new_song_page(request, db, session, form, error)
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
