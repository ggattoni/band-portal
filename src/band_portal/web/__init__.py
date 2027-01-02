"""The web application: its parts, and the rules around every request."""

from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, closing
from ipaddress import ip_address
from logging import getLogger

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.responses import Response

from band_portal import accounts, i18n
from band_portal.band import MAX_LOGO
from band_portal.config import Config
from band_portal.db import connect
from band_portal.errors import PortalError
from band_portal.i18n import N_
from band_portal.i18n import gettext as _
from band_portal.jobs import Jobs
from band_portal.web import (
    account,
    band,
    gigs,
    login,
    material,
    members,
    setlists,
    songs,
)
from band_portal.web.dependencies import GoTo
from band_portal.web.responses import PACKAGE, error_response, see
from band_portal.web.slow import SlowBodies

MAX_BODY = 64 * 1024  # of everything except uploaded files
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';"
        " media-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self';"
        " frame-ancestors 'none'; base-uri 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex",
}

log = getLogger(__name__)


def _forwarded_host(item: str) -> str:
    """Strip optional ports without splitting a bare IPv6 address."""
    host, separator, port = item.rpartition(":")
    if separator and port.isdecimal() and (":" not in host or host.endswith("]")):
        item = host
    if item.startswith("[") and item.endswith("]"):
        return item[1:-1]
    return item


def create_app(config: Config) -> FastAPI:
    """Build the application. Its database must already be migrated."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        app.state.jobs = jobs = Jobs(config)  # a thread can't start twice
        jobs.start()
        try:
            yield
        finally:
            # Not awaited: when the server is cancelled, awaiting would be too.
            jobs.stop()

    app = FastAPI(
        title="Band Portal",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.proxy_ignored = False
    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), "static")

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Apply the checks and headers every request needs."""
        i18n.start_request(request.headers.get("accept-language", ""))
        check_proxy(request)
        if problem := refusal(request):
            response = await run_in_threadpool(early_error, request, *problem)
        else:
            response = await call_next(request)
        return protect(request, response)

    def protect(request: Request, response: Response) -> Response:
        response.headers.update(HEADERS)
        # "no-cache" keeps a copy, but asks if it's still current. Otherwise pages
        # could use old scripts after an update.
        static = request.url.path.startswith("/static/")
        response.headers.setdefault(
            "Cache-Control", "no-cache" if static else "no-store"
        )
        if config.secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    def check_proxy(request: Request) -> None:
        """Say once if visitors' addresses are being ignored: they'd share limits."""
        if app.state.proxy_ignored or not request.client:
            return
        visitors = request.headers.getlist("x-forwarded-for")
        if not visitors:
            return
        proxy = request.client.host
        try:
            address = ip_address(proxy)
        except ValueError:
            return
        for header in visitors:
            for item in header.split(","):
                try:
                    if ip_address(_forwarded_host(item.strip())) == address:
                        return
                except ValueError:
                    continue
        app.state.proxy_ignored = True
        log.warning(
            "The client address %s isn't in X-Forwarded-For. If that's your proxy,"
            " check FORWARDED_ALLOW_IPS.",
            proxy,
        )

    def early_error(
        request: Request,
        message: str,
        status: int,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        if status == 421:
            return PlainTextResponse(_(message).format(origin=config.origin), status)
        # These requests can fail before the signed-in dependency runs.
        path = request.url.path
        public = path == "/login" or path.startswith(("/link/", "/passkeys/login"))
        if not public and (token := request.cookies.get(config.cookie)):
            with closing(connect(config.database)) as db:
                if session := accounts.find_session(db, token):
                    i18n.use(session.language)
        return error_response(request, _(message), status, headers)

    def refusal(request: Request) -> tuple[str, int] | None:
        if request.headers.get("host", "").lower() != config.host:
            return N_("Open the portal at {origin}"), 421
        if request.method in ("GET", "HEAD"):
            return None
        # Browsers always say which site a form or script came from.
        if request.headers.get("origin") != config.origin:
            return N_("This request came from another site."), 403
        # Sent with both, the length would be checked but not followed.
        if "transfer-encoding" in request.headers:
            return N_("Content-Length is required."), 411
        length = request.headers.get("content-length", "")
        if not (length.isascii() and length.isdigit()):
            return N_("Content-Length is required."), 411
        limit = MAX_BODY
        if request.url.path == "/uploads/logo":
            limit = MAX_LOGO
        elif request.url.path.startswith("/uploads/"):
            limit = config.max_file
        if len(length) > 12 or int(length) > limit:
            return N_("That's too large."), 413
        return None

    @app.exception_handler(GoTo)
    async def go_to(_request: Request, error: GoTo) -> Response:
        return see(error.path)

    @app.exception_handler(PortalError)
    def refused(request: Request, error: PortalError) -> Response:
        return error_response(request, error.message, error.status)

    @app.exception_handler(HTTPException)
    def http_error(request: Request, error: HTTPException) -> Response:
        missing = error.status_code == 404
        message = N_("This page doesn't exist.") if missing else N_("That didn't work.")
        return early_error(request, message, error.status_code, error.headers)

    @app.exception_handler(RequestValidationError)
    def invalid(request: Request, error: RequestValidationError) -> Response:
        if any(problem["loc"][0] == "path" for problem in error.errors()):
            return early_error(request, N_("This page doesn't exist."), 404)
        # The default reply repeats what was sent, which could be a password.
        return early_error(request, N_("Something was missing. Try again."), 400)

    @app.exception_handler(Exception)
    def broken(request: Request, _error: Exception) -> Response:
        # Answered outside `guard`, and without the database: it may be what failed.
        return protect(request, PlainTextResponse(_("That didn't work."), 500))

    app.add_middleware(SlowBodies)
    # The band's /uploads/logo comes before the songs' /uploads/{song_id}.
    for group in (login, band, songs, gigs, setlists, material, account, members):
        app.include_router(group.router)
    return app
