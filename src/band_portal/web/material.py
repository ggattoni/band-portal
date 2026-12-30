"""Adding, opening and changing a song's files."""

import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, BinaryIO, NamedTuple

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.concurrency import contextmanager_in_threadpool, run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.requests import ClientDisconnect
from starlette.responses import Response

from band_portal import material, songs, youtube
from band_portal.accounts import CurrentMember
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _
from band_portal.material import Kind, NewFile
from band_portal.web.dependencies import Db, RowId, Session, Settings, Wake, sent
from band_portal.web.responses import attachment, member_page, see
from band_portal.web.songs import PartForm, song_page

router = APIRouter()
RECHECK = 60  # seconds between checks that who is uploading is still signed in
Replacement = Annotated[int | None, Query(ge=1, le=2**63 - 1)]


class LinkForm(NamedTuple):
    """A YouTube link that was refused."""

    link: str
    link_id: int


def add_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    song_id: int,
    error: PortalError | None = None,
    *,
    replaces: int | None = None,
    refused: LinkForm | None = None,
) -> Response:
    """Show the page for adding files, or for replacing one."""
    song = songs.find(db, song_id)
    old = material.find(db, replaces, song_id=song_id) if replaces else None
    if old and not old.can_change(session):
        raise PortalError(
            _("Only who added this file or an admin can replace it."), 403
        )
    context = {
        "song": song,
        "old": old,
        "reference": old
        if old and old.kind == "reference"
        else material.reference(db, song_id),
        "link": youtube.find(db, song_id),
        "refused": refused,
        "instruments": material.instruments(db),
        "words": material.instrument_words(db),
        "max_file": request.app.state.config.max_file,
        "youtube_on": request.app.state.config.youtube,
    }
    return member_page(request, db, session, "add_files.html", context, error)


@router.get("/songs/{song_id}/add")
def add_files(
    request: Request,
    db: Db,
    session: Session,
    song_id: RowId,
    replaces: Replacement = None,
) -> Response:
    return add_page(request, db, session, song_id, replaces=replaces)


@contextmanager
def _writer(part: Path) -> Generator[BinaryIO]:
    with part.open("xb") as file:
        yield file


@router.post("/uploads/{song_id}")
async def upload(
    request: Request,
    db: Db,
    config: Settings,
    session: Session,
    song_id: RowId,
    name: str,
    kind: Kind,
    instrument: str = "",
    label: str = "",
    replaces: Replacement = None,
    version: int | None = None,
    upload_id: Annotated[str | None, Query(pattern="^[0-9a-f]{32}$")] = None,
) -> Response:
    """Receive one file as the whole body, once the member is known to be allowed.

    A normal form would be read completely before the sign-in is checked.
    """
    size = int(request.headers["content-length"])  # checked for every request
    if not size:
        raise PortalError(_("This file is empty."))
    new = NewFile(name, kind, instrument, label, replaces, version, upload_id)
    checked = await run_in_threadpool(material.check, db, session, song_id, new, size)
    if isinstance(checked, int):
        return JSONResponse({"id": str(checked)})
    try:
        async with contextmanager_in_threadpool(
            material.upload_part(config.files, size)
        ) as part:
            async with contextmanager_in_threadpool(_writer(part)) as file:
                checked_at = time.monotonic()
                async for chunk in request.stream():
                    if time.monotonic() - checked_at > RECHECK:
                        # A blocked member must not hold on to disk space.
                        await run_in_threadpool(material.check_sender, db, session)
                        checked_at = time.monotonic()
                    await run_in_threadpool(file.write, chunk)
            file_id = await run_in_threadpool(
                material.add, db, session, song_id, checked, part
            )
    except ClientDisconnect as error:
        raise PortalError(_("The upload was interrupted.")) from error
    return JSONResponse({"id": str(file_id)})


@router.get("/files/{file_id}")
def open_file(
    db: Db, config: Settings, _session: Session, file_id: RowId, download: bool = False
) -> Response:
    file = material.find(db, file_id)
    path = config.files / file.stored
    if not path.is_file():
        raise PortalError(
            _("This file is missing on the server. Tell your admin."), 404
        )
    inline = file.media_type and not download
    return FileResponse(
        path,
        media_type=file.media_type or "application/octet-stream",
        filename=file.name,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.get("/songs/{song_id}/stems.zip")
def download_stems(
    db: Db, config: Settings, _session: Session, song_id: RowId
) -> Response:
    song = songs.find(db, song_id)
    stems = [file for file in material.list_files(db, song_id) if file.kind == "stem"]
    if not stems:
        raise PortalError(_("This song has no stems yet."), 404)
    if any(not (config.files / file.stored).is_file() for file in stems):
        raise PortalError(_("A stem is missing on the server. Tell your admin."), 404)
    return StreamingResponse(
        material.zip_stems(stems, config.files),
        media_type="application/zip",
        headers={
            "Content-Disposition": attachment(
                material.clean_name(f"{material.archive_name(song.title)} stems.zip")
            )
        },
    )


@router.post("/files/{file_id}/edit")
def edit_file(
    request: Request,
    db: Db,
    session: Session,
    file_id: RowId,
    version: Annotated[int, Form()],
    instrument: Annotated[str, Depends(sent("instrument"))],
    label: Annotated[str, Depends(sent("label"))],
) -> Response:
    song_id = material.find(db, file_id).song_id
    try:
        material.edit(db, session, file_id, instrument, label, version)
    except PortalError as error:
        if error.status == 409:  # they now see the newer text, so may replace it
            version = material.find(db, file_id).version
        form = PartForm(file_id, instrument, label, version)
        return song_page(request, db, session, song_id, error, part=form)
    return see(f"/songs/{song_id}?done=file")


@router.post("/files/{file_id}/delete")
def delete_file(db: Db, session: Session, wake: Wake, file_id: RowId) -> Response:
    file = material.delete(db, session, file_id)
    wake()  # a saved link may now be needed
    return see(f"/songs/{file.song_id}?done=trash")


@router.post("/files/{file_id}/restore")
def restore_file(
    request: Request, db: Db, session: Session, file_id: RowId, config: Settings
) -> Response:
    song_id = material.find(db, file_id, deleted=True).song_id
    try:
        material.restore(db, session, file_id, config.files)
    except PortalError as error:
        return song_page(request, db, session, song_id, error)
    return see(f"/songs/{song_id}?done=restored")


@router.post("/songs/{song_id}/youtube")
def save_link(
    request: Request,
    db: Db,
    session: Session,
    wake: Wake,
    config: Settings,
    song_id: RowId,
    link_id: Annotated[int, Form(ge=0)],
    link: Annotated[str, Form()] = "",
) -> Response:
    try:
        youtube.save(db, session, song_id, link, link_id, config.files)
    except PortalError as error:
        if error.status == 409:
            return song_page(request, db, session, song_id, error)
        form = LinkForm(link, link_id)
        return add_page(request, db, session, song_id, error, refused=form)
    wake()
    return see(f"/songs/{song_id}?done=link")


@router.post("/songs/{song_id}/youtube/remove")
def remove_link(
    db: Db, session: Session, song_id: RowId, link_id: Annotated[int, Form(gt=0)]
) -> Response:
    youtube.remove(db, session, song_id, link_id)
    return see(f"/songs/{song_id}?done=unlinked")
