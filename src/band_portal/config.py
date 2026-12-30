"""Settings, read from environment variables."""

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

MB = 1024 * 1024


class ConfigError(ValueError):
    """A setting is missing or unsafe."""


@dataclass(frozen=True)
class Config:
    """Where the portal keeps its data, its one address and its limits."""

    data_dir: Path
    origin: str
    host: str
    hostname: str
    max_file: int = 200 * MB
    youtube: bool = True

    @property
    def files(self) -> Path:
        """Folder of the uploaded and downloaded files."""
        return self.data_dir / "files"

    @property
    def backups(self) -> Path:
        """Folder of the nightly copies of the database."""
        return self.data_dir / "backups"

    @property
    def database(self) -> Path:
        """Path of the SQLite file."""
        return self.data_dir / "band-portal.db"

    @property
    def secure(self) -> bool:
        """Whether the portal is served over HTTPS."""
        return self.origin.startswith("https://")

    @property
    def cookie(self) -> str:
        """Session cookie name. `__Host-` makes browsers enforce its scope."""
        return "__Host-session" if self.secure else "session"


def make_config(
    url: str, data_dir: Path, max_file_mb: str = "200", youtube: str = "on"
) -> Config:
    """Validate the public address and build the settings."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as error:
        raise ConfigError(f"BAND_PORTAL_URL is not a valid address: {url}") from error
    name = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not name:
        raise ConfigError("BAND_PORTAL_URL must look like https://band.example.com")
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username:
        raise ConfigError("BAND_PORTAL_URL must be only a hostname, without a path")
    if parts.scheme == "http" and name != "localhost":
        raise ConfigError("BAND_PORTAL_URL must use https, except for localhost")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        raise ConfigError("BAND_PORTAL_URL needs a hostname: passkeys reject IPs")
    default = 443 if parts.scheme == "https" else 80
    host = name if port in (None, default) else f"{name}:{port}"
    if not (max_file_mb.isascii() and max_file_mb.isdigit() and int(max_file_mb)):
        raise ConfigError("BAND_PORTAL_MAX_FILE_MB must be a whole number, like 200")
    if youtube not in ("on", "off"):
        raise ConfigError("BAND_PORTAL_YOUTUBE must be on or off")
    return Config(
        data_dir,
        f"{parts.scheme}://{host}",
        host,
        name,
        max_file=int(max_file_mb) * MB,
        youtube=youtube == "on",
    )


def load_config(port: int) -> Config:
    """Read the settings. `port` is for the local address, used if none is set."""
    return make_config(
        os.environ.get("BAND_PORTAL_URL", f"http://localhost:{port}"),
        Path(os.environ.get("BAND_PORTAL_DATA", "data")),
        os.environ.get("BAND_PORTAL_MAX_FILE_MB", "200"),
        os.environ.get("BAND_PORTAL_YOUTUBE", "on"),
    )
