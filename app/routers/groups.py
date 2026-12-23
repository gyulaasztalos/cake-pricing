"""Csoportok (Groups) — create + rename, NO delete (§3.1)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_session
from app.i18n import t
from app.models import PROTECTED_GROUP_NAMES, Group
from app.routers._helpers import get_or_404, posted_return_to, return_to, see_other_back
from app.services.hungarian import hu_order
from app.templating import templates

router = APIRouter()


def _all_groups(session: Session) -> list[Group]:
    return list(session.scalars(select(Group).order_by(hu_order(Group.name))))


@router.get("/groups", response_class=HTMLResponse)
def list_groups(request: Request, session: Session = Depends(get_session)):
    return templates.TemplateResponse(
        request, "groups/list.html", {"groups": _all_groups(session), "active_nav": "groups"}
    )


def _form(
    request: Request, group: Group | None, back: str, *, name: str = "", error: str | None = None
) -> HTMLResponse:
    ctx = {
        "group": group,
        "name": name or (group.name if group else ""),
        "protected": group is not None and group.name in PROTECTED_GROUP_NAMES,
        "error": error,
        "return_to": back,
    }
    return templates.TemplateResponse(
        request, "groups/form.html", ctx, status_code=422 if error else 200
    )


def _name_error(session: Session, name: str, group: Group | None) -> str | None:
    """Why the group cannot be called `name`, or None."""
    if not name:
        return t("groups.name_empty")
    if group is not None and name == group.name:
        return None
    if group is not None and group.name in PROTECTED_GROUP_NAMES:
        return t("groups.name_protected")
    taken = session.scalar(select(Group.id).where(Group.name == name))
    return t("groups.name_taken") if taken is not None else None


@router.get("/groups/new", response_class=HTMLResponse)
def new_group_form(request: Request):
    return _form(request, None, return_to(request, "/groups"))


@router.get("/groups/{group_id:int}/edit", response_class=HTMLResponse)
def edit_group_form(group_id: int, request: Request, session: Session = Depends(get_session)):
    return _form(request, get_or_404(session, Group, group_id), return_to(request, "/groups"))


@router.post("/groups")
def create_group(
    request: Request,
    name: str = Form(...),
    return_to: str = Form(""),
    session: Session = Depends(get_session),
):
    name = name.strip()
    if error := _name_error(session, name, None):
        back = posted_return_to(return_to, "/groups")
        return _form(request, None, back, name=name, error=error)
    # After every existing section: the default 0 would put it in front of Alap.
    last = session.scalar(select(func.max(Group.sort_order))) or 0
    session.add(Group(name=name, sort_order=last + 10))
    return see_other_back(session, return_to, "/groups")


@router.post("/groups/{group_id:int}")
def update_group(
    group_id: int,
    request: Request,
    name: str = Form(...),
    return_to: str = Form(""),
    session: Session = Depends(get_session),
):
    group = get_or_404(session, Group, group_id)
    name = name.strip()
    if error := _name_error(session, name, group):
        back = posted_return_to(return_to, "/groups")
        return _form(request, group, back, name=name, error=error)
    group.name = name
    return see_other_back(session, return_to, "/groups")
