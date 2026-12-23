"""Vásárlások — upload a receipt export, link articles to components once, review
and apply the price changes. Rules and rationale: app/services/purchases.py."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload
from starlette.datastructures import FormData

from app.config import settings
from app.db import get_session
from app.i18n import t
from app.models import Component, Group, PurchaseArticle, PurchaseLink
from app.routers._helpers import bearer_matches, decimal_hu, get_or_404, see_other
from app.services import (
    arfigyelo_match,
    price_sync,
    receipts_auchan,
    receipts_lidl,
    receipts_spar,
)
from app.services import purchases as svc
from app.services.hungarian import hu_order
from app.services.receipts import MAX_PDF_BYTES, Receipt, ReceiptFormatError, pdf_text
from app.templating import templates

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # a full multi-year lidl.hu history is ~6 MB
MAX_UPLOAD_FILES = 500  # a year of SPAR / Auchan receipts shared one PDF each


FeedData = tuple[dict[str, svc.FeedPack], dict[str, Decimal], arfigyelo_match.FeedIndex | None]


# Receipts arrive in bursts (the Shortcut sends them one by one), and the file takes
# seconds to download and read, so the last good read is kept for a while. Short,
# because the file is republished during the day. The lock makes parallel uploads
# wait for one read instead of each holding the parsed file in memory (256 Mi pod).
_FEED_TTL = 15 * 60.0  # seconds
_feed_lock = threading.Lock()
_feed_cached: tuple[float, FeedData] | None = None


def _feed_catalog() -> FeedData | None:
    """Today's árfigyelő: ids → packs, ids → trusted prices (the same median the
    daily sync writes) and the products searchable by name, or None when it
    cannot be read. Never fatal: the import still works, it just cannot tell
    which articles the sync covers. A failure is not kept: the next upload retries."""
    global _feed_cached
    with _feed_lock:
        if _feed_cached and time.monotonic() - _feed_cached[0] < _FEED_TTL:
            return _feed_cached[1]
        _feed_cached = None  # free the old one before reading the new
        try:
            data = price_sync.fetch_xlsx(settings.price_sync_url)
            index, feed = arfigyelo_match.read_feed(data)
        except Exception:
            logger.warning("purchase import: árfigyelő not reachable", exc_info=True)
            return None
        prices = {pid: price.value for pid, price in feed.items() if price.reliable}
        _feed_cached = (time.monotonic(), (index.catalog(), prices, index))
        return _feed_cached[1]


_BOOKMARKLET_SRC = Path(__file__).resolve().parent.parent / "static" / "js" / "lidl-export.js"


def bookmarklet_href() -> str:
    """lidl-export.js as a one-line javascript: URL, with the i18n texts filled in."""
    code = _BOOKMARKLET_SRC.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)  # the header comment
    for key in ("wrong_site", "since", "bad_date", "failed", "done"):
        code = code.replace(f"__{key.upper()}__", json.dumps(t(f"purchases.bm_{key}")))
    one_line = " ".join(part.strip() for part in code.splitlines() if part.strip())
    return "javascript:" + urllib.parse.quote(one_line, safe="")


ProposalRow = tuple[svc.PriceProposal | None, svc.MatchProposal | None]


def _proposal_rows(
    session: Session,
    price_props: list[svc.PriceProposal],
    match_props: list[svc.MatchProposal],
) -> list[ProposalRow]:
    by_component = {mp.component.id: mp for mp in match_props}
    rows: list[tuple[Component, ProposalRow]] = [
        (p.component, (p, by_component.pop(p.component.id, None))) for p in price_props
    ]
    rows += [(mp.component, (None, mp)) for mp in by_component.values()]
    position = svc.name_positions(session, [component for component, _ in rows])
    rows.sort(key=lambda r: position[r[0].id])
    return [row for _, row in rows]


def _page_ctx(request: Request, session: Session, weak: bool, q: str = "") -> dict:
    price_props, id_props = svc.proposals(session)
    components = svc.eligible_components(session)
    links = list(
        session.scalars(
            select(PurchaseLink)
            .options(selectinload(PurchaseLink.article), selectinload(PurchaseLink.component))
            .join(PurchaseLink.component)
            .order_by(hu_order(Component.name), PurchaseLink.id)
        )
    )
    # Per shop: the day to export (Lidl) or share (SPAR) receipts from next time.
    latest = dict(
        session.execute(
            select(PurchaseArticle.source, func.max(PurchaseArticle.last_purchase_at)).group_by(
                PurchaseArticle.source
            )
        ).all()  # a list of rows: dict() of the Result itself treats it as a mapping
    )
    return {
        "active_nav": "purchases",
        "bookmarklet": bookmarklet_href(),
        "price_props": price_props,
        "id_props": id_props,
        # One block per component: its receipt price proposal (if any) first, then
        # its árfigyelő name matches (if any) under it, sorted by component name.
        "proposal_rows": _proposal_rows(session, price_props, svc.match_proposals(session)),
        "suggestions": (
            svc.search_articles(session, q)
            if q.strip()
            else svc.link_suggestions(session, svc.WEAK_MATCH if weak else svc.STRONG_MATCH)
        ),
        "q": q.strip(),
        "groups": list(
            session.scalars(select(Group).order_by(Group.sort_order, hu_order(Group.name)))
        ),
        "units": svc.UNITS,
        "new_defaults": svc.new_component_defaults,
        "components": components,  # one shared copy (a <template>)
        "base_amounts": svc.base_amounts(session, [c.id for c in components]),
        # Shown beside the choice, so the chef sees what the link will reprice.
        "current": svc.current_prices(session, [c.id for c in components]),
        "default_pack": svc.default_pack,
        "links": links,
        "hidden": list(
            session.scalars(
                select(PurchaseArticle)
                .where(PurchaseArticle.ignored.is_(True))
                .order_by(hu_order(PurchaseArticle.name), PurchaseArticle.id)
            )
        ),
        "current_all": svc.current_prices(session, [ln.component_id for ln in links]),
        "latest": latest,
        "weak": weak,
        "strong": svc.STRONG_MATCH,
        "imported": request.query_params,
        "error": None,
    }


@router.get("/purchases", response_class=HTMLResponse)
def purchases_page(
    request: Request, weak: bool = False, q: str = "", session: Session = Depends(get_session)
):
    return templates.TemplateResponse(
        request, "purchases/index.html", _page_ctx(request, session, weak, q[:100])
    )


def _parse_pdf(raw: bytes) -> tuple[str, Receipt]:
    """One receipt PDF → (source, receipt): the shop is read from its text (an
    Auchan header, else it must be a MySPAR receipt), never from the file name."""
    text = pdf_text(raw)
    if receipts_auchan.recognises(text):
        return receipts_auchan.SOURCE, receipts_auchan.parse_text(text)
    return receipts_spar.SOURCE, receipts_spar.parse_text(text)


def _parse_file(raw: bytes) -> tuple[str, list[Receipt]]:
    """One uploaded file → (source, receipts), told apart by content, not by name
    or type (iOS shares a PDF under whatever name the app gave it)."""
    if raw.startswith(b"%PDF-"):
        source, receipt = _parse_pdf(raw)
        return source, [receipt]
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReceiptFormatError("neither a PDF nor a JSON file") from exc
    return receipts_lidl.SOURCE, list(receipts_lidl.parse_export(data))


@router.post("/purchases/import", response_class=HTMLResponse)
def import_file(
    request: Request,
    files: list[UploadFile] = File(...),
    session: Session = Depends(get_session),
):
    """Several files at once: lidl.hu exports (JSON), MySPAR and Auchan receipts (PDF).
    All or nothing — one unreadable file refuses the upload, naming it, so a
    half-imported batch never looks complete.

    A plain `def` on purpose: FastAPI runs it in the threadpool. It downloads
    and parses the árfigyelő XLSX (seconds) — on the event loop that would freeze
    every other request meanwhile."""
    by_source: dict[str, list[Receipt]] = {}
    budget = MAX_UPLOAD_BYTES
    current = ""
    try:
        if len(files) > MAX_UPLOAD_FILES:
            raise ReceiptFormatError("too many files")
        for upload in files:
            current = (upload.filename or "")[:100]
            raw = upload.file.read(budget + 1)
            budget -= len(raw)
            if budget < 0:
                raise ReceiptFormatError("upload too large")
            source, receipts = _parse_file(raw)
            by_source.setdefault(source, []).extend(receipts)
    except ReceiptFormatError as exc:
        logger.info("purchase import refused (%r): %s", current, exc)
        ctx = _page_ctx(request, session, weak=False)
        ctx["error"] = t("purchases.bad_file") + (f" ({current})" if current else "")
        return templates.TemplateResponse(request, "purchases/index.html", ctx, status_code=422)
    feed = _feed_catalog()
    result = svc.ImportResult(arfigyelo_checked=feed is not None)
    for source, receipts in by_source.items():
        result += svc.import_receipts(
            session,
            source,
            receipts,
            feed[0] if feed else None,
            feed[1] if feed else None,
            feed[2] if feed else None,
        )
    query = urllib.parse.urlencode(
        {
            "receipts": result.receipts,
            "new": result.new_articles,
            "updated": result.updated_articles,
            "unreconciled": result.unreconciled,
            "unreadable": result.unreadable,
            "unreadable_at": ", ".join(result.unreadable_at[:10]),
            "feed": int(result.arfigyelo_checked),
        }
    )
    return see_other(session, f"/purchases?{query}")


def _require_receipts_token(authorization: str | None = Header(None)) -> None:
    if not settings.receipts_token:
        raise HTTPException(status_code=503, detail="receipt upload disabled")
    if not bearer_matches(authorization, settings.receipts_token):
        raise HTTPException(status_code=401, detail="invalid token")


def _import_one_pdf(session: Session, raw: bytes) -> PlainTextResponse:
    """Parse + import one receipt PDF (MySPAR or Auchan) and COMMIT, then the text
    the Shortcut shows. Sync: the árfigyelő download takes seconds, so it runs in
    the threadpool."""
    try:
        source, receipt = _parse_pdf(raw)
    except ReceiptFormatError as exc:
        logger.info("receipt API refused a PDF: %s", exc)
        return PlainTextResponse(t("purchases.api_bad_file"), status_code=422)
    feed = _feed_catalog()
    result = svc.import_receipts(
        session,
        source,
        [receipt],
        feed[0] if feed else None,
        feed[1] if feed else None,
        feed[2] if feed else None,
    )
    session.commit()  # before the answer: the chef reads "done" as done
    lines = [
        t("purchases.imported") % (result.receipts, result.new_articles, result.updated_articles)
    ]
    if result.unreadable:
        lines.append(
            t("purchases.unreadable") % (result.unreadable, ", ".join(result.unreadable_at))
        )
    if result.unreconciled:
        lines.append(t("purchases.unreconciled") % result.unreconciled)
    if feed is None:
        lines.append(t("purchases.feed_unavailable"))
    lines.append(t("purchases.api_review"))
    return PlainTextResponse("\n".join(lines))


@router.post(
    "/api/purchases/receipts",
    response_class=PlainTextResponse,
    dependencies=[Depends(_require_receipts_token)],
)
async def import_receipt_api(request: Request, session: Session = Depends(get_session)):
    """One receipt PDF (MySPAR or Auchan) as the raw request body, from the chef's
    iOS Shortcut (the shop app's share sheet → the Shortcut). Token-gated: the
    Shortcut has no browser session, so its ingress route skips Authentik
    ("machines use tokens").

    Answers in plain text the Shortcut shows as-is. Same parser, same bounds
    (MAX_PDF_BYTES, the page limit) and same `import_receipts` as the upload page;
    the price changes still wait for the chef's review on /purchases."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_PDF_BYTES:
        return PlainTextResponse(t("purchases.api_too_large"), status_code=413)
    raw = bytearray()
    async for chunk in request.stream():  # bounded even without a Content-Length
        raw += chunk
        if len(raw) > MAX_PDF_BYTES:
            return PlainTextResponse(t("purchases.api_too_large"), status_code=413)
    return await run_in_threadpool(_import_one_pdf, session, bytes(raw))


_ID = re.compile(r"[0-9]{1,18}")
_MAX_PACK = Decimal("999999999")  # purchase_links.pack_amount is NUMERIC(12, 3)


def _id(raw: object) -> int | None:
    """A posted id, or None for anything that is not a plain positive integer."""
    text = raw if isinstance(raw, str) else ""
    return int(text) if _ID.fullmatch(text) else None


def _pack(raw: object) -> Decimal | None:
    """A posted pack size (Hungarian decimal comma), or None if unusable."""
    value = decimal_hu(raw) if isinstance(raw, str) else None
    if value is None or not value.is_finite() or not 0 < value <= _MAX_PACK:
        return None
    value = value.quantize(Decimal("0.001"))
    return value if value > 0 else None  # 0,0001 rounds to 0: refused, not stored


_MAX_NAME = 200


async def _posted_form(request: Request) -> FormData:
    """The submitted form, for a route whose field names are not fixed. Read here so
    the route itself stays a plain `def`, off the event loop."""
    return await request.form()


@router.post("/purchases/links")
def save_links(form: FormData = Depends(_posted_form), session: Session = Depends(get_session)):
    """One row per listed article: component_<id> + pack_<id>, or ignore_<id>, or
    component_<id>=new + newname_/newgroup_/newunit_<id> to create the component.
    Rows left empty are skipped; an unusable row is skipped AND reported."""
    eligible = {c.id: c for c in svc.eligible_components(session)}
    groups = {g.id for g in session.scalars(select(Group))}
    linked = created = skipped = hidden = 0
    for raw_id in form.getlist("article"):
        article_id = _id(raw_id)
        article = session.get(PurchaseArticle, article_id) if article_id else None
        if article is None or article.links:
            continue  # unknown, or linked meanwhile (another tab)
        if form.get(f"ignore_{article.id}"):
            article.ignored = True
            hidden += 1
            continue
        choice = form.get(f"component_{article.id}")
        pack = _pack(form.get(f"pack_{article.id}"))
        if choice == "new":
            name = str(form.get(f"newname_{article.id}") or "").strip()[:_MAX_NAME]
            group_id = _id(form.get(f"newgroup_{article.id}"))
            unit = str(form.get(f"newunit_{article.id}") or "")
            if group_id is None or group_id not in groups or not name:
                skipped += 1  # reported: the chef asked for it, so silence would lie
                continue
            if unit not in svc.UNITS or pack is None:
                skipped += 1
                continue
            svc.create_component(
                session, article, name=name, group_id=group_id, unit=unit, pack=pack
            )
            created += 1
            continue
        component_id = _id(choice)
        component = eligible.get(component_id) if component_id else None
        if component is None:
            continue  # "nem rendelem össze": left for later
        if pack is None:
            skipped += 1  # a component without a usable pack size: reported, not guessed
            continue
        # "1" only while the pack field still holds the form's guess (the JS clears
        # it on any edit); a guessed pack keeps its price proposals unticked.
        guessed = form.get(f"guess_{article.id}") == "1"
        svc.link(session, article, component, pack, guessed=guessed)
        linked += 1
    query = urllib.parse.urlencode(
        {"linked": linked, "created": created, "skipped": skipped, "hidden": hidden}
    )
    return see_other(session, f"/purchases?{query}#suggestions")


_MAX_PRODUCT_ID = 64  # the feed's ids are EANs or 'chain-<number>'


def _picked(raw: list[str]) -> dict[int, str]:
    """'<component id>:<product id>' per chosen feed product; '' (none of
    these) and anything malformed are dropped. Only an id the server itself
    offered for that component is applied (`svc.apply` re-derives the options)."""
    out: dict[int, str] = {}
    for value in raw:
        component, sep, product = value.partition(":")
        component_id = _id(component)
        if sep and component_id is not None and 0 < len(product) <= _MAX_PRODUCT_ID:
            out[component_id] = product
    return out


@router.post("/purchases/apply")
def apply_proposals(
    price: list[int] = Form(default=[]),
    setid: list[int] = Form(default=[]),
    match: list[str] = Form(default=[]),
    session: Session = Depends(get_session),
):
    changed, ids = svc.apply(session, set(price), set(setid), _picked(match))
    return see_other(session, f"/purchases?applied={changed}&ids={ids}")


@router.post("/purchases/articles/{article_id:int}/unhide")
def unhide_article(article_id: int, session: Session = Depends(get_session)):
    """Undo "elrejtés (nem alapanyag)": the article is offered for linking again
    (in the suggestions if it resembles a component, and always via search)."""
    get_or_404(session, PurchaseArticle, article_id).ignored = False
    return see_other(session, f"/purchases?unhidden={article_id}#hidden")


@router.post("/purchases/links/{link_id:int}/delete")
def delete_link(link_id: int, session: Session = Depends(get_session)):
    session.delete(get_or_404(session, PurchaseLink, link_id))
    return see_other(session, "/purchases")


@router.post("/purchases/links/{link_id:int}/pack")
def update_pack(link_id: int, pack: str = Form(""), session: Session = Depends(get_session)):
    link = get_or_404(session, PurchaseLink, link_id)
    value = _pack(pack)
    if value is not None:
        link.pack_amount = value
        link.pack_guessed = False  # the chef has now looked at it
    return see_other(session, "/purchases")
