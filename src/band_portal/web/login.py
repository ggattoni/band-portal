"""Pages that work without being signed in."""

from typing import Annotated, Any

from fastapi import APIRouter, Body, Form, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from band_portal import accounts, band, passkeys
from band_portal.errors import PortalError
from band_portal.web.dependencies import Db, Settings
from band_portal.web.responses import see, sign_in, templates

router = APIRouter()
RETURN_TO = (
    "/band",
    "/account",
    "/account#password",
    "/account?done=again",
    "/members",
    "/members?done=again",
)


@router.get("/login")
def login_page(request: Request, next: str = "") -> Response:
    return templates.TemplateResponse(
        request, "login.html", {"next": next if next in RETURN_TO else ""}
    )


@router.post("/login")
def login(
    request: Request,
    db: Db,
    config: Settings,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "",
) -> Response:
    path = next if next in RETURN_TO else "/"
    address = request.client.host if request.client else ""
    try:
        token = accounts.log_in(db, username.strip(), password, address)
    except PortalError as error:
        context = {
            "error": error.message,
            "username": username,
            "next": path if path != "/" else "",
        }
        return templates.TemplateResponse(request, "login.html", context, error.status)
    return sign_in(request, db, config, see(path), token)


@router.post("/passkeys/login/options")
def passkey_login_options(db: Db, config: Settings) -> Response:
    return Response(passkeys.login_options(db, config), media_type="application/json")


@router.post("/passkeys/login")
def passkey_login(
    request: Request,
    db: Db,
    config: Settings,
    credential: Annotated[dict[str, Any], Body()],
) -> Response:
    token = passkeys.log_in(db, config, credential)
    return sign_in(request, db, config, JSONResponse({}), token)


@router.get("/link/{token}")
def link_page(request: Request, db: Db, token: str) -> Response:
    link = accounts.find_link(db, token)
    return templates.TemplateResponse(request, "link.html", {"link": link})


@router.post("/link/{token}")
def use_link(
    request: Request,
    db: Db,
    config: Settings,
    token: str,
    password: Annotated[str, Form()],
    username: Annotated[str, Form()] = "",
    band_name: Annotated[str, Form()] = "",
) -> Response:
    link = accounts.find_link(db, token)
    try:
        name = band.clean_name(band_name) if link["kind"] == "setup" else ""
        session = accounts.use_link(db, token, username.strip(), password, name)
    except PortalError as error:
        if error.status == 410:
            raise
        context = {
            "link": link,
            "username": username,
            "band_name": band_name,
            "error": error.message,
        }
        return templates.TemplateResponse(request, "link.html", context, error.status)
    return sign_in(request, db, config, see("/account"), session)
