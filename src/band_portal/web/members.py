"""What admins can do with accounts."""

import sqlite3
from typing import Annotated, NamedTuple

from fastapi import APIRouter, Form, Request
from starlette.responses import Response

from band_portal import accounts
from band_portal.accounts import AccountError, CurrentMember
from band_portal.config import Config
from band_portal.web.dependencies import (
    FORM_TIME,
    Admin,
    Db,
    FreshAdmin,
    Settings,
    is_fresh,
)
from band_portal.web.responses import notice, see, templates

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
    error: AccountError | None = None,
    *,
    new_link: NewLink | None = None,
    typed_label: str = "",
) -> Response:
    """Show the members and open invites, and a link that was just made."""
    context = {
        "me": session,
        "fresh": is_fresh(session, FORM_TIME),
        "members": accounts.list_members(db),
        "invites": accounts.list_invites(db),
        "notice": notice(request),
        "error": error and error.message,
        "new_link": new_link,
        "typed_label": typed_label,
    }
    status = error.status if error else 200
    return templates.TemplateResponse(request, "members.html", context, status)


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
    except AccountError as error:
        return members_page(request, db, session, error, typed_label=label)
    url = link_url(config, accounts.invite(db, session.id, label))
    return members_page(request, db, session, new_link=NewLink(url, label))


@router.post("/members/invites/{link_id}/cancel")
def cancel_invite(db: Db, session: FreshAdmin, link_id: int) -> Response:
    accounts.cancel_invite(db, session.id, link_id)
    return see("/members?done=members")


@router.post("/members/{member_id}/reset")
def reset(
    request: Request,
    db: Db,
    config: Settings,
    session: FreshAdmin,
    member_id: int,
) -> Response:
    url = link_url(config, accounts.reset_link(db, session.id, member_id))
    return members_page(request, db, session, new_link=NewLink(url, reset=True))


@router.post("/members/{member_id}/admin")
def set_admin(
    db: Db, session: FreshAdmin, member_id: int, value: Annotated[bool, Form()]
) -> Response:
    accounts.set_admin(db, session.id, member_id, value)
    return see("/members?done=members")


@router.post("/members/{member_id}/active")
def set_active(
    db: Db, session: FreshAdmin, member_id: int, value: Annotated[bool, Form()]
) -> Response:
    accounts.set_active(db, session.id, member_id, value)
    return see("/members?done=members")
