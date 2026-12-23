"""Find a receipt article in the árfigyelő by NAME and SHOP.

Lidl articles are published under their own id ('lidl-<article no>'), so
`purchases.import_receipts` can recognise them exactly. SPAR and Auchan receipts
print no barcode: the árfigyelő lists those shops' products under their EAN, so
the only way in is the name. This module proposes the feed products that could
be the article; the chef picks one (or none) on the review page, and the picked
id hands the linked component over to the daily sync.

Rules, each from the live feed (2026-12-09):
  * Only the shop's OWN rows ('Üzletlánc név' = the receipt's source). Another
    chain's similarly named product is a different price, or a different product.
  * The product TYPE must be on the receipt: a word of the feed's category or the
    last word of its name. Without this a receipt 'MASCARPONE 250G' finds
    'Zott Jogobella … mascarpone ízű joghurt', and 'PORCUKOR' a 'GURU … CUKOR'.
  * Brands COUNT here (unlike in component matching): 'MIZO TEJFÖL' must prefer
    Mizo, and an Auchan 'AN' prefix is the shop's own 'Auchan' label.
  * A different fat % halves the score; a different pack only lowers it — the
    other packs of the same product stay on offer, ranked below.
  * Options must DIFFER: one per product id (the feed repeats an id per chain)
    and one per name + pack (the feed lists some products under two EANs).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import lru_cache

from app.services import price_sync
from app.services.purchases import _TO_BASE, NAME_LIMITS, FeedPack, pack_from_name
from app.services.receipts import to_decimal

# Columns (0-based) of the árfigyelő XLSX.
_COL_ID, _COL_NAME, _COL_CATEGORY, _COL_CHAIN, _COL_UNIT, _COL_PACK = 0, 1, 3, 4, 5, 6

MIN_SCORE = 0.6
# Options scoring this far below the best one are noise next to it.
_BEHIND_BEST = 0.25
MAX_OPTIONS = 6

# How the receipts abbreviate the shops' own labels.
_ALIASES = {"auchan": {"an": "auchan"}}
_PCT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_SIZE = re.compile(r"(?:\d+\s*[x×*]\s*)?\d+(?:[.,]\d+)?\s*(?:kg|dkg|g|ml|cl|dl|l|db)(?![a-z])")
_STOP = {"db", "kg", "ml", "es", "az", "qq"}


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


@lru_cache(maxsize=65536)
def _tokens(name: str) -> tuple[tuple[str, ...], frozenset[str]]:
    """(content words, fat percentages): accents, sizes and one-letter bits dropped."""
    text = _plain(name)
    pcts = frozenset(p.replace(",", ".") for p in _PCT.findall(text))
    text = _SIZE.sub(" ", _PCT.sub(" ", text))
    words = tuple(w for w in re.findall(r"[a-z]+", text) if len(w) > 1 and w not in _STOP)
    return words, pcts


def _abbreviated(name: str, limit: int) -> frozenset[str]:
    """Words the receipt visibly shortened: dotted ('HAMB.'), or cut at the limit."""
    tokens = re.findall(r"([a-z]+)(\.?)", _plain(name))
    out = {word for word, dot in tokens if dot}
    if tokens and len(name.strip()) >= limit:
        out.add(tokens[-1][0])
    return frozenset(out)


def _subsequence(short: str, long: str) -> bool:
    rest = iter(long)
    return all(ch in rest for ch in short)


@lru_cache(maxsize=262144)
def _word_score(rec: str, feed: str, shortened: bool) -> float:
    """One receipt word against one feed word.

    The feed word may be longer: a cut or dotted receipt word ('HABTEJSZ.') or a
    compound whose head the receipt names ('finomliszt' in 'búzafinomliszt'). A
    receipt word LONGER than the feed's is more specific ('porcukor' is not any
    'cukor'), so it only scores as a loose look-alike.
    """
    if rec == feed:
        return 1.0
    if len(rec) >= 3 and feed.startswith(rec) and (shortened or len(feed) - len(rec) <= 2):
        return 0.9
    if len(rec) >= 4 and feed.endswith(rec):
        return 0.9
    if shortened and len(rec) >= 3 and rec[0] == feed[0] and _subsequence(rec, feed):
        return 0.7  # 'MELSZKR.' for 'melyhutott szokasos krem'
    if len(rec) >= 4 and len(feed) >= 4 and (rec in feed or feed in rec):
        return 0.5
    return 0.0


def _with_pairs(words: tuple[str, ...]) -> tuple[str, ...]:
    """The words plus each neighbour pair joined: 'búza finomliszt' ~ 'BUZAFINOMLISZT'."""
    return words + tuple(a + b for a, b in zip(words, words[1:], strict=False))


@dataclass(frozen=True)
class FeedProduct:
    product_id: str
    name: str
    category: str
    pack: Decimal | None  # in g / ml / db
    unit: str | None
    chains: frozenset[str] = field(default_factory=frozenset)  # casefolded


@dataclass(frozen=True)
class FeedMatch:
    product: FeedProduct
    score: float


def read_feed(data: bytes) -> tuple[FeedIndex, dict[str, price_sync.FeedPrice]]:
    """The products AND their prices from one pass over the file: opening and
    walking ~25k rows takes seconds, so an import must not do it twice."""
    cells: list[tuple[object, object]] = []

    def rows() -> Iterator[price_sync.FeedRow]:
        for row in price_sync.feed_rows(data):
            cells.append(price_sync.id_and_price(row))
            yield row

    index = FeedIndex.from_rows(rows())
    return index, price_sync.median_prices(cells)


class FeedIndex:
    """Every product of today's árfigyelő, searchable by shop + type word."""

    def __init__(self, products: dict[str, FeedProduct]) -> None:
        self.products = products
        # chain → (type word, from the category?) → products: a receipt word is
        # compared with the few thousand distinct type words, not with every product.
        self._types: dict[str, dict[tuple[str, bool], list[FeedProduct]]] = {}
        for product in products.values():
            for chain in product.chains:
                by_type = self._types.setdefault(chain, {})
                for key in _type_words(product):
                    by_type.setdefault(key, []).append(product)

    @classmethod
    def from_xlsx(cls, data: bytes) -> FeedIndex:
        return cls.from_rows(price_sync.feed_rows(data))

    @classmethod
    def from_rows(cls, rows: Iterable[price_sync.FeedRow]) -> FeedIndex:
        first: dict[str, FeedProduct] = {}
        chains: dict[str, set[str]] = {}
        for row in rows:
            if not row or row[_COL_ID] is None or not str(row[_COL_ID]).strip():
                continue
            pid = str(row[_COL_ID]).strip()
            chain = _cell(row, _COL_CHAIN)
            if chain:
                chains.setdefault(pid, set()).add(chain.casefold())
            if pid in first:
                continue
            unit = _cell(row, _COL_UNIT).lower()
            amount = to_decimal(_cell(row, _COL_PACK)) if _cell(row, _COL_PACK) else None
            pack = base = None
            if amount is not None and amount > 0 and unit in _TO_BASE:
                factor, base = _TO_BASE[unit]
                pack = (amount * factor).normalize()
            name = " ".join(_cell(row, _COL_NAME).split())
            first[pid] = FeedProduct(pid, name, _cell(row, _COL_CATEGORY), pack, base)
        return cls(
            {pid: replace(p, chains=frozenset(chains.get(pid, ()))) for pid, p in first.items()}
        )

    def catalog(self) -> dict[str, FeedPack]:
        """Id → pack, the shape `purchases.import_receipts` reads exact ids from."""
        return {
            pid: (p.pack, p.unit) if p.pack is not None and p.unit else None
            for pid, p in self.products.items()
        }

    def matches(self, receipt_name: str, source: str) -> list[FeedMatch]:
        """The shop's feed products that could be `receipt_name`, best first."""
        by_type = self._types.get(source.casefold())
        if not by_type:
            return []
        aliases = _ALIASES.get(source, {})
        words, pcts = _tokens(receipt_name)
        words = tuple(aliases.get(w, w) for w in words)
        if not words:
            return []
        shortened = _abbreviated(receipt_name, NAME_LIMITS.get(source, 18))
        probes = _with_pairs(words)
        candidates: dict[str, FeedProduct] = {}
        for (type_word, category), products in by_type.items():
            if any(_is_type(r, type_word, category, r in shortened) for r in probes):
                for product in products:
                    candidates[product.product_id] = product
        pack = pack_from_name(receipt_name)
        scored = []
        for product in candidates.values():
            score = _score(words, pcts, pack, shortened, product)
            if score >= MIN_SCORE:
                scored.append(FeedMatch(product, score))
        if not scored:
            return []
        scored.sort(key=lambda m: (-m.score, m.product.pack or 0, m.product.name))
        best = scored[0].score
        out: list[FeedMatch] = []
        seen: set[tuple] = set()
        for match in scored:
            if match.score < best - _BEHIND_BEST:
                break
            p = match.product
            label = (_tokens(p.name), p.pack, p.unit)
            if label in seen:
                continue  # the same product under a second EAN: one option is enough
            seen.add(label)
            out.append(match)
            if len(out) >= MAX_OPTIONS:
                break
        return out


def _cell(row: tuple, index: int) -> str:
    return str(row[index] or "").strip() if len(row) > index else ""


def _type_words(product: FeedProduct) -> set[tuple[str, bool]]:
    """What the product IS: its category's words, and its name's last word."""
    category, _ = _tokens(product.category)
    name, _ = _tokens(product.name)
    out = {(w, True) for w in category if len(w) >= 3}
    if name and len(name[-1]) >= 3:
        out.add((name[-1], False))
    return out


def _is_type(rec: str, type_word: str, category: bool, shortened: bool) -> bool:
    """Does the receipt word name the product's type?

    A category is generic, so a receipt compound ending in it is of that kind
    ('BÚZAFINOMLISZT' is a Finomliszt). A name's last word is not a category:
    'GURU … HOZZ. CUKOR' ends in 'cukor', yet a 'PORCUKOR' is no dessert.
    """
    if _word_score(rec, type_word, shortened) >= 0.9:
        return True
    return category and len(type_word) >= 4 and rec.endswith(type_word)


def _score(
    words: tuple[str, ...],
    pcts: frozenset[str],
    pack: tuple[Decimal, str] | None,
    shortened: frozenset[str],
    product: FeedProduct,
) -> float:
    """How much of the receipt name the feed product explains (0..1)."""
    feed_words, feed_pcts = _tokens(product.name)
    targets = _with_pairs(feed_words)
    if not targets:
        return 0.0
    cover = sum(max(_word_score(r, f, r in shortened) for f in targets) for r in words) / len(words)
    if pcts and feed_pcts and not pcts & feed_pcts:
        cover *= 0.5  # 'TEJFÖL 20%' is not the 12% one
    elif pcts and not feed_pcts:
        cover *= 0.85  # 'TEJ 2,8%' is likelier a milk than a 'lemosó tej'
    if pack and product.pack is not None and pack != (product.pack, product.unit):
        cover *= 0.85  # the same product in another pack: offered, but below
    return round(cover, 2)
