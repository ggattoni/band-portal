"""What admins can do with accounts."""

import sqlite3
from typing import Annotated, NamedTuple

from fastapi import APIRouter, Form, Request
from starlette.responses import Response

from band_portal import accounts
from band_portal.accounts import CurrentMember
from band_portal.config import Config
from band_portal.errors import PortalError
from band_portal.web.dependencies import (
    FORM_TIME,
    Admin,
    Db,
    FreshAdmin,
    RowId,
    Settings,
    is_fresh,
)
from band_portal.web.responses import member_page, see

router = APIRouter()


class NewLink(NamedTuple):
    """A one-time link to show once."""

    url: str
    label: str = ""
    reset: bool = False


def members_page(
    request: Request,
    db: sqlite3.Connection,
    session: CurrentMember,
    error: PortalError | None = None,
    *,
    new_link: NewLink | None = None,
    typed_label: str = "",
) -> Response:
    """Show the members and open invites, and a link that was just made."""
    context = {
        "fresh": is_fresh(session, FORM_TIME),
        "members": accounts.list_members(db),
        "invites": accounts.list_invites(db),
        "new_link": new_link,
        "typed_label": typed_label,
    }
    return member_page(request, db, session, "members.html", context, error)


def link_url(config: Config, token: str) -> str:
    return f"{config.origin}/link/{token}"


@router.get("/members")
def members(request: Request, db: Db, session: Admin) -> Response:
    return members_page(request, db, session)


@router.post("/members/invite")
def invite(
    request: Request,
    db: Db,
    config: Settings,
    session: FreshAdmin,
    label: Annotated[str, Form()] = "",
) -> Response:
    try:
        label = accounts.clean_label(label)
    except PortalError as error:
        return members_page(request, db, session, error, typed_label=label)
    url = link_url(config, accounts.invite(db, session, label))
    return members_page(request, db, session, new_link=NewLink(url, label))


@router.post("/members/invites/{link_id}/cancel")
def cancel_invite(db: Db, session: FreshAdmin, link_id: RowId) -> Response:
    accounts.cancel_invite(db, session, link_id)
    return see("/members?done=members")


@router.post("/members/{member_id}/reset")
def reset(
    request: Request,
    db: Db,
    config: Settings,
    session: FreshAdmin,
    member_id: RowId,
) -> Response:
    url = link_url(config, accounts.reset_link(db, session, member_id))
    return members_page(request, db, session, new_link=NewLink(url, reset=True))


@router.post("/members/{member_id}/admin")
def set_admin(
    request: Request,
    db: Db,
    session: FreshAdmin,
    member_id: RowId,
    value: Annotated[bool, Form()],
) -> Response:
    try:
        accounts.set_admin(db, session, member_id, value)
    except PortalError as error:
        return members_page(request, db, session, error)
    return see("/members?done=members")


@router.post("/members/{member_id}/active")
def set_active(
    db: Db, session: FreshAdmin, member_id: RowId, value: Annotated[bool, Form()]
) -> Response:
    accounts.set_active(db, session, member_id, value)
    return see("/members?done=members")
