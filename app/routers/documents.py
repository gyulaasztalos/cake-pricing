"""Címke (sticker) and Gyártmánylap (production sheet) PDFs.

Both buttons sit at the bottom of the offer form and SUBMIT that form here
(``formaction`` + ``formtarget=_blank``), so the PDF reflects exactly what is on
screen — unsaved edits included — and works for a not-yet-saved offer too. The
endpoints only READ: nothing is written, so there is no commit/redirect.

The heavy lifting (ingredient ordering, sandboxed templating, escaping, PDF) is
in app/services/documents.py.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from markupsafe import Markup
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import AppSettings, Customer
from app.routers.offers import _parse_lines, _parse_portions
from app.services import documents as doc_svc
from app.services.calendar import local_today
from app.templating import templates

router = APIRouter()

# Sticker font sizes tried, largest first, until the text fits on one label.
LABEL_FONT_SIZES = [x / 2 for x in range(20, 7, -1)]  # 10pt … 4pt


def _settings(session: Session) -> AppSettings:
    row = session.get(AppSettings, 1)
    return row if row is not None else AppSettings(id=1, label_width_mm=100, label_height_mm=70)


def _due(value: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value.strip()) if value.strip() else None
    except ValueError:
        return None


def _customer_name(session: Session, raw: str) -> str | None:
    try:
        customer = session.get(Customer, int(raw))
    except ValueError:
        return None  # blank or the "__new__" sentinel of the picker
    return customer.name if customer else None


def _pdf(content: bytes, filename: str) -> Response:
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


def _render(
    request: Request,
    session: Session,
    *,
    source: str,
    form: dict[str, str],
    component_id: list[str],
    amount: list[str],
    make_pdf: Callable[[Markup], bytes],
    filename: str,
) -> Response:
    facts = doc_svc.OfferFacts(
        theme=form["theme"].strip() or None,
        flavor=form["flavor"].strip() or None,
        sponge=form["sponge"].strip() or None,
        portions=_parse_portions(form["portions"]),
        customer=_customer_name(session, form["customer_id"]),
        due_date=_due(form["due_date"]),
    )
    ingredients, groups = doc_svc.collect(session, _parse_lines(component_id, amount))
    try:
        body = doc_svc.render_body(source, facts, ingredients, groups, today=local_today())
    except doc_svc.DocumentTemplateError as exc:
        return templates.TemplateResponse(
            request,
            "documents/error.html",
            {"active_nav": "settings", "error": str(exc)},
            status_code=422,
        )
    return _pdf(make_pdf(body), filename)


@router.post("/offers/label.pdf")
def label_pdf(
    request: Request,
    customer_id: str = Form(""),
    theme: str = Form(""),
    sponge: str = Form(""),
    flavor: str = Form(""),
    portions: str = Form(""),
    due_date: str = Form(""),
    component_id: list[str] = Form(default=[]),
    amount: list[str] = Form(default=[]),
    session: Session = Depends(get_session),
):
    cfg = _settings(session)

    def make_pdf(body: Markup) -> bytes:
        def page(size: float) -> str:
            return templates.get_template("documents/label.html").render(
                body=body,
                width=cfg.label_width_mm,
                height=cfg.label_height_mm,
                font_size=size,
            )

        return doc_svc.html_to_single_page_pdf(page, LABEL_FONT_SIZES)

    return _render(
        request,
        session,
        source=cfg.label_template or doc_svc.DEFAULT_LABEL_TEMPLATE,
        form={
            "customer_id": customer_id,
            "theme": theme,
            "sponge": sponge,
            "flavor": flavor,
            "portions": portions,
            "due_date": due_date,
        },
        component_id=component_id,
        amount=amount,
        make_pdf=make_pdf,
        filename="cimke.pdf",
    )


@router.post("/offers/production-sheet.pdf")
def production_sheet_pdf(
    request: Request,
    customer_id: str = Form(""),
    theme: str = Form(""),
    sponge: str = Form(""),
    flavor: str = Form(""),
    portions: str = Form(""),
    due_date: str = Form(""),
    component_id: list[str] = Form(default=[]),
    amount: list[str] = Form(default=[]),
    session: Session = Depends(get_session),
):
    cfg = _settings(session)

    def make_pdf(body: Markup) -> bytes:
        html = templates.get_template("documents/production_sheet.html").render(body=body)
        return doc_svc.html_to_pdf(html)

    return _render(
        request,
        session,
        source=cfg.production_sheet_template or doc_svc.DEFAULT_PRODUCTION_SHEET_TEMPLATE,
        form={
            "customer_id": customer_id,
            "theme": theme,
            "sponge": sponge,
            "flavor": flavor,
            "portions": portions,
            "due_date": due_date,
        },
        component_id=component_id,
        amount=amount,
        make_pdf=make_pdf,
        filename="gyartmanylap.pdf",
    )
