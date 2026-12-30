"""The band's name, logo and accent color."""

import sqlite3
from typing import Annotated, NamedTuple

from fastapi import APIRouter, Form, Path, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect
from starlette.responses import Response

from band_portal import band
from band_portal.accounts import CurrentMember
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _
from band_portal.web.dependencies import Admin, Db
from band_portal.web.responses import member_page, see

router = APIRouter()
FOREVER = {"Cache-Control": "public, max-age=31536000, immutable"}


class BandForm(NamedTuple):
    """What the form for the name and accent holds."""

    name: str
    accent: str
    version: int


def band_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    error: PortalError | None = None,
    *,
    form: BandForm | None = None,
) -> Response:
    """Show the band's settings, with what a refused form held put back."""
    now = band.find(db)
    context = {"form": form or BandForm(now.name, now.accent, now.version)}
    return member_page(request, db, session, "band.html", context, error)


@router.get("/band")
def settings(request: Request, db: Db, session: Admin) -> Response:
    return band_page(request, db, session)


@router.post("/band")
def save(
    request: Request,
    db: Db,
    session: Admin,
    version: Annotated[int, Form()],
    accent: Annotated[str, Form()],
    name: Annotated[str, Form()] = "",
) -> Response:
    try:
        band.save(db, session, name, accent, version)
    except PortalError as error:
        if isinstance(error, band.BandConflict):
            version = error.version
        form = BandForm(name, accent, version)
        return band_page(request, db, session, error, form=form)
    return see("/band?done=band")


@router.post("/uploads/logo")
async def save_logo(
    request: Request, db: Db, session: Admin, expected: str
) -> Response:
    """Receive the picture as the whole body, like other uploads."""
    try:
        picture = await request.body()
    except ClientDisconnect as error:
        raise PortalError(_("The upload was interrupted.")) from error
    logo = await run_in_threadpool(band.save_logo, db, session, picture, expected)
    return JSONResponse({"logo": logo})


@router.post("/band/logo/remove")
def remove_logo(db: Db, session: Admin, expected: str) -> Response:
    band.save_logo(db, session, None, expected)
    return JSONResponse({"logo": None})


# The sign-in page needs these two, so they are public. Their addresses change
# with their content, so browsers can keep them.


@router.get("/logo/{logo}.png")
def logo(db: Db, logo: str) -> Response:
    return Response(band.picture(db, logo), media_type="image/png", headers=FOREVER)


@router.get("/accent/{color}.css")
def accent(color: Annotated[str, Path(pattern="^[0-9a-f]{6}$")]) -> Response:
    """Set the accent. The content policy doesn't allow styles inside pages."""
    css = f":root{{--color-accent:#{color}}}"
    return Response(css, media_type="text/css", headers=FOREVER)
