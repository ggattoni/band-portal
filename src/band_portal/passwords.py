"""Password rules and hashing."""

import gzip
import secrets
import threading
import unicodedata
from collections.abc import Generator
from contextlib import contextmanager
from functools import cache
from importlib.resources import files

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from band_portal.errors import PortalError
from band_portal.i18n import gettext as _

# Forms read these limits. The minimum is also stated in docs/design.md, and
# lowering it needs a new list of common passwords: see data/README.md.
# Unlike other fields, passwords count whole characters: an emoji is one, not two.
MIN_LENGTH = 12
MAX_LENGTH = 256
MAX_RAW_LENGTH = 1024  # normalizing very long text is slow

_hasher = PasswordHasher()  # Argon2id, 64 MiB per hash
# Two at a time, so a flood of logins can't use up the server's memory.
_slots = threading.BoundedSemaphore(2)
# Those waiting hold a thread that pages need too, so only a few may.
_queue = threading.BoundedSemaphore(10)


@contextmanager
def queue() -> Generator[None]:
    """Hold a place among the logins being checked, or refuse when it's too busy."""
    if not _queue.acquire(blocking=False):
        raise PortalError(_("The portal is busy. Try again in a moment."), 503)
    try:
        yield
    finally:
        _queue.release()


def _normalize(password: str) -> str:
    return unicodedata.normalize("NFKC", password)


@cache
def _common() -> frozenset[str]:
    packed = (files("band_portal") / "data/common-passwords.txt.gz").read_bytes()
    return frozenset(gzip.decompress(packed).decode().split("\n"))


def problem(password: str, username: str) -> str | None:
    """Explain why a new password is not acceptable, or return None."""
    if len(password) > MAX_RAW_LENGTH:
        return _("Use at most {limit} characters.").format(limit=MAX_LENGTH)
    password = _normalize(password)
    lowered = password.lower()
    if len(password) < MIN_LENGTH:
        return _("Use at least {limit} characters.").format(limit=MIN_LENGTH)
    if len(password) > MAX_LENGTH:
        return _("Use at most {limit} characters.").format(limit=MAX_LENGTH)
    if lowered in _common() or len(set(lowered)) < 5:
        return _("That password is too easy to guess. Try several unrelated words.")
    if len(username) > 3 and username.lower() in lowered:
        return _("Don't use your username in your password.")
    return None


def hash_password(password: str) -> str:
    """Hash a password for storage."""
    with _slots:
        return _hasher.hash(_normalize(password))


def unusable_hash() -> str:
    """Return a hash that no known password matches."""
    return hash_password(secrets.token_urlsafe())


@cache
def _decoy() -> str:
    return _hasher.hash(secrets.token_urlsafe())


def verify(stored: str | None, password: str) -> bool:
    """Check a password. Unknown members take as long as known ones."""
    if len(password) > MAX_RAW_LENGTH:
        stored, password = None, ""
    with _slots:
        try:
            _hasher.verify(stored or _decoy(), _normalize(password))
        except VerificationError:
            return False
    return stored is not None
