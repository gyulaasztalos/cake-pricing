"""Small shared helpers for routers."""

from __future__ import annotations

import hmac
import re
from decimal import Decimal
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AppSettings, Base


def bearer_matches(authorization: str | None, token: str) -> bool:
    """True if the Authorization header is exactly `Bearer <token>` (constant time).

    Compared as bytes: hmac.compare_digest raises TypeError on non-ASCII str,
    which would surface as a 500 instead of a clean 401."""
    got = authorization.encode("utf-8", "ignore") if authorization else b""
    return hmac.compare_digest(got, f"Bearer {token}".encode())


# Dot-grouped thousands: "45.000", "1.234.567".
_DOT_GROUPS = re.compile(r"[+-]?[1-9][0-9]{0,2}(?:\.[0-9]{3})+")
_PLAIN = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)")
# Every column is NUMERIC(12, 2) or (12, 3); past this the database raises instead.
_MAX_NUMBER = Decimal(999_999_999)


def _number_hu(raw: str | None, *, money: bool) -> Decimal | None:
    # str.split() drops every run of Unicode whitespace (regular, non-breaking and
    # narrow non-breaking space alike).
    text = "".join((raw or "").split())
    whole, comma, fraction = text.partition(",")
    grouped = _DOT_GROUPS.fullmatch(whole) is not None
    if comma:
        # With a decimal comma present, a dot can only separate thousands.
        text = f"{whole.replace('.', '') if grouped else whole}.{fraction}"
    elif grouped and (money or whole.count(".") > 1):
        text = whole.replace(".", "")
    # The strict pattern also keeps out what Decimal() would accept: NaN, Infinity,
    # 1e30, 1_000.
    if not _PLAIN.fullmatch(text):
        return None
    value = Decimal(text)
    return value if abs(value) < _MAX_NUMBER else None


def decimal_hu(raw: str | None) -> Decimal | None:
    """Parse a QUANTITY or a percent in Hungarian notation — decimal comma, space
    or dot thousands: '2,5', '1 000', '1.234,50'. None on blank or garbage.

    A lone '1.125' stays 1.125: amounts have three decimals and are shown with a
    dot, so what the form printed must read back as the same number.

    `parseHu` in offer-form.js mirrors this and `money_hu`; the two are pinned to
    each other by tests/test_hungarian_numbers.py."""
    return _number_hu(raw, money=False)


def money_hu(raw: str | None) -> Decimal | None:
    """Parse a FORINT value. As decimal_hu, but '45.000' is forty-five thousand:
    money has at most two decimals, so three digits after a dot are thousands."""
    return _number_hu(raw, money=True)


def see_other(session: Session, url: str) -> RedirectResponse:
    """Commit, then 303-redirect (Post/Redirect/Get).

    The commit MUST happen before the redirect is sent: get_session commits in
    its post-yield teardown, i.e. AFTER the response, so on a slow host the
    browser can follow the 303 and GET the list before the write has landed —
    rendering stale data (read-after-write race). Committing here makes the
    write durable before the client is told to fetch the list.
    """
    session.commit()
    return RedirectResponse(url=url, status_code=303)


def _safe_path(raw: str | None, same_host: str | None) -> str | None:
    """Reduce `raw` (a relative path, or a same-origin absolute URL) to a safe
    in-app `path[?query]`, or None. Guards against open redirects: a foreign
    host, a non-http scheme, a protocol-relative `//`, a `\\`, or anything not
    rooted at a single `/` is rejected. Pass same_host=None to accept relative
    paths only (used for the value posted back from a form)."""
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme and parts.scheme not in ("http", "https"):
        return None
    if parts.netloc and parts.netloc != same_host:
        return None
    path = parts.path
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        return None
    return f"{path}?{parts.query}" if parts.query else path


def return_to(request: Request, fallback: str) -> str:
    """Where a form's Save/Cancel should go back to: an explicit `?next=`, else
    the page that linked here (Referer), else `fallback`. Same-origin only, so
    it can never become an open redirect. Threaded through the form as a hidden
    field so it survives the POST."""
    host = request.url.netloc
    return (
        _safe_path(request.query_params.get("next"), host)
        or _safe_path(request.headers.get("referer"), host)
        or fallback
    )


def posted_return_to(posted: str, fallback: str) -> str:
    """The form's posted return_to, re-validated, else fallback. The genuine value
    is always a relative path (produced by return_to())."""
    return _safe_path(posted, None) or fallback


def see_other_back(session: Session, posted: str, fallback: str) -> RedirectResponse:
    """Commit + 303 to where the form was opened from (see posted_return_to)."""
    return see_other(session, posted_return_to(posted, fallback))


def get_or_404[M: Base](session: Session, model: type[M], pk: int) -> M:
    """Fetch a row by primary key or raise 404.

    Centralizes the "row may not exist" guard so handlers can access attributes
    without a None-deref (a bad/stale id returns a clean 404, not a 500).
    """
    obj = session.get(model, pk)
    if obj is None:
        raise HTTPException(status_code=404, detail=f"{model.__name__} {pk} not found")
    return obj


def default_profit_pct(session: Session) -> Decimal:
    """The chef-configured default business profit % for a NEW offer.

    Read from the app_settings singleton (Beállítások). Falls back to the env
    default if the row is somehow missing, so the form never breaks.
    """
    row = session.get(AppSettings, 1)
    return row.default_profit_pct if row else settings.default_profit_pct


def set_default_profit_pct(session: Session, value: Decimal) -> None:
    """Persist the default; creates the singleton row if it is absent."""
    row = session.get(AppSettings, 1)
    if row is None:
        row = AppSettings(id=1, default_profit_pct=value)
        session.add(row)
    else:
        row.default_profit_pct = value


def parse_lines(component_ids: list[str], amounts: list[str]) -> list[tuple[int, Decimal]]:
    """Zip the parallel form arrays into (component_id, amount) pairs.

    Skips blank/invalid rows so a stray empty picker never breaks a save. A blank
    amount counts as 0; a negative amount is dropped (the input has no native
    min once it accepts commas, so guard it here).
    """
    pairs: list[tuple[int, Decimal]] = []
    for cid, amt in zip(component_ids, amounts, strict=False):
        if not cid:
            continue
        amount = Decimal("0") if not (amt or "").strip() else decimal_hu(amt)
        if amount is None or amount < 0:
            continue
        try:
            pairs.append((int(cid), amount))
        except ValueError:
            continue
    return pairs


def parse_portions(value: str) -> int | None:
    """Slice count (Szelet) from the form: a positive int, else None. Optional
    here — unlike the customer-facing form, the chef may leave it empty."""
    try:
        portions = int(value.strip())
    except AttributeError, ValueError:
        return None
    return portions if 1 <= portions <= 500 else None
