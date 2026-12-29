"""Tests for band_portal."""

from typer.testing import CliRunner

from band_portal import __version__
from band_portal.cli import app

runner = CliRunner()


def test_version() -> None:
    """Test that version is defined."""
    assert __version__ is not None
    assert isinstance(__version__, str)


def test_cli_version() -> None:
    """Test CLI version command."""
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout
