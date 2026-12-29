"""Settings, read from environment variables."""

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(ValueError):
    """A setting is missing or unsafe."""


@dataclass(frozen=True)
class Config:
    """Where the portal keeps its data and the one address it answers on."""

    data_dir: Path
    origin: str
    host: str
    hostname: str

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


def make_config(url: str, data_dir: Path) -> Config:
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
    return Config(data_dir, f"{parts.scheme}://{host}", host, name)


def load_config(port: int) -> Config:
    """Read the settings. `port` is for the local address, used if none is set."""
    return make_config(
        os.environ.get("BAND_PORTAL_URL", f"http://localhost:{port}"),
        Path(os.environ.get("BAND_PORTAL_DATA", "data")),
    )
