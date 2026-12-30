"""A member's own account."""

import sqlite3
from typing import Annotated, Any, NamedTuple

from fastapi import APIRouter, Body, Depends, Form, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from band_portal import accounts, i18n, passkeys
from band_portal.accounts import CurrentMember
from band_portal.errors import PortalError
from band_portal.web.dependencies import (
    FORM_TIME,
    Db,
    FreshSession,
    RowId,
    Session,
    Settings,
    is_fresh,
    sent,
)
from band_portal.web.responses import member_page, see

router = APIRouter()


class InstrumentsForm(NamedTuple):
    """What the instruments form holds."""

    chosen: list[str]
    other: str


class RenameForm(NamedTuple):
    """A new name for a passkey that was refused."""

    passkey_id: int
    label: str


def account_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    error: PortalError | None = None,
    *,
    instruments: InstrumentsForm | None = None,
    rename: RenameForm | None = None,
) -> Response:
    """Show a member's own account, with what a refused form held put back."""
    if instruments is None:
        saved = accounts.instruments(db, session.id)
        custom = [name for name in saved if name not in accounts.INSTRUMENTS]
        instruments = InstrumentsForm(saved, ", ".join(custom))
    context = {
        "fresh": is_fresh(session, FORM_TIME),
        "built_in": accounts.INSTRUMENTS,
        "instruments": instruments,
        "rename": rename,
        "passkeys": passkeys.list_passkeys(db, session.id),
        "max_passkeys": passkeys.MAX_PASSKEYS,
        "languages": i18n.LANGUAGES,
    }
    return member_page(request, db, session, "account.html", context, error)


@router.post("/logout")
def logout(request: Request, db: Db, config: Settings, _: Session) -> Response:
    accounts.end_session(db, request.cookies[config.cookie])
    response = see("/login")
    response.delete_cookie(config.cookie, secure=config.secure, httponly=True)
    return response


@router.get("/account")
def account(request: Request, db: Db, session: Session) -> Response:
    return account_page(request, db, session)


@router.post("/account/instruments")
def instruments(
    request: Request,
    db: Db,
    session: Session,
    chosen: Annotated[list[str], Form(default_factory=list)],
    other: Annotated[str, Depends(sent("other"))],
) -> Response:
    try:
        accounts.set_instruments(db, session.id, chosen, other)
    except PortalError as error:
        return account_page(
            request, db, session, error, instruments=InstrumentsForm(chosen, other)
        )
    return see("/account?done=instruments")


@router.post("/account/language")
def language(
    request: Request, db: Db, session: Session, language: Annotated[str, Form()]
) -> Response:
    try:
        accounts.set_language(db, session.id, language)
    except PortalError as error:
        return account_page(request, db, session, error)
    return see("/account?done=language")


@router.post("/account/password")
def password(
    request: Request,
    db: Db,
    session: FreshSession,
    password: Annotated[str, Form()],
) -> Response:
    try:
        kept = accounts.change_password(db, session, password)
    except PortalError as error:
        return account_page(request, db, session, error)
    # A passkey added by whoever knew the old password would still work.
    return see(f"/account?done={'password-only' if kept else 'password'}")


@router.post("/account/sign-out-others")
def sign_out_others(db: Db, session: Session) -> Response:
    accounts.end_other_sessions(db, session)
    return see("/account?done=others")


@router.post("/passkeys/add/options")
def add_options(db: Db, config: Settings, session: FreshSession) -> Response:
    return Response(
        passkeys.registration_options(db, config, session),
        media_type="application/json",
    )


@router.post("/passkeys/add")
def add_passkey(
    db: Db,
    config: Settings,
    session: FreshSession,
    credential: Annotated[dict[str, Any], Body()],
    label: Annotated[str, Body()] = "",
) -> Response:
    label = accounts.clean_label(label)
    passkeys.register(db, config, session, credential, label)
    return JSONResponse({})


@router.post("/account/passkeys/{passkey_id}/rename")
def rename_passkey(
    request: Request,
    db: Db,
    session: FreshSession,
    passkey_id: RowId,
    label: Annotated[str, Depends(sent("label"))],
) -> Response:
    try:
        passkeys.rename(db, session, passkey_id, accounts.clean_label(label))
    except PortalError as error:
        form = RenameForm(passkey_id, label)
        return account_page(request, db, session, error, rename=form)
    return see("/account?done=renamed")


@router.post("/account/passkeys/{passkey_id}/remove")
def remove_passkey(
    request: Request, db: Db, session: FreshSession, passkey_id: RowId
) -> Response:
    try:
        passkeys.remove(db, session, passkey_id)
    except PortalError as error:
        return account_page(request, db, session, error)
    return see("/account?done=removed")
