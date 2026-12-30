"""Members, one-time links and sessions."""

import hashlib
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from functools import cache
from typing import Literal

from band_portal import passwords, throttle
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import LANGUAGES, N_, in_every_language, ngettext
from band_portal.i18n import gettext as _
from band_portal.text import form_length

HOUR = 60 * 60
DAY = 24 * HOUR
LINK_LIFETIME = {"setup": DAY, "invite": 7 * DAY, "reset": DAY}
SESSION_LIFETIME = 30 * DAY
USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]+")

# Forms read these limits.
MAX_USERNAME = 32
MAX_LABEL = 60
MAX_INSTRUMENTS = 20
MAX_INSTRUMENT = 40

INSTRUMENTS = (
    N_("Vocals"),
    N_("Guitar"),
    N_("Acoustic guitar"),
    N_("Bass"),
    N_("Drums"),
    N_("Percussion"),
    N_("Keyboards"),
    N_("Violin"),
    N_("Saxophone"),
    N_("Trumpet"),
    N_("Trombone"),
)


@cache
def _spellings() -> dict[str, str]:
    return {
        spelling.casefold(): name
        for name in INSTRUMENTS
        for spelling in in_every_language(name)
    }


def stored_instrument(name: str) -> str:
    """Return how an instrument is stored, so that members can share it.

    The usual ones are stored in English, whatever language they are typed in.
    """
    return _spellings().get(name.casefold(), name)


def shown_instrument(name: str) -> str:
    """Return an instrument in the language of the request."""
    return _(name) if name in INSTRUMENTS else name


type Method = Literal["password", "passkey"]


@dataclass(frozen=True)
class CurrentMember:
    """The signed-in member, and the session they are using."""

    id: int
    username: str
    is_admin: bool
    passkey_handle: bytes
    passkey_count: int
    token_hash: bytes
    method: Method
    authenticated_at: int
    language: str | None  # None follows the browser

    @property
    def can_manage(self) -> bool:
        """Whether they may do what only admins do. That takes a passkey."""
        return self.is_admin and self.method == "passkey"


LINK_GONE = N_("This link has expired or was already used. Ask an admin for a new one.")


def digest(token: str) -> bytes:
    """Hash a random token. Only hashes are stored, so a leaked database is no key."""
    return hashlib.sha256(token.encode()).digest()


# Links


def _new_link(
    db: sqlite3.Connection,
    kind: Literal["setup", "invite", "reset"],
    member_id: int | None = None,
    created_by: int | None = None,
    label: str = "",
) -> str:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    expires_at = now + LINK_LIFETIME[kind]
    db.execute("DELETE FROM links WHERE expires_at <= ?", (now,))
    db.execute(
        "INSERT INTO links (token_hash, kind, member_id, created_by, label,"
        " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (digest(token), kind, member_id, created_by, label, now, expires_at),
    )
    return token


def new_setup_link(db: sqlite3.Connection) -> str | None:
    """Replace the setup link, or return None once someone has an account."""
    with transaction(db):
        db.execute("DELETE FROM links WHERE kind = 'setup'")
        if db.execute("SELECT 1 FROM members").fetchone():
            return None
        return _new_link(db, "setup")


def find_link(db: sqlite3.Connection, token: str) -> sqlite3.Row:
    """Look up a link without using it, so link previews don't spend it."""
    link = db.execute(
        "SELECT links.*, username FROM links"
        " LEFT JOIN members ON members.id = links.member_id"
        " WHERE token_hash = ? AND expires_at > ?",
        (digest(token), int(time.time())),
    ).fetchone()
    if link is None:
        raise PortalError(_(LINK_GONE), 410)
    return link


def use_link(
    db: sqlite3.Connection, token: str, username: str, password: str, band_name: str
) -> str:
    """Spend a link: create the account or set the new password, then sign in."""
    link = find_link(db, token)
    if link["kind"] == "reset":
        username = link["username"]
    elif len(username) > MAX_USERNAME or not USERNAME.fullmatch(username):
        raise PortalError(
            _(
                "Use 2 to {limit} letters, numbers, dots, dashes or underscores,"
                " starting with a letter or number."
            ).format(limit=MAX_USERNAME)
        )
    if problem := passwords.problem(password, username):
        raise PortalError(problem)
    password_hash = passwords.hash_password(password)
    now = int(time.time())
    with transaction(db):
        spent = db.execute(
            "DELETE FROM links WHERE id = ? AND expires_at > ?", (link["id"], now)
        )
        if spent.rowcount != 1:
            raise PortalError(_(LINK_GONE), 410)
        if link["kind"] == "reset":
            member_id = link["member_id"]
            db.execute(
                "UPDATE members SET password_hash = ? WHERE id = ?",
                (password_hash, member_id),
            )
            # Start clean: whoever had access before the reset loses it.
            db.execute("DELETE FROM passkeys WHERE member_id = ?", (member_id,))
            db.execute("DELETE FROM challenges WHERE member_id = ?", (member_id,))
            _end_sessions(db, member_id)
        else:
            if (
                link["kind"] == "setup"
                and db.execute("SELECT 1 FROM members").fetchone()
            ):
                raise PortalError(_(LINK_GONE), 410)
            try:
                member_id = db.execute(
                    "INSERT INTO members (username, password_hash, passkey_handle,"
                    " is_admin, created_at) VALUES (?, ?, ?, ?, ?) RETURNING id",
                    (
                        username,
                        password_hash,
                        secrets.token_bytes(32),
                        link["kind"] == "setup",
                        now,
                    ),
                ).fetchone()[0]
            except sqlite3.IntegrityError as error:
                raise PortalError(_("That username is taken.")) from error
            if link["kind"] == "setup":
                db.execute("UPDATE band SET name = ?", (band_name,))
        return _new_session(db, member_id, "password")


# Sessions


def _new_session(db: sqlite3.Connection, member_id: int, method: Method) -> str:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    for table in ("sessions", "links", "challenges"):
        db.execute(f"DELETE FROM {table} WHERE expires_at <= ?", (now,))
    db.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
        (digest(token), member_id, method, now, now + SESSION_LIFETIME),
    )
    return token


def _end_sessions(
    db: sqlite3.Connection, member_id: int, keep: bytes | None = None
) -> None:
    db.execute(
        "DELETE FROM sessions WHERE member_id = ? AND token_hash IS NOT ?",
        (member_id, keep),
    )


def find_session(db: sqlite3.Connection, token: str) -> CurrentMember | None:
    """Return the signed-in member and how they signed in."""
    return session_by_hash(db, digest(token))


def session_by_hash(db: sqlite3.Connection, token_hash: bytes) -> CurrentMember | None:
    """Look up a session again without keeping the original cookie."""
    row = db.execute(
        "SELECT members.id, username, is_admin, passkey_handle, token_hash, method,"
        " authenticated_at, language, (SELECT count(*) FROM passkeys"
        " WHERE member_id = members.id) AS passkey_count"
        " FROM sessions JOIN members ON members.id = member_id"
        " WHERE token_hash = ? AND expires_at > ? AND is_active",
        (token_hash, int(time.time())),
    ).fetchone()
    if row is None:
        return None
    return CurrentMember(
        id=row["id"],
        username=row["username"],
        is_admin=bool(row["is_admin"]),
        passkey_handle=row["passkey_handle"],
        passkey_count=row["passkey_count"],
        token_hash=row["token_hash"],
        method=row["method"],
        authenticated_at=row["authenticated_at"],
        language=row["language"],
    )


def end_session(db: sqlite3.Connection, token: str) -> None:
    """Sign out one browser."""
    db.execute("DELETE FROM sessions WHERE token_hash = ?", (digest(token),))


def end_other_sessions(db: sqlite3.Connection, session: CurrentMember) -> None:
    """Sign the member out everywhere except here."""
    _end_sessions(db, session.id, keep=session.token_hash)


def log_in(db: sqlite3.Connection, username: str, password: str, address: str) -> str:
    """Sign in with a password."""
    limits = throttle.keys(username, address)
    query = "SELECT * FROM members WHERE username = ? AND is_active"
    with passwords.queue():  # before counting: being refused here isn't a failure
        if wait := throttle.begin(db, limits):
            minutes = -(-wait // 60)
            raise PortalError(
                ngettext(
                    "Too many attempts. Try again in {count} minute.",
                    "Too many attempts. Try again in {count} minutes.",
                    minutes,
                ).format(count=minutes),
                429,
            )
        member = db.execute(query, (username,)).fetchone()
        if not passwords.verify(member and member["password_hash"], password):
            raise PortalError(_("Wrong username or password."), 401)
    throttle.succeeded(db, limits)
    with transaction(db):
        # Read again: the password or role may have changed while we checked.
        current = db.execute(query, (username,)).fetchone()
        if not current or current["password_hash"] != member["password_hash"]:
            raise PortalError(_("Wrong username or password."), 401)
        if current["is_admin"] and _has_passkey(db, current["id"]):
            raise PortalError(_("Admins sign in with their passkey."), 403)
        return _new_session(db, current["id"], "password")


def log_in_with_passkey(db: sqlite3.Connection, member_id: int) -> str:
    """Sign in a member whose passkey was just verified, inside a transaction."""
    return _new_session(db, member_id, "passkey")


# Members


def _has_passkey(db: sqlite3.Connection, member_id: int) -> bool:
    row = db.execute("SELECT 1 FROM passkeys WHERE member_id = ?", (member_id,))
    return row.fetchone() is not None


def change_password(
    db: sqlite3.Connection, session: CurrentMember, password: str
) -> bool:
    """Change the password, end other sessions and report whether passkeys remain."""
    if problem := passwords.problem(password, session.username):
        raise PortalError(problem)
    password_hash = passwords.hash_password(password)
    with transaction(db):
        # A reset may have ended this session while we were hashing.
        alive = db.execute(
            "SELECT 1 FROM sessions WHERE token_hash = ?", (session.token_hash,)
        )
        if not alive.fetchone():
            raise PortalError(_("Sign in again to change your password."), 401)
        db.execute(
            "UPDATE members SET password_hash = ? WHERE id = ?",
            (password_hash, session.id),
        )
        db.execute("DELETE FROM links WHERE member_id = ?", (session.id,))
        _end_sessions(db, session.id, keep=session.token_hash)
        return _has_passkey(db, session.id)


def instruments(db: sqlite3.Connection, member_id: int) -> list[str]:
    """List what a member plays."""
    rows = db.execute(
        "SELECT instrument FROM member_instruments WHERE member_id = ?"
        " ORDER BY instrument",
        (member_id,),
    )
    return [row["instrument"] for row in rows]


def set_instruments(
    db: sqlite3.Connection, member_id: int, chosen: list[str], other: str
) -> None:
    """Replace what a member plays. `other` is a comma-separated list."""
    names = [name for name in chosen if name in INSTRUMENTS]
    names += [
        stored_instrument(" ".join(name.split()))
        for name in other.split(",")
        if name.strip()
    ]
    # Drop repeats, keeping the first spelling. SQLite only ignores case in ASCII.
    names = list({name.casefold(): name for name in reversed(names)}.values())
    if len(names) > MAX_INSTRUMENTS or any(
        form_length(n) > MAX_INSTRUMENT for n in names
    ):
        raise PortalError(
            _(
                "Use at most {count} different instruments"
                " of up to {limit} characters each."
            ).format(count=MAX_INSTRUMENTS, limit=MAX_INSTRUMENT)
        )
    with transaction(db):
        db.execute("DELETE FROM member_instruments WHERE member_id = ?", (member_id,))
        db.executemany(
            "INSERT INTO member_instruments VALUES (?, ?)",
            [(member_id, name) for name in names],
        )


def set_language(db: sqlite3.Connection, member_id: int, language: str) -> None:
    """Choose the language a member sees everywhere they sign in."""
    if language not in LANGUAGES:
        raise PortalError(_("Choose one of the languages."))
    db.execute("UPDATE members SET language = ? WHERE id = ?", (language, member_id))


# What admins do


def check_admin(db: sqlite3.Connection, admin: CurrentMember) -> None:
    """Check again under the write lock, in case the role or sign-in just ended."""
    current = session_by_hash(db, admin.token_hash)
    if current is None or not current.can_manage:
        raise PortalError(_("Only admins can do that."), 403)


def _target(
    db: sqlite3.Connection, admin: CurrentMember, member_id: int
) -> sqlite3.Row:
    check_admin(db, admin)
    if admin.id == member_id:  # also guarantees that an admin always remains
        raise PortalError(_("You can't do that to your own account."))
    member = db.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    if member is None:
        raise PortalError(_("That member doesn't exist."), 404)
    return member


def list_members(db: sqlite3.Connection) -> list[sqlite3.Row]:
    """List everyone, active members first."""
    return db.execute(
        "SELECT id, username, is_admin, is_active, (SELECT group_concat(instrument,"
        " ', ') FROM member_instruments WHERE member_id = members.id) AS plays"
        " FROM members ORDER BY is_active DESC, username"
    ).fetchall()


def list_invites(db: sqlite3.Connection) -> list[sqlite3.Row]:
    """List invites nobody has used yet."""
    return db.execute(
        "SELECT id, label, created_at, expires_at FROM links"
        " WHERE kind = 'invite' AND expires_at > ? ORDER BY created_at, id",
        (int(time.time()),),
    ).fetchall()


def clean_label(label: str) -> str:
    """Tidy the optional name of an invite or passkey."""
    # Half an emoji, which only JSON can carry, can't be stored.
    label = " ".join(label.encode(errors="replace").decode().split())
    if form_length(label) > MAX_LABEL:
        raise PortalError(
            _("Use at most {limit} characters for the name.").format(limit=MAX_LABEL)
        )
    return label


def invite(db: sqlite3.Connection, admin: CurrentMember, label: str = "") -> str:
    """Create a one-time invite. Only admins see the label, to tell invites apart."""
    with transaction(db):
        check_admin(db, admin)
        return _new_link(db, "invite", created_by=admin.id, label=label)


def cancel_invite(db: sqlite3.Connection, admin: CurrentMember, link_id: int) -> None:
    """Make an unused invite stop working."""
    with transaction(db):
        check_admin(db, admin)
        db.execute("DELETE FROM links WHERE id = ? AND kind = 'invite'", (link_id,))


def _lock(db: sqlite3.Connection, member_id: int, unusable_hash: str) -> None:
    """Close every way into an account, so only a new reset link opens it."""
    db.execute(
        "UPDATE members SET password_hash = ? WHERE id = ?", (unusable_hash, member_id)
    )
    db.execute("DELETE FROM passkeys WHERE member_id = ?", (member_id,))
    db.execute(
        "DELETE FROM links WHERE member_id = ?1 OR created_by = ?1", (member_id,)
    )
    _end_sessions(db, member_id)


def reset_link(db: sqlite3.Connection, admin: CurrentMember, member_id: int) -> str:
    """Lock a member who isn't an admin and create a one-time link to reopen."""
    unusable_hash = passwords.unusable_hash()
    with transaction(db):
        member = _target(db, admin, member_id)
        if member["is_admin"] or not member["is_active"]:
            raise PortalError(
                _("Reset links are for active members. Reset an admin on the server.")
            )
        _lock(db, member_id, unusable_hash)
        return _new_link(db, "reset", member_id, admin.id)


def set_admin(
    db: sqlite3.Connection, admin: CurrentMember, member_id: int, value: bool
) -> None:
    """Make a member an admin, or stop them being one."""
    with transaction(db):
        member = _target(db, admin, member_id)
        if member["is_admin"] == value:
            return
        if value and not member["is_active"]:
            raise PortalError(
                _("Only active members can be admins. Unblock {member} first.").format(
                    member=member["username"]
                )
            )
        # Otherwise their password alone would be enough to add the first passkey,
        # and so to manage the band.
        if value and not _has_passkey(db, member_id):
            raise PortalError(
                _("Admins need a passkey. Ask {member} to add one first.").format(
                    member=member["username"]
                )
            )
        db.execute("UPDATE members SET is_admin = ? WHERE id = ?", (value, member_id))
        # Links they made, and links that could take over their account.
        db.execute(
            "DELETE FROM links WHERE member_id = ?1 OR created_by = ?1", (member_id,)
        )


def set_active(
    db: sqlite3.Connection, admin: CurrentMember, member_id: int, value: bool
) -> None:
    """Block or restore a member. Blocking signs them out and ends an admin's role."""
    with transaction(db):
        member = _target(db, admin, member_id)
        if member["is_active"] == value:
            return
        # Older versions left the admin flag set on blocked accounts.
        db.execute(
            "UPDATE members SET is_active = ?, is_admin = 0 WHERE id = ?",
            (value, member_id),
        )
        db.execute(
            "DELETE FROM links WHERE member_id = ?1 OR created_by = ?1", (member_id,)
        )
        _end_sessions(db, member_id)


def reset_from_server(db: sqlite3.Connection, username: str) -> str:
    """Lock an account and return a link to reopen it. Only for the server's owner."""
    unusable_hash = passwords.unusable_hash()
    with transaction(db):
        member = db.execute(
            "SELECT id FROM members WHERE username = ? AND is_active", (username,)
        ).fetchone()
        if member is None:
            raise PortalError(
                _("No active member is called {username}.").format(username=username),
                404,
            )
        _lock(db, member["id"], unusable_hash)
        return _new_link(db, "reset", member["id"])
