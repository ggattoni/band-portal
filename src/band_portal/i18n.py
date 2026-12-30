"""Showing the portal in each member's language.

Texts are written in English in the code, and translated in `locales/`. After
changing any, run `make texts` and translate what is new.
"""

import gettext as _gettext
import re
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from io import BytesIO

from babel.messages.catalog import Catalog
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po

LANGUAGES = {"en": "English", "it": "Italiano"}  # each in its own words
DEFAULT = "en"


@dataclass
class _Request:
    """The language of one request, shared by the threads that work on it."""

    language: str


# Work without a request, such as downloads and the command line, is in English.
_request: ContextVar[_Request | None] = ContextVar("request", default=None)


def start_request(accepted: str) -> None:
    """Begin a request in the best language its browser accepts."""
    _request.set(_Request(preferred(accepted)))


def use(language: str | None) -> None:
    """Continue the request in the language its member chose, if any."""
    request = _request.get()
    if request and language in LANGUAGES:
        request.language = language


def current() -> str:
    """Return the language to answer in."""
    request = _request.get()
    return request.language if request else DEFAULT


def preferred(accepted: str) -> str:
    """Choose a language from an Accept-Language header."""
    preferences: dict[str, tuple[float, int]] = {}
    for index, choice in enumerate(accepted.split(",")):
        tag, _, weight = choice.partition(";")
        language = tag.strip().lower().partition("-")[0]
        if language not in LANGUAGES and language != "*":
            continue
        quality = 1.0
        if ";" in choice:
            match = re.fullmatch(
                r"[qQ]=(0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", weight.strip()
            )
            if not match:
                continue
            quality = float(match[1])
        rank = (quality, -index)
        preferences[language] = max(rank, preferences.get(language, rank))
    wildcard = preferences.get("*", (0.0, 0))
    ranks = {code: preferences.get(code, wildcard) for code in LANGUAGES}
    return max(
        (code for code in ranks if ranks[code][0]),
        key=ranks.__getitem__,
        default=DEFAULT,
    )


@cache
def _catalog(language: str) -> Catalog:
    path = files("band_portal") / "locales" / f"{language}.po"
    return read_po(BytesIO(path.read_bytes()), locale=language, abort_invalid=True)


@cache
def _translations(language: str) -> _gettext.NullTranslations:
    if language == DEFAULT:
        return _gettext.NullTranslations()
    compiled = BytesIO()
    write_mo(compiled, _catalog(language))
    compiled.seek(0)
    return _gettext.GNUTranslations(compiled)


def gettext(text: str) -> str:
    """Translate a text."""
    return _translations(current()).gettext(text)


def ngettext(one: str, many: str, count: int) -> str:
    """Translate a text that depends on a number."""
    return _translations(current()).ngettext(one, many, count)


def N_(text: str) -> str:
    """Mark a text that is translated later, when it's shown."""
    return text


def in_every_language(text: str) -> list[str]:
    """Return a text in all the languages, starting with the original."""
    return [_translations(language).gettext(text) for language in LANGUAGES]


def script_texts() -> dict[str, str]:
    """Return the translations that scripts need. In English they need none."""
    if current() == DEFAULT:
        return {}
    return {
        message.id: message.string
        for message in _catalog(current())
        if isinstance(message.id, str)
        and isinstance(message.string, str)
        and any(path.endswith(".js") for path, _ in message.locations)
    }
