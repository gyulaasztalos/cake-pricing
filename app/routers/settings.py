"""Beállítások (Settings) — DB export/import (versioned JSON bundle, §5.2), the
default profit %, and the Címke / Gyártmánylap templates + sticker size."""

from __future__ import annotations

import datetime as dt
import logging

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.db import get_session
from app.i18n import t
from app.models import AppSettings
from app.routers import calendar as calendar_router
from app.routers._helpers import (
    decimal_hu,
    default_profit_pct,
    see_other,
    set_default_profit_pct,
)
from app.services import documents as doc_svc
from app.services import portability
from app.templating import templates

router = APIRouter()
logger = logging.getLogger(__name__)


LABEL_MM_RANGE = (20, 300)  # mirrors app_settings_label_size_check (migration 0010)


def _app_settings(session: Session) -> AppSettings:
    """The singleton row; created on demand so a save never fails on its absence."""
    row = session.get(AppSettings, 1)
    if row is None:
        row = AppSettings(id=1, default_profit_pct=default_profit_pct(session))
        session.add(row)
        session.flush()
    return row


def _documents_ctx(row: AppSettings | None) -> dict:
    """Form values: the saved template, or the built-in default when none is saved."""
    return {
        "label_template": (row.label_template if row else None) or doc_svc.DEFAULT_LABEL_TEMPLATE,
        "production_sheet_template": (row.production_sheet_template if row else None)
        or doc_svc.DEFAULT_PRODUCTION_SHEET_TEMPLATE,
        "label_width_mm": row.label_width_mm if row else 100,
        "label_height_mm": row.label_height_mm if row else 70,
        "document_errors": {},
        "template_help": doc_svc.TEMPLATE_HELP,
    }


def _page_ctx(request: Request, session: Session) -> dict:
    # The .ics subscription URL lives here (not on the Naptár page) — it is a
    # one-time setup step, and the URL embeds the secret feed token.
    return {
        "active_nav": "settings",
        "calendar_feed_url": calendar_router.feed_url(request),
        "default_profit_pct": default_profit_pct(session),
        "imported": request.query_params.get("imported") == "1",
        "import_error": None,
        **_documents_ctx(session.get(AppSettings, 1)),
    }


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, session: Session = Depends(get_session)):
    return templates.TemplateResponse(request, "settings/index.html", _page_ctx(request, session))


def _normalise_template(raw: str, default: str) -> str | None:
    """Store NULL for "the default" (blank, or unchanged) so later improvements to
    the built-in text still reach an install that never customised it."""
    text = raw.replace("\r\n", "\n").strip()
    if not text or text == default.strip():
        return None
    return text + "\n"


def _mm(raw: str, field: str, errors: dict[str, str]) -> int:
    lo, hi = LABEL_MM_RANGE
    try:
        value = int(raw.strip())
    except ValueError:
        value = 0
    if not lo <= value <= hi:
        errors[field] = t("settings.label_size_error", lo=lo, hi=hi)
    return value


@router.post("/settings/documents", response_class=HTMLResponse)
def save_documents(
    request: Request,
    label_template: str = Form(""),
    production_sheet_template: str = Form(""),
    label_width_mm: str = Form(""),
    label_height_mm: str = Form(""),
    session: Session = Depends(get_session),
):
    """Save the Címke / Gyártmánylap templates and the sticker size.

    A template that does not even parse is refused with the page re-rendered
    (422, the chef's text kept), never saved — otherwise the error would only
    surface later, in the new tab, when a cake is waiting for its label.
    """
    errors: dict[str, str] = {}
    for field, source in (
        ("label_template", label_template),
        ("production_sheet_template", production_sheet_template),
    ):
        try:
            doc_svc.validate_template(source)
        except doc_svc.DocumentTemplateError as exc:
            errors[field] = str(exc)
    width = _mm(label_width_mm, "label_width_mm", errors)
    height = _mm(label_height_mm, "label_height_mm", errors)
    if errors:
        ctx = _page_ctx(request, session)
        ctx.update(
            label_template=label_template,
            production_sheet_template=production_sheet_template,
            label_width_mm=label_width_mm,
            label_height_mm=label_height_mm,
            document_errors=errors,
        )
        return templates.TemplateResponse(request, "settings/index.html", ctx, status_code=422)

    row = _app_settings(session)
    row.label_template = _normalise_template(label_template, doc_svc.DEFAULT_LABEL_TEMPLATE)
    row.production_sheet_template = _normalise_template(
        production_sheet_template, doc_svc.DEFAULT_PRODUCTION_SHEET_TEMPLATE
    )
    row.label_width_mm = width
    row.label_height_mm = height
    return see_other(session, "/settings#documents")


@router.post("/settings/profit")
def save_default_profit(
    default_profit_pct: str = Form(""),
    session: Session = Depends(get_session),
):
    """Set the profit % prefilled on NEW offers. Existing offers are untouched —
    their % is derived from the price they already have (it is never stored)."""
    value = decimal_hu(default_profit_pct)
    if value is not None and abs(value) < 100_000:  # NUMERIC(7, 2)
        set_default_profit_pct(session, value)
    return see_other(session, "/settings")


@router.get("/settings/export")
def export_data(session: Session = Depends(get_session)):
    now = dt.datetime.now(dt.UTC)
    payload = portability.export_json(session, exported_at=now.isoformat())
    filename = f"cake-pricing-export-{now:%Y%m%d-%H%M%S}.json"
    return Response(
        content=payload,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/settings/import", response_class=HTMLResponse)
def import_data(
    request: Request, file: UploadFile = File(...), session: Session = Depends(get_session)
):
    """REPLACE the whole database with a backup. All or nothing: any problem with
    the file rolls everything back and says so on the page.

    A plain `def` on purpose (threadpool): a restore takes seconds and would freeze
    every other request on the event loop."""
    try:
        portability.import_json(session, file.file.read(), replace=True)
    except portability.BundleError as exc:
        session.rollback()
        # No traceback: a database error would print customer data into the log.
        logger.warning("backup import refused: %s", exc)
        ctx = _page_ctx(request, session)
        ctx["import_error"] = t("settings.import_error")
        return templates.TemplateResponse(request, "settings/index.html", ctx, status_code=422)
    return see_other(session, "/settings?imported=1")
