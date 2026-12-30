"""The web application: its parts, and the rules around every request."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.responses import Response

from band_portal.config import Config
from band_portal.errors import PortalError
from band_portal.jobs import Jobs
from band_portal.web import account, login, material, members, songs
from band_portal.web.dependencies import GoTo
from band_portal.web.responses import PACKAGE, error_response, see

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
    app.mount("/static", StaticFiles(directory=PACKAGE / "static"), "static")

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Apply the checks and headers every request needs."""
        response = refuse(request) or await call_next(request)
        response.headers.update(HEADERS)
        # "no-cache" keeps a copy, but asks if it's still current. Otherwise pages
        # could use old scripts after an update.
        static = request.url.path.startswith("/static/")
        response.headers["Cache-Control"] = "no-cache" if static else "no-store"
        if config.secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    def refuse(request: Request) -> Response | None:
        if request.headers.get("host", "").lower() != config.host:
            return PlainTextResponse(f"Open the portal at {config.origin}", 421)
        if request.method in ("GET", "HEAD"):
            return None
        # Browsers always say which site a form or script came from.
        if request.headers.get("origin") != config.origin:
            return error_response(request, "This request came from another site.", 403)
        length = request.headers.get("content-length", "")
        if not (length.isascii() and length.isdigit()):
            return error_response(request, "Content-Length is required.", 411)
        uploads = request.url.path.startswith("/uploads/")
        limit = config.max_file if uploads else MAX_BODY
        if len(length) > 12 or int(length) > limit:
            return error_response(request, "That's too large.", 413)
        return None

    @app.exception_handler(GoTo)
    async def go_to(_: Request, error: GoTo) -> Response:
        return see(error.path)

    @app.exception_handler(PortalError)
    async def refused(request: Request, error: PortalError) -> Response:
        return error_response(request, error.message, error.status)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> Response:
        missing = error.status_code == 404
        message = "This page doesn't exist." if missing else "That didn't work."
        return error_response(request, message, error.status_code, error.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> Response:
        if any(problem["loc"][0] == "path" for problem in error.errors()):
            return error_response(request, "This page doesn't exist.", 404)
        # The default reply repeats what was sent, which could be a password.
        return error_response(request, "Something was missing. Try again.", 400)

    for group in (login, songs, material, account, members):
        app.include_router(group.router)
    return app
