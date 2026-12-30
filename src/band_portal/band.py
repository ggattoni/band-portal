"""The band's own name, logo and accent color."""

import hashlib
import re
import sqlite3
import struct
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, PngImagePlugin

from band_portal import accounts
from band_portal.accounts import CurrentMember
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _
from band_portal.text import form_length

# Forms and logo.js read these limits.
MAX_NAME = 60
LOGO_SIDE = 320  # pixels, sharp at every size the pages use
MAX_LOGO = 512 * 1024  # more than any PNG of that size needs

DEFAULT_ACCENT = "#93cfff"  # also in app.css, and in the first migration of the band
CARD = "#30343c"  # from app.css: the lightest color with accent-colored text on it
CONTRAST = 4.5  # what WCAG AA asks of normal text


@dataclass(frozen=True)
class Band:
    """How the portal presents the band."""

    name: str
    accent: str  # as chosen, see `readable`
    logo: str | None  # digest of the picture, which is part of its address
    version: int  # of the name and accent


class BandConflict(PortalError):
    """The version the admin can acknowledge is the one in the message."""

    def __init__(self, band: Band) -> None:
        self.version = band.version
        super().__init__(
            _(
                "Another admin changed the band while you were editing. It's now"
                " “{name}” with the color {color}. Yours isn't saved yet."
            ).format(name=band.name, color=band.accent),
            409,
        )


def find(db: sqlite3.Connection) -> Band:
    """Return the band."""
    row = db.execute("SELECT name, accent, logo, version FROM band").fetchone()
    return Band(**row)


def clean_name(name: str) -> str:
    """Tidy and check the band's name."""
    name = " ".join(name.split())
    if not name:
        raise PortalError(_("Give the band a name."))
    if form_length(name) > MAX_NAME:
        raise PortalError(
            _("Use at most {limit} characters for the name.").format(limit=MAX_NAME)
        )
    return name


def save(
    db: sqlite3.Connection, admin: CurrentMember, name: str, accent: str, version: int
) -> None:
    """Change the name and accent, if they're still the `version` being edited."""
    name, accent = clean_name(name), accent.lower()
    if not re.fullmatch("#[0-9a-f]{6}", accent):
        raise PortalError(_("Choose a color like #93cfff."))
    with transaction(db):
        accounts.check_admin(db, admin)
        band = find(db)
        if (band.name, band.accent) == (name, accent):
            return
        if band.version != version:
            raise BandConflict(band)
        db.execute(
            "UPDATE band SET name = ?, accent = ?, version = version + 1",
            (name, accent),
        )


# The logo


def _png(picture: bytes) -> bytes:
    """Check the chunks, then decode and keep only the pixels."""
    refused = PortalError(_("That picture can't be used as a logo."), 415)
    if len(picture) > MAX_LOGO:
        raise refused
    try:
        stream = BytesIO(picture)
        with Image.open(stream, formats=["PNG"]) as image:
            if not isinstance(image, PngImagePlugin.PngImageFile) or image.is_animated:
                raise refused
            # Opening reads the headers only. A file can hold several sizes, and this
            # is the one that would be decoded.
            if max(image.size) > LOGO_SIDE:
                raise refused
            image.verify()
            # Pillow stops after reading the IEND header, before its checksum.
            stream.seek(-8, 1)
            if stream.read(12) != b"\0\0\0\0IEND\xaeB`\x82":
                raise refused
        with Image.open(BytesIO(picture), formats=["PNG"]) as image:
            pixels = image.convert("RGBA")
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        ValueError,
        SyntaxError,
        struct.error,
    ) as error:
        raise refused from error
    pixels.info.clear()
    output = BytesIO()
    pixels.save(output, "PNG")
    return output.getvalue()


def save_logo(
    db: sqlite3.Connection, admin: CurrentMember, picture: bytes | None, expected: str
) -> str | None:
    """Replace or remove only the logo the admin saw."""
    logo = None
    if picture is not None:
        picture = _png(picture)
        logo = hashlib.sha256(picture).hexdigest()[:16]
    with transaction(db):
        accounts.check_admin(db, admin)
        current = find(db).logo
        if current == logo:
            return current
        if (current or "") != expected:
            raise PortalError(
                _("The logo changed. Reload the page before changing it again."), 409
            )
        db.execute("UPDATE band SET logo = ?, picture = ?", (logo, picture))
    return logo


def picture(db: sqlite3.Connection, logo: str) -> bytes:
    """Return the logo, if it's still this one."""
    row = db.execute("SELECT picture FROM band WHERE logo = ?", (logo,)).fetchone()
    if row is None:
        raise PortalError(_("This page doesn't exist."), 404)
    return row["picture"]


# The accent


def _luminance(color: list[float]) -> float:
    red, green, blue = (
        one / 12.92 if one <= 0.04045 else ((one + 0.055) / 1.055) ** 2.4
        for one in color
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _parse(color: str) -> list[float]:
    return [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]


def contrast(one: str, other: str) -> float:
    """Return how well two colors stand out from each other, from 1 to 21."""
    low, high = sorted((_luminance(_parse(one)), _luminance(_parse(other))))
    return (high + 0.05) / (low + 0.05)


def readable(accent: str) -> str:
    """Lighten an accent until text in it can be read on every background.

    Text on the accent is always dark, so that is readable too.
    """
    for step in range(101):
        light = [round(255 * (one + (1 - one) * step / 100)) for one in _parse(accent)]
        color = "#" + "".join(f"{one:02x}" for one in light)
        if contrast(color, CARD) >= CONTRAST:
            return color
    raise AssertionError("white is readable")
