"""Vásárlások — refresh component prices from the chef's own purchase receipts.

The árfigyelő sync prices only the components that carry a Termék azonosító,
and the árfigyelő covers a fixed basket of basic products. Everything else
(mascarpone, chocolate, fondant, gelatine…) would drift. This module fills that
gap from receipt exports the chef uploads: lidl.hu (receipts_lidl.py), MySPAR
PDFs (receipts_spar.py) and Auchan PDFs (receipts_auchan.py); other shops plug
in as further sources.

Rules (owner's decisions, 2026-12-07):
  * ONE price source per component. A component WITH a Termék azonosító belongs
    to the árfigyelő sync; receipts never touch its price.
  * When a linked article is itself published by the árfigyelő (Lidl:
    'lidl-<article no>'), the import proposes setting that id on the component,
    which hands the component over to the daily sync.
  * The LATEST purchase among a component's linked articles sets the price, and
    only if it is newer than the component's current price (a manual price the
    chef typed after that purchase wins).
  * The SHELF price (before coupons) is used where the receipt prints one (Lidl,
    Auchan, the SPAR szupermarket). The older SPAR layout prints only the price
    paid; its sale prices meet the ±50% review rule.
  * A name-identified article (SPAR, Auchan) seen at two different shelf prices
    on ONE receipt is two products under one cut name: that receipt prices
    neither, rather than pick one.
  * Nothing is applied by the upload itself: the chef reviews the proposals and
    one Save applies the ticked ones. A 3x jump either way is unticked by default.
  * No receipt is stored — only one row per article (purchase_articles).
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from difflib import SequenceMatcher
from functools import lru_cache
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Component, ComponentPrice, PurchaseArticle, PurchaseLink
from app.services import price_sync
from app.services.hungarian import hu_order
from app.services.receipts import Receipt, to_decimal

if TYPE_CHECKING:  # the matcher imports this module's pack helpers
    from app.services.arfigyelo_match import FeedIndex

# Unticked by default beyond ±50%. Tighter than the árfigyelő's 3x: on the real
# history, genuine shelf-price moves were -25%..+7%, while a wrong pack (a
# multipack linked as a single, 250 g vs 100 g) lands at 2x — which 3x misses.
SUSPICIOUS_RATIO = Decimal("1.5")
_LOCAL_TZ = ZoneInfo("Europe/Budapest")
STRONG_MATCH = 0.85
WEAK_MATCH = 0.6


# --- importing receipts ------------------------------------------------------


@dataclass
class ImportResult:
    receipts: int = 0
    lines: int = 0
    new_articles: int = 0
    updated_articles: int = 0
    unreconciled: int = 0  # receipts whose lines do not add up (parser drift alarm)
    unreadable: int = 0  # receipts with rows of an unseen layout: nothing imported
    unreadable_at: list[str] = field(default_factory=list)  # their local times
    arfigyelo_checked: bool = False

    def __iadd__(self, other: ImportResult) -> ImportResult:
        """Totals over several sources (one upload may hold Lidl, SPAR and Auchan files)."""
        for name in ("receipts", "lines", "new_articles", "updated_articles"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.unreconciled += other.unreconciled
        self.unreadable += other.unreadable
        self.unreadable_at += other.unreadable_at
        return self


FeedPack = tuple[Decimal, str] | None


def arfigyelo_catalog(data: bytes) -> dict[str, FeedPack]:
    """Every Termék azonosító in the árfigyelő XLSX → its pack in g / ml / db
    (columns G Kiszerelés × F Egység: '0,25' + 'kg' → 250 g), None if unreadable."""
    from app.services.arfigyelo_match import FeedIndex  # imports this module

    return FeedIndex.from_xlsx(data).catalog()


def arfigyelo_id_for(source: str, external_id: str) -> str:
    """How the árfigyelő names a shop's own article ('lidl-0059587')."""
    return f"{source}-{external_id}"


def import_receipts(
    session: Session,
    source: str,
    receipts: Iterable[Receipt],
    feed: dict[str, FeedPack] | None,
    feed_prices: dict[str, Decimal] | None = None,
    matcher: FeedIndex | None = None,
) -> ImportResult:
    """Upsert one purchase_articles row per article seen. Does NOT commit.

    Idempotent: an article's price and date move only to a NEWER purchase, so an
    overlapping or repeated export changes nothing. `feed` (árfigyelő id → pack)
    None = the árfigyelő could not be read; the stored árfigyelő data is kept.
    `feed_prices` (árfigyelő id → trusted price) is today's price of each id.
    `matcher` (today's feed, searchable by name) proposes feed products for the
    articles the árfigyelő does not publish under their own id.
    """
    result = ImportResult(arfigyelo_checked=feed is not None)
    latest: dict[str, tuple[dt.datetime, str, Decimal, bool, bool]] = {}
    seen_tickets: set[str] = set()
    for receipt in receipts:
        if receipt.ticket_id:
            if receipt.ticket_id in seen_tickets:
                continue  # the same receipt twice in one upload (a PDF shared twice)
            seen_tickets.add(receipt.ticket_id)
        result.receipts += 1
        if receipt.unreadable_rows:
            result.unreadable += 1
            result.unreadable_at.append(f"{receipt.date.astimezone(_LOCAL_TZ):%Y-%m-%d %H:%M}")
            continue  # a skipped row may be a quantity or a coupon: no price is safe
        if not receipt.reconciles:
            result.unreconciled += 1
        prices: dict[str, set[Decimal]] = {}
        for line in receipt.lines:
            if line.unit_price > 0:  # a line with no readable price is not a second price
                prices.setdefault(line.article_id, set()).add(line.unit_price)
        for line in receipt.lines:
            result.lines += 1
            if line.unit_price <= 0:
                continue  # no readable shelf price: never let it become the "latest"
            if len(prices[line.article_id]) > 1:
                continue  # one id at two prices: a cut name shared by two products
            seen = latest.get(line.article_id)
            if seen is None or receipt.date >= seen[0]:
                latest[line.article_id] = (
                    receipt.date,
                    line.name,
                    line.unit_price,
                    line.weighed,
                    receipt.paid_prices,
                )

    existing = {
        a.external_id: a
        for a in session.scalars(
            select(PurchaseArticle).where(
                PurchaseArticle.source == source, PurchaseArticle.external_id.in_(list(latest))
            )
        )
    }
    for ext_id, (when, name, price, weighed, paid) in latest.items():
        article = existing.get(ext_id)
        if article is None:
            article = PurchaseArticle(
                source=source,
                external_id=ext_id,
                name=name,
                weighed=weighed,
                last_unit_price=price,
                paid_price=paid,
                last_purchase_at=when,
            )
            session.add(article)
            result.new_articles += 1
        elif when > article.last_purchase_at:
            article.name = name
            article.weighed = weighed
            article.last_unit_price = price
            article.paid_price = paid
            article.last_purchase_at = when
            result.updated_articles += 1
        if feed is not None:
            candidate = arfigyelo_id_for(source, ext_id)
            published = candidate in feed
            pack = feed.get(candidate)
            article.arfigyelo_id = candidate if published else None
            article.arfigyelo_pack = pack[0] if pack else None
            article.arfigyelo_unit = pack[1] if pack else None
            article.arfigyelo_price = (feed_prices or {}).get(candidate) if published else None
    session.flush()
    if matcher is not None:
        # This upload's articles, and the shop's LINKED ones: those bought before
        # name matching existed are offered a feed product without a new receipt.
        linked = session.scalars(
            select(PurchaseArticle).where(
                PurchaseArticle.source == source, PurchaseArticle.links.any()
            )
        )
        searched = {a.id: a for a in session.scalars(
            select(PurchaseArticle).where(
                PurchaseArticle.source == source, PurchaseArticle.external_id.in_(list(latest))
            )
        )}  # fmt: skip
        searched.update((a.id, a) for a in linked)
        for article in searched.values():
            store_matches(article, matcher, feed_prices or {})
        session.flush()
    return result


def store_matches(
    article: PurchaseArticle, matcher: FeedIndex, feed_prices: dict[str, Decimal]
) -> None:
    """Keep the feed products whose name could be `article` (none when the
    árfigyelő already publishes it under its own id). `price` is today's trusted
    median across chains — what a handover writes, so what the chef is shown —
    None where the rows disagree too much."""
    if article.arfigyelo_id:
        article.arfigyelo_matches = None
        return
    entries = []
    for match in matcher.matches(article.name, article.source):
        product = match.product
        median = feed_prices.get(product.product_id)
        entries.append(
            {
                "id": product.product_id,
                "name": product.name,
                "pack": f"{product.pack:f}" if product.pack is not None else None,
                "unit": product.unit,
                "price": f"{median:f}" if median is not None else None,
            }
        )
    article.arfigyelo_matches = entries


# --- matching receipt names to components -------------------------------------

# Private labels / brands / marketing words: they say nothing about WHAT it is.
_NOISE = {
    "pilos", "milbona", "belbake", "vita", "dor", "combino", "vemondo", "deluxe",
    "fin", "carre", "favorina", "freeway", "solevita", "crownfield", "alesto",
    "kania", "baresa", "chef", "select", "cien", "hazank", "kincsei", "magyar",
    "finom", "friss", "bio", "sk", "ca", "db", "kg", "zsirszegeny",
    "uht", "esl", "oszt", "osztaly", "natur", "original", "classic", "edge",
    "piros", "zold", "sarga", "kek", "lila",
    "spar", "budget", "despar", "pur", "premium",
    "auchan", "an",
}  # fmt: skip
_SIZE = re.compile(r"\d+(?:[.,]\d+)?\s*(?:x\s*\d+\s*)?(?:kg|dkg|g|ml|cl|dl|l|db|%)?\b", re.I)
_SYNONYMS = {"csokolade": "csoki"}


# The review page scores every unlinked article against every component (2 500
# x 100 on a full history): each word and word pair recurs thousands of times,
# so the pure helpers below are memoised. Uncached, one page load took 10 s.
@lru_cache(maxsize=16384)
def _words(text: str) -> tuple[str, ...]:
    """Lower-case, accent-free content words (sizes, brands and noise dropped)."""
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _SIZE.sub(" ", text)
    words = re.findall(r"[a-z]+", text)
    return tuple(_SYNONYMS.get(w, w) for w in words if w not in _NOISE and len(w) > 1)


# How many characters of a name each shop prints: a name that long may be cut.
NAME_LIMITS = {"lidl": 18, "spar": 24, "auchan": 20}
_NAME_LIMIT = NAME_LIMITS["lidl"]


@lru_cache(maxsize=16384)
def _abbreviated(receipt_name: str, limit: int = _NAME_LIMIT) -> frozenset[str]:
    """Words the receipt visibly shortened: followed by a dot ('LAKT.MENT.'), or
    the last word of a name cut at the print limit ('MASCARPONE LAKTÓZM')."""
    text = unicodedata.normalize("NFKD", receipt_name.lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    tokens = re.findall(r"([a-z]+)(\.?)", text)
    out = {word for word, dot in tokens if dot}
    if tokens and len(receipt_name.strip()) >= limit:
        out.add(tokens[-1][0])
    return frozenset(out)


@lru_cache(maxsize=262144)
def _word_score(comp: str, rec: str, abbreviated: bool = False) -> float:
    """Score one component word against one receipt word.

    Hungarian compounds put the head noun LAST: a receipt 'habtejszin' IS a
    'tejszin', 'buzafinomliszt' IS a 'liszt' — but a receipt 'liszt' is not
    necessarily a 'mandulaliszt', and 'eper' is not 'eperlekvar'. A receipt word
    that starts a component word only counts when the receipt visibly shortened
    it, or when just a suffix differs ('vanilia' / 'vanilias').
    """
    if comp == rec:
        return 1.0
    if len(comp) >= 4 and len(rec) >= 4:
        if rec.endswith(comp):
            return 0.9
        if comp.startswith(rec) and (abbreviated or len(comp) - len(rec) <= 2):
            return 0.9
        if comp in rec or rec in comp:
            return 0.6
    return SequenceMatcher(None, comp, rec).ratio() if min(len(comp), len(rec)) >= 5 else 0.0


def similarity(receipt_name: str, component_name: str, name_limit: int = _NAME_LIMIT) -> float:
    """How well the receipt name says "this is the component".

    Every component word must find a partner on the receipt. Receipt words that
    match nothing in the component then pull the score down: "KAKAÓS TEJ" is
    not the component "Tej", and "FEHÉR KENYÉR" is not "Fehércsoki".
    """
    rw, cw = _words(receipt_name), _words(component_name)
    if not rw or not cw:
        return 0.0
    short = _abbreviated(receipt_name, name_limit)
    # "FEHÉR CSOKOLÁDÉ" on the receipt is the component "Fehércsoki".
    candidates = rw + tuple(a + b for a, b in zip(rw, rw[1:], strict=False))
    component_cover = sum(max(_word_score(c, r, r in short) for r in candidates) for c in cw) / len(
        cw
    )
    explained = sum(1 for r in rw if max(_word_score(c, r, r in short) for c in cw) >= 0.5) / len(
        rw
    )
    return component_cover * (0.6 + 0.4 * explained)


@dataclass(frozen=True)
class Suggestion:
    component: Component
    score: float


def suggest(
    receipt_name: str, components: list[Component], top: int = 3, name_limit: int = _NAME_LIMIT
) -> list[Suggestion]:
    scored = [
        Suggestion(c, round(similarity(receipt_name, c.name, name_limit), 2)) for c in components
    ]
    scored = [s for s in scored if s.score >= WEAK_MATCH]
    return sorted(scored, key=lambda s: (-s.score, s.component.name))[:top]


_PACK = re.compile(
    r"(?:(\d+)\s*[x×*]\s*)?(\d+(?:[.,]\d+)?)\s*(kg|dkg|g|ml|cl|dl|l|db)(?![a-záéíóöőúüű])", re.I
)
_TO_BASE = {
    "kg": (1000, "g"), "dkg": (10, "g"), "g": (1, "g"),
    "l": (1000, "ml"), "dl": (100, "ml"), "cl": (10, "ml"), "ml": (1, "ml"),
    "db": (1, "db"),
}  # fmt: skip


def pack_from_name(name: str) -> tuple[Decimal, str] | None:
    """'KÓKUSZOLAJ 500ML' → (500, 'ml'); 'TÚRÓDESSZERT 5X30G' and SPAR's
    'COLA 4*0,33L' are multipacks → (150, 'g'), (1320, 'ml')."""
    matches = list(_PACK.finditer(name))
    if not matches:
        return None
    count, value, unit = matches[-1].groups()
    number = to_decimal(value)
    if number is None:
        return None
    factor, base = _TO_BASE[unit.lower()]
    return (number * factor * (int(count) if count else 1)).normalize(), base


def default_pack(
    article: PurchaseArticle, component: Component, base_amount: Decimal | None = None
) -> tuple[Decimal | None, bool]:
    """Prefill for the link form, in the component's unit: (amount, is_a_guess).

    Known: weighed (the shelf price is per kg) or a size printed in the name.
    Otherwise GUESS the component's own base amount — chefs usually price a
    component per the pack they buy — and say it is a guess on the form.
    """
    if article.weighed and component.unit.lower() == "g":
        return Decimal(1000), False
    parsed = pack_from_name(article.name)
    if parsed and parsed[1] == component.unit.lower():
        return parsed[0], False
    return base_amount, base_amount is not None


# --- proposals -----------------------------------------------------------------


def base_amounts(session: Session, component_ids: list[int]) -> dict[int, Decimal]:
    """Each component's current base amount (its open price row)."""
    return {cid: row.base_amount for cid, row in _open_prices(session, component_ids).items()}


def current_prices(session: Session, component_ids: list[int]) -> dict[int, ComponentPrice]:
    """Each component's current (open) price row: its alap mennyiség + alap ár."""
    return _open_prices(session, component_ids)


def name_positions(session: Session, components: Iterable[Component]) -> dict[int, int]:
    """component id → its place in alphabetical order. Asked from the database, so
    a list assembled in Python has the same (Hungarian) order as a queried one."""
    ids = {c.id for c in components}
    ordered = session.scalars(
        select(Component.id)
        .where(Component.id.in_(ids))
        .order_by(hu_order(Component.name), Component.id)
    )
    return {component_id: place for place, component_id in enumerate(ordered)}


def eligible_components(session: Session) -> list[Component]:
    """Components receipts may price: active ingredients the árfigyelő does not own."""
    return list(
        session.scalars(
            select(Component)
            .where(
                Component.active.is_(True),
                Component.type == "ingredient",
                Component.product_id.is_(None),
            )
            .order_by(hu_order(Component.name), Component.id)
        )
    )


@dataclass(frozen=True)
class LinkSuggestion:
    article: PurchaseArticle
    suggestions: list[Suggestion]


def _grams(word: str) -> set[str]:
    """3-letter fragments of a word (the word itself when shorter)."""
    return {word[i : i + 3] for i in range(len(word) - 2)} or {word}


def _candidate_index(components: list[Component]) -> dict[str, set[int]]:
    """Fragment → positions of the components whose name contains it."""
    index: dict[str, set[int]] = {}
    for pos, comp in enumerate(components):
        for word in _words(comp.name):
            for gram in _grams(word):
                index.setdefault(gram, set()).add(pos)
    return index


def _hits(
    article: PurchaseArticle, components: list[Component], index: dict[str, set[int]]
) -> list[Suggestion]:
    words = _words(article.name)
    joined = [a + b for a, b in zip(words, words[1:], strict=False)]
    positions: set[int] = set()
    for word in (*words, *joined):
        for gram in _grams(word):
            positions |= index.get(gram, set())
    if not positions:
        return []
    limit = NAME_LIMITS.get(article.source, _NAME_LIMIT)
    return suggest(article.name, [components[i] for i in sorted(positions)], name_limit=limit)


def _unlinked_articles(session: Session):
    return session.scalars(
        select(PurchaseArticle)
        .where(PurchaseArticle.ignored.is_(False), ~PurchaseArticle.links.any())
        .order_by(PurchaseArticle.last_purchase_at.desc(), PurchaseArticle.id)
    )


def link_suggestions(session: Session, min_score: float = STRONG_MATCH) -> list[LinkSuggestion]:
    """Unlinked, not-ignored articles whose best match clears `min_score`,
    most recently bought first.

    Each article is scored only against components sharing a 3-letter fragment
    with it: ~250 000 pairs per page view become a few thousand (10 s → <1 s on a
    full history). Equality, prefix, suffix and substring matches all share a
    fragment, so only purely "fuzzy" look-alikes are skipped — and on the real
    history every one of those was wrong (TOAST → Tojás, KONYHAI → Korona).
    """
    components = eligible_components(session)
    index = _candidate_index(components)
    out = []
    for article in _unlinked_articles(session):
        hits = _hits(article, components, index)
        if hits and hits[0].score >= min_score:
            out.append(LinkSuggestion(article, hits))
    return out


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def search_articles(session: Session, query: str, limit: int = 50) -> list[LinkSuggestion]:
    """Unlinked, not-ignored articles whose name contains `query` (case and
    accents ignored), with or WITHOUT a matching component — the way to reach a
    product no component resembles yet, e.g. to add it as a new one."""
    needle = _plain(query.strip())
    if not needle:
        return []
    components = eligible_components(session)
    index = _candidate_index(components)
    out = []
    for article in _unlinked_articles(session):
        if needle in _plain(article.name):
            out.append(LinkSuggestion(article, _hits(article, components, index)))
            if len(out) >= limit:
                break
    return out


def new_component_defaults(article: PurchaseArticle) -> tuple[str, str, Decimal | None]:
    """(name, unit, pack) to prefill "Új alapanyag hozzáadása" with: the receipt's
    name in sentence case, and the unit/pack the receipt tells us, if any."""
    name = article.name.strip().capitalize()
    if article.weighed:
        return name, "g", Decimal(1000)  # the shelf price is per kg
    parsed = pack_from_name(article.name)
    if parsed:
        return name, parsed[1], parsed[0]
    return name, "g", None


UNITS = ("g", "ml", "db")


def create_component(
    session: Session,
    article: PurchaseArticle,
    *,
    name: str,
    group_id: int,
    unit: str,
    pack: Decimal,
) -> Component:
    """A new ingredient made from a receipt article, already linked to it.

    If the árfigyelő publishes the article in this unit, the component is born
    with its Termék azonosító and the árfigyelő's price for the feed's pack — the
    same one-price-source rule as a handover. Otherwise it is priced from the
    receipt: base amount = the pack, base price = the shelf price for it. Does
    NOT commit.
    """
    component = Component(name=name, group_id=group_id, unit=unit, type="ingredient")
    session.add(component)
    session.flush()
    feed_pack = article.arfigyelo_pack
    if (
        article.arfigyelo_id
        and feed_pack
        and article.arfigyelo_unit == unit
        and article.arfigyelo_price is not None
        and article.arfigyelo_price > 0
    ):
        component.product_id = article.arfigyelo_id
        base_amount, base_price = feed_pack, article.arfigyelo_price
    else:
        base_amount = pack
        per_pack = (
            article.last_unit_price * pack / 1000
            if article.weighed and unit == "g"
            else article.last_unit_price
        )
        base_price = per_pack.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    session.add(
        ComponentPrice(component_id=component.id, base_amount=base_amount, base_price=base_price)
    )
    link(session, article, component, pack)
    return component


@dataclass(frozen=True)
class PriceProposal:
    component: Component
    article: PurchaseArticle
    pack_amount: Decimal
    pack_guessed: bool  # the pack was the form's guess, never confirmed
    base_amount: Decimal
    old_price: Decimal | None
    new_price: Decimal
    suspicious: bool  # beyond ±50% of the current price

    @property
    def ticked(self) -> bool:
        """Pre-ticked on the review page only when nothing is in doubt."""
        return not (self.suspicious or self.pack_guessed)


@dataclass(frozen=True)
class IdProposal:
    """Hand a component over to the árfigyelő sync by setting its Termék azonosító.

    The sync writes the feed's PACK price against the component's base amount, so
    the component is rebased to the feed's pack in the same step (e.g. Tojás
    priced per 1 egg, Lidl's row is a 30-egg pack: base 30 db). The price is the
    árfigyelő's own (stored at import) — never the receipt, which may be years
    old. Only when the feed's price was not trustworthy does the rebase keep the
    component's current price per unit until the next sync. Without a usable
    pack in the component's own unit the handover is shown but not offered, and
    the component stays with receipt pricing.
    """

    component: Component
    article: PurchaseArticle
    arfigyelo_id: str
    base_amount: Decimal | None  # the feed's pack, in the component's unit
    base_price: Decimal | None  # the feed's price for it (or the current unit price × it)
    from_feed: bool = False  # base_price is the árfigyelő's own price

    @property
    def usable(self) -> bool:
        return self.base_amount is not None and self.base_price is not None


def _id_proposal(
    component: Component, article: PurchaseArticle, open_row: ComponentPrice | None
) -> IdProposal:
    pack, unit = article.arfigyelo_pack, article.arfigyelo_unit
    base_amount = base_price = None
    from_feed = False
    if pack and unit == component.unit.lower():
        base_amount = pack
        price: Decimal | None
        if article.arfigyelo_price is not None and article.arfigyelo_price > 0:
            # The árfigyelő's own price for its pack: exactly what the sync writes.
            price, from_feed = article.arfigyelo_price, True
        elif open_row is not None and open_row.base_amount > 0:
            price = open_row.base_price * pack / open_row.base_amount  # same unit price
        elif article.last_unit_price > 0:
            # No price yet: the receipt is all there is (per piece = the pack, or per kg).
            price = article.last_unit_price * (pack / 1000 if article.weighed else 1)
        else:
            price = None
        if price is not None:
            base_price = price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return IdProposal(
        component, article, article.arfigyelo_id or "", base_amount, base_price, from_feed
    )


@dataclass(frozen=True)
class MatchOption:
    """One feed product the chef may pick, already rebased to the component."""

    product_id: str
    name: str
    base_amount: Decimal  # the feed's pack, in the component's unit
    base_price: Decimal
    from_feed: bool  # base_price is the árfigyelő's own (else the current unit price)


@dataclass(frozen=True)
class MatchProposal:
    """A receipt-priced component whose article the árfigyelő may list by NAME."""

    component: Component
    article: PurchaseArticle  # the newest linked article that found products
    options: list[MatchOption]


def _match_options(
    component: Component,
    article: PurchaseArticle,
    open_row: ComponentPrice | None,
) -> list[MatchOption]:
    """The article's stored feed matches the component can be rebased to: the
    same rule as an id handover (`_id_proposal`) — a pack in the component's own
    unit and a price; anything else would price the wrong amount."""
    out = []
    for raw in article.arfigyelo_matches or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
            continue
        pack = to_decimal(str(raw.get("pack") or ""))
        if pack is None or pack <= 0 or raw.get("unit") != component.unit.lower():
            continue
        feed_price = to_decimal(str(raw.get("price") or ""))
        if feed_price is not None and feed_price > 0:
            price, from_feed = feed_price, True
        elif open_row is not None and open_row.base_amount > 0:
            price, from_feed = open_row.base_price * pack / open_row.base_amount, False
        else:
            continue  # no trusted feed price and nothing to scale: refuse, never guess
        out.append(
            MatchOption(
                raw["id"],
                str(raw.get("name") or raw["id"]),
                pack,
                price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                from_feed,
            )
        )
    return out


def match_proposals(session: Session) -> list[MatchProposal]:
    """Linked, receipt-priced components the chef can hand over to the sync by
    picking one of their article's name matches in the árfigyelő.

    Not offered when a linked article is published under its own id: that is the
    exact handover (`proposals`), which needs no choosing. Options from several
    articles are merged, the newest purchase's first, one per product id.
    """
    links = list(
        session.scalars(
            select(PurchaseLink).options(
                selectinload(PurchaseLink.article), selectinload(PurchaseLink.component)
            )
        )
    )
    by_component: dict[int, list[PurchaseLink]] = {}
    for ln in links:
        by_component.setdefault(ln.component_id, []).append(ln)
    open_rows = _open_prices(session, list(by_component))
    out = []
    for component_links in by_component.values():
        component = component_links[0].component
        if not component.active or component.product_id:
            continue
        if any(ln.article.arfigyelo_id for ln in component_links):
            continue
        options: dict[str, MatchOption] = {}
        source: PurchaseArticle | None = None
        for ln in sorted(component_links, key=lambda ln: ln.article.last_purchase_at, reverse=True):
            found = _match_options(component, ln.article, open_rows.get(component.id))
            if found and source is None:
                source = ln.article
            for option in found:
                options.setdefault(option.product_id, option)
        if source is not None:
            out.append(MatchProposal(component, source, list(options.values())))
    position = name_positions(session, [p.component for p in out])
    out.sort(key=lambda p: position[p.component.id])
    return out


def _hand_over(
    session: Session,
    component: Component,
    product_id: str,
    base_amount: Decimal,
    base_price: Decimal,
    open_row: ComponentPrice | None,
) -> None:
    """Set the Termék azonosító and rebase the price to the feed's pack."""
    component.product_id = product_id
    component.price_missing_at = None
    if open_row is None:
        row = ComponentPrice(
            component_id=component.id, base_amount=base_amount, base_price=base_price
        )
        session.add(row)
    else:
        price_sync.apply_price_change(session, open_row, base_price, base_amount)


def _open_prices(session: Session, component_ids: list[int]) -> dict[int, ComponentPrice]:
    rows = session.scalars(
        select(ComponentPrice).where(
            ComponentPrice.component_id.in_(component_ids),
            ComponentPrice.expiration_date.is_(None),
        )
    )
    return {r.component_id: r for r in rows}


def proposals(session: Session) -> tuple[list[PriceProposal], list[IdProposal]]:
    links = list(
        session.scalars(
            select(PurchaseLink).options(
                selectinload(PurchaseLink.article), selectinload(PurchaseLink.component)
            )
        )
    )
    by_component: dict[int, list[PurchaseLink]] = {}
    for link in links:
        by_component.setdefault(link.component_id, []).append(link)
    open_rows = _open_prices(session, list(by_component))

    prices: list[PriceProposal] = []
    ids: list[IdProposal] = []
    for component_links in by_component.values():
        component = component_links[0].component
        if not component.active or component.product_id:
            continue  # inactive, or owned by the árfigyelő sync
        newest = max(component_links, key=lambda ln: ln.article.last_purchase_at)
        open_row = open_rows.get(component.id)
        published = next((ln for ln in component_links if ln.article.arfigyelo_id), None)
        if published is not None:
            handover = _id_proposal(component, published.article, open_row)
            ids.append(handover)
            if handover.usable:
                continue  # the sync will price it; a receipt price would be overwritten
            # Refused (no pack in the component's unit): keep pricing from receipts,
            # or the component would get neither source.
        if open_row is not None and newest.article.last_purchase_at <= open_row.effective_date:
            continue  # the current price is newer than the purchase
        base_amount = open_row.base_amount if open_row else newest.pack_amount
        # To the fillér (the column's precision), NOT whole forints: a component
        # priced per 1 g (base_amount 1) would otherwise round 0,699 Ft to 1 Ft.
        new_price = (newest.article.last_unit_price * base_amount / newest.pack_amount).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        old_price = open_row.base_price if open_row else None
        if new_price <= 0 or (old_price is not None and old_price == new_price):
            continue  # never propose a free ingredient (a receipt line without a price)
        suspicious = bool(
            old_price
            and new_price
            and not (1 / SUSPICIOUS_RATIO < new_price / old_price < SUSPICIOUS_RATIO)
        )
        prices.append(
            PriceProposal(
                component=component,
                article=newest.article,
                pack_amount=newest.pack_amount,
                pack_guessed=newest.pack_guessed,
                base_amount=base_amount,
                old_price=old_price,
                new_price=new_price,
                suspicious=suspicious,
            )
        )
    position = name_positions(session, [p.component for p in prices] + [p.component for p in ids])
    prices.sort(key=lambda p: position[p.component.id])
    ids.sort(key=lambda p: position[p.component.id])
    return prices, ids


def apply(
    session: Session,
    price_component_ids: set[int],
    id_component_ids: set[int],
    picked: dict[int, str] | None = None,
) -> tuple[int, int]:
    """Apply the ticked proposals, RECOMPUTED here (posted prices are never
    trusted). Temporal price change, as the sync and the manual edit do. Does
    NOT commit. Returns (prices changed, ids set).

    `picked` (component id → product id) is the chef's choice among a
    component's name matches; an id that is not one of its options is ignored.
    A component handed over here takes no receipt price in the same step.
    """
    price_props, id_props = proposals(session)
    changed = set_ids = 0
    handover_rows = _open_prices(session, [p.component.id for p in id_props])
    for idp in id_props:
        if idp.component.id not in id_component_ids or idp.component.product_id:
            continue
        if not idp.usable or idp.base_amount is None or idp.base_price is None:
            continue  # no pack in the component's unit: refusing beats a 30x price
        _hand_over(
            session,
            idp.component,
            idp.arfigyelo_id,
            idp.base_amount,
            idp.base_price,
            handover_rows.get(idp.component.id),
        )
        set_ids += 1
    if picked:
        match_props = match_proposals(session)
        match_rows = _open_prices(session, [p.component.id for p in match_props])
        for mp in match_props:
            choice = next(
                (o for o in mp.options if o.product_id == picked.get(mp.component.id)), None
            )
            if choice is None or mp.component.product_id:
                continue
            _hand_over(
                session,
                mp.component,
                choice.product_id,
                choice.base_amount,
                choice.base_price,
                match_rows.get(mp.component.id),
            )
            set_ids += 1
        session.flush()
    open_rows = _open_prices(session, [p.component.id for p in price_props])
    for prop in price_props:
        if prop.component.id not in price_component_ids or prop.component.product_id:
            continue  # unticked, or just handed over to the sync
        open_row = open_rows.get(prop.component.id)
        if open_row is None:
            session.add(
                ComponentPrice(
                    component_id=prop.component.id,
                    base_amount=prop.base_amount,
                    base_price=prop.new_price,
                )
            )
        else:
            price_sync.apply_price_change(session, open_row, prop.new_price)
        changed += 1
    session.flush()
    return changed, set_ids


def link(
    session: Session,
    article: PurchaseArticle,
    component: Component,
    pack: Decimal,
    *,
    guessed: bool = False,
) -> None:
    """Confirm (or re-confirm with a new pack) that `article` is `component`. Does NOT commit."""
    existing = session.scalar(
        select(PurchaseLink).where(
            PurchaseLink.article_id == article.id, PurchaseLink.component_id == component.id
        )
    )
    if existing is None:
        session.add(
            PurchaseLink(
                article_id=article.id,
                component_id=component.id,
                pack_amount=pack,
                pack_guessed=guessed,
            )
        )
    else:
        existing.pack_amount = pack
        existing.pack_guessed = guessed
    session.flush()
