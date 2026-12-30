"""Command-line interface for band_portal."""

import resource
import sqlite3
from contextlib import closing
from logging import getLogger
from typing import Annotated

import typer
import uvicorn

from band_portal import __version__, accounts
from band_portal.config import Config, ConfigError, load_config
from band_portal.db import SchemaError, connect, migrate
from band_portal.errors import PortalError
from band_portal.web import create_app

app = typer.Typer(
    name="band_portal",
    help="A self-hosted web portal for bands: songs, votes, stems and sheet music",
    add_completion=False,
    pretty_exceptions_show_locals=False,
)


def version_callback(value: bool) -> None:
    """Print version and exit."""
    if value:
        typer.echo(f"band_portal version: {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool | None = typer.Option(
        None,
        "--version",
        "-v",
        help="Show version and exit.",
        callback=version_callback,
        is_eager=True,
    ),
) -> None:
    """A self-hosted web portal for bands: songs, votes, stems and sheet music."""


Port = Annotated[
    int,
    typer.Option(
        min=1,
        max=65535,
        help="Port the portal listens on. Without BAND_PORTAL_URL, links use it too.",
    ),
]


def open_portal(port: int) -> tuple[Config, sqlite3.Connection]:
    """Load the settings and open the database, creating it if needed."""
    try:
        config = load_config(port)
        migrate(config.database)
    except (ConfigError, SchemaError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(1) from error
    return config, connect(config.database)


def raise_file_limit() -> None:
    """Leave room for visitor connections without lowering an existing limit."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = 65536 if hard == resource.RLIM_INFINITY else min(hard, 65536)
    if soft == resource.RLIM_INFINITY or soft >= target:
        return
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (OSError, ValueError) as error:
        getLogger(__name__).warning("Keeping open file limit at %s: %s", soft, error)


@app.command()
def serve(host: str = "127.0.0.1", port: Port = 8000) -> None:
    """Start the portal. On first start, print the link that creates the admin."""
    config, db = open_portal(port)
    with closing(db):
        token = accounts.new_setup_link(db)
    if token:
        typer.echo(
            "\nCreate the first admin with this link. It works once, for 24 hours."
            "\nRestart the portal to get a new one.\n"
            f"\n  {config.origin}/link/{token}\n"
        )
    raise_file_limit()
    # No access log: it would record one-time links.
    # Proxy headers are only believed from FORWARDED_ALLOW_IPS (127.0.0.1).
    uvicorn.run(
        create_app(config),
        host=host,
        port=port,
        access_log=False,
        server_header=False,
        # Don't let a long upload or a playing track hold up a shutdown.
        timeout_graceful_shutdown=5,
    )


@app.command()
def reset_login(username: str, port: Port = 8000) -> None:
    """Sign a member out, remove their passkeys and print a link to start again."""
    config, db = open_portal(port)
    with closing(db):
        try:
            token = accounts.reset_from_server(db, username)
        except PortalError as error:
            typer.echo(f"Error: {error.message}", err=True)
            raise typer.Exit(1) from error
    typer.echo(f"Open this link within 24 hours:\n\n  {config.origin}/link/{token}\n")


if __name__ == "__main__":
    app()
