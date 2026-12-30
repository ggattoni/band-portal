"""Passkey registration and sign-in."""

import sqlite3
import time
from typing import Any

import webauthn
from webauthn.helpers import base64url_to_bytes, parse_client_data_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from band_portal import accounts, band
from band_portal.accounts import CurrentMember
from band_portal.config import Config
from band_portal.db import transaction
from band_portal.errors import PortalError
from band_portal.i18n import gettext as _

CHALLENGE_LIFETIME = 5 * 60
MAX_PASSKEYS = 20
BAD_INPUT = (
    WebAuthnException,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RecursionError,  # deeply nested JSON
)


def _remember(db: sqlite3.Connection, challenge: bytes, member_id: int | None) -> None:
    now = int(time.time())
    with transaction(db):
        db.execute("DELETE FROM challenges WHERE expires_at <= ?", (now,))
        db.execute(
            "INSERT INTO challenges VALUES (?, ?, ?)",
            (challenge, member_id, now + CHALLENGE_LIFETIME),
        )


def _spend_challenge(
    db: sqlite3.Connection, credential: dict[str, Any], member_id: int | None
) -> bytes:
    """Return the challenge the browser answered, if we issued it and it's unused."""
    client = parse_client_data_json(
        base64url_to_bytes(credential["response"]["clientDataJSON"])
    )
    spent = db.execute(
        "DELETE FROM challenges WHERE challenge = ? AND member_id IS ?"
        " AND expires_at > ?",
        (client.challenge, member_id, int(time.time())),
    )
    if spent.rowcount != 1:
        raise ValueError("unknown challenge")
    return client.challenge


def list_passkeys(db: sqlite3.Connection, member_id: int) -> list[sqlite3.Row]:
    """List a member's passkeys, oldest first."""
    return db.execute(
        "SELECT id, credential_id, label, created_at, last_used_at FROM passkeys"
        " WHERE member_id = ? ORDER BY id",
        (member_id,),
    ).fetchall()


def _check_room(count: int) -> None:
    if count >= MAX_PASSKEYS:
        raise PortalError(
            _("You already have {limit} passkeys.").format(limit=MAX_PASSKEYS)
        )


def registration_options(
    db: sqlite3.Connection, config: Config, session: CurrentMember
) -> str:
    """Start adding a passkey."""
    existing = list_passkeys(db, session.id)
    _check_room(len(existing))
    options = webauthn.generate_registration_options(
        rp_id=config.hostname,
        rp_name=band.find(db).name,
        user_id=session.passkey_handle,
        user_name=session.username,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=row["credential_id"]) for row in existing
        ],
    )
    _remember(db, options.challenge, session.id)
    return webauthn.options_to_json(options)


def register(
    db: sqlite3.Connection,
    config: Config,
    session: CurrentMember,
    credential: dict[str, Any],
    label: str = "",
) -> None:
    """Finish adding a passkey. Only its owner sees the label."""
    try:
        challenge = _spend_challenge(db, credential, session.id)
        verified = webauthn.verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=config.hostname,
            expected_origin=config.origin,
            require_user_verification=True,
        )
    except BAD_INPUT as error:
        raise PortalError(_("That passkey couldn't be added. Try again.")) from error
    now = int(time.time())
    with transaction(db):
        # The session may have been ended while the browser was asking.
        alive = db.execute(
            "UPDATE sessions SET method = 'passkey', authenticated_at = ?"
            " WHERE token_hash = ?",
            (now, session.token_hash),
        )
        if alive.rowcount != 1:
            raise PortalError(_("Sign in again to add a passkey."), 401)
        # Others may have been added since this one was started.
        _check_room(len(list_passkeys(db, session.id)))
        try:
            db.execute(
                "INSERT INTO passkeys (member_id, credential_id, public_key,"
                " sign_count, label, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    session.id,
                    verified.credential_id,
                    verified.credential_public_key,
                    verified.sign_count,
                    label,
                    now,
                ),
            )
        except sqlite3.IntegrityError as error:
            raise PortalError(_("That passkey was already added.")) from error


def rename(
    db: sqlite3.Connection, session: CurrentMember, passkey_id: int, label: str
) -> None:
    """Change what a member calls one of their passkeys."""
    db.execute(
        "UPDATE passkeys SET label = ? WHERE id = ? AND member_id = ?",
        (label, passkey_id, session.id),
    )


def remove(db: sqlite3.Connection, session: CurrentMember, passkey_id: int) -> None:
    """Remove a passkey, and sign out every other browser: one may have used it.

    Admins always keep one.
    """
    with transaction(db):
        is_admin, count = db.execute(
            "SELECT is_admin, (SELECT count(*) FROM passkeys"
            " WHERE member_id = members.id) FROM members WHERE id = ?",
            (session.id,),
        ).fetchone()
        if is_admin and count <= 1:
            raise PortalError(_("Admins need a passkey. Add another one first."))
        removed = db.execute(
            "DELETE FROM passkeys WHERE id = ? AND member_id = ?",
            (passkey_id, session.id),
        )
        if removed.rowcount != 1:
            raise PortalError(_("That passkey wasn't found."), 404)
        accounts.end_other_sessions(db, session)


def login_options(db: sqlite3.Connection, config: Config) -> str:
    """Start signing in. No username, so nothing reveals who has an account."""
    options = webauthn.generate_authentication_options(
        rp_id=config.hostname,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    _remember(db, options.challenge, None)
    return webauthn.options_to_json(options)


def log_in(db: sqlite3.Connection, config: Config, credential: dict[str, Any]) -> str:
    """Finish signing in and return the session token."""
    refused = PortalError(_("That passkey wasn't accepted."), 401)
    try:
        challenge = _spend_challenge(db, credential, None)
        credential_id = base64url_to_bytes(credential["rawId"])
        with transaction(db):
            passkey = db.execute(
                "SELECT passkeys.*, passkey_handle FROM passkeys"
                " JOIN members ON members.id = member_id"
                " WHERE credential_id = ? AND is_active",
                (credential_id,),
            ).fetchone()
            if passkey is None:
                raise refused
            handle = credential["response"].get("userHandle")
            if handle and base64url_to_bytes(handle) != passkey["passkey_handle"]:
                raise refused
            verified = webauthn.verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=config.hostname,
                expected_origin=config.origin,
                credential_public_key=passkey["public_key"],
                credential_current_sign_count=passkey["sign_count"],
                require_user_verification=True,
            )
            db.execute(
                "UPDATE passkeys SET sign_count = ?, last_used_at = ? WHERE id = ?",
                (verified.new_sign_count, int(time.time()), passkey["id"]),
            )
            return accounts.log_in_with_passkey(db, passkey["member_id"])
    except BAD_INPUT as error:
        raise refused from error
