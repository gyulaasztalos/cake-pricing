"""Címke (sticker) and Gyártmánylap (production sheet) PDFs for an offer.

Pipeline, deliberately in this order so nothing a user typed can become markup:

1. **Collect** the offer's ingredient lines — only ``type == 'ingredient'``
   (Alapanyag) components, never services, stock items or the Extra group — and
   sort them by amount, descending, as food labelling requires. g and ml compare as
   equals; a ``db`` line (eggs, lemons) counts as **1 g whatever the count** (owner's
   rule: the piece count says nothing about weight). The label merges a
   component used in several groups; the production sheet keeps one column per
   group (Piskóta | Töltelék …), as the sheet's format asks. The allergens in the
   names and sub-ingredient lists are marked here (app/services/allergens.py).
2. **Render** the chef's template (Beállítások) in a SANDBOXED Jinja environment
   with autoescape OFF — the output is still plain text with markup markers.
   Only plain values are exposed (never ORM objects, so a template cannot walk
   relationships or trigger queries).
3. **Escape + markup** the result (app/services/markup.py): everything is
   HTML-escaped, then ``==x==`` / ``**x**`` / ``__x__`` become tags. The one
   block that IS html, the ingredient table, travels through steps 2–3 as a
   random per-render token and is substituted last.
4. **PDF** via WeasyPrint with a URL fetcher that refuses everything — the
   document needs no external resource, so none can be requested (no SSRF).

No translations here: both documents are Hungarian legal paperwork, the same
text for every UI language (owner's call).
"""

from __future__ import annotations

import datetime as dt
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from jinja2 import TemplateError, Undefined
from jinja2.exceptions import SecurityError
from jinja2.sandbox import ImmutableSandboxedEnvironment
from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.i18n import t
from app.models import EXTRA_GROUP_NAME, Component
from app.services import allergens, markup
from app.templating import format_date

# A pasted template is a few hundred characters; anything far beyond that is a
# mistake (or abuse) and is refused at save time.
MAX_TEMPLATE_LENGTH = 20_000

# Units whose amount is a real quantity for ordering. 'db' (pieces) is not.
_UNIT_FACTOR = {"g": Decimal(1), "ml": Decimal(1), "kg": Decimal(1000), "l": Decimal(1000)}

DEFAULT_LABEL_TEMPLATE = """\
**{{ (flavor or theme or '') | ucfirst }} {{ 'torta' if portions else 'desszert' }}**\
{% if portions %} ({{ portions }} szeletes){% endif %}

**Összetevők:** {{ ingredient_list }}

Fogyasztható: {{ (due_date or today) | add_days(3) | hu_date }}
Tárolás: 0–5 °C között
"""

DEFAULT_PRODUCTION_SHEET_TEMPLATE = """\
**{{ (flavor or theme or '') | ucfirst }} {{ 'torta' if portions else 'desszert' }}**
{% if portions %}{{ portions }} szeletes{% else %}1 db{% endif %}

Összetevők csökkenő sorrendben:

{{ ingredient_table }}

Minőség-megőrzési idő/fogyaszthatósági idő: 3 nap
Előrecsomagolt a termék: nem
Késztermék tárolás: 0-5 °C
Önkéntes megkülönböztető jelölés használata: nem
Késztermékátadás: __helyben átvétel__/saját kiszállítás élelmiszeripari vállalkozó által/\
kiszállítás futárszolgálattal
"""


# The reference card on the Beállítások page: (example, i18n key suffix). Kept
# next to build_context() so a new variable is documented where it is added.
TEMPLATE_HELP: list[tuple[str, str]] = [
    ("{{ ingredient_list }}", "ingredient_list"),
    ("{{ ingredient_table }}", "ingredient_table"),
    ('{{ allergens | join(", ") }}', "allergens"),
    ("{{ portions }}", "portions"),
    ("{{ flavor }} {{ theme }} {{ sponge }}", "fields"),
    ("{{ customer }}", "customer"),
    ("{{ due_date | hu_date }} {{ today | hu_date }}", "dates"),
    ("{{ (due_date or today) | add_days(3) | hu_date }}", "add_days"),
    ("{{ flavor | ucfirst }}", "ucfirst"),
    ("{{ 'torta' if portions else 'desszert' }}", "condition"),
    ("{% if portions %}…{% else %}…{% endif %}", "if_block"),
    (
        (
            "{% for g in groups %}{{ g.name }}: {% for i in g.ingredients %}{{ i.line }}, "
            "{% endfor %}{% endfor %}"
        ),
        "loops",
    ),
    ("==tej==", "mark_allergen"),
    ("**szöveg**", "mark_bold"),
    ("__szöveg__", "mark_underline"),
]


class DocumentTemplateError(ValueError):
    """The chef's template failed to parse or render; the message says why."""


# --- 1. collect ---------------------------------------------------------------


def format_qty(value: Decimal) -> str:
    """Hungarian quantity: trailing zeros trimmed, decimal COMMA (2,5 not 2.5)."""
    text = format(value.normalize(), "f")
    return text.replace(".", ",")


@dataclass
class Ingredient:
    component_id: int
    name: str
    unit: str
    amount: Decimal
    allergen: bool
    sub_ingredients: str | None

    @property
    def weight(self) -> Decimal:
        """Ordering key: grams/millilitres equal, a piece (db) is 1 g flat."""
        factor = _UNIT_FACTOR.get(self.unit.strip().lower())
        return self.amount * factor if factor is not None else Decimal(1)

    @property
    def text(self) -> str:
        """``==tojás==`` / ``mascarpone (==tej==szín)`` — markup, not HTML."""
        name = allergens.mark(self.name, whole_if_unknown=self.allergen)
        subs = allergens.mark(self.sub_ingredients or "")
        return f"{name} ({subs})" if subs else name

    @property
    def line(self) -> str:
        """``250 g mascarpone (…)`` — the production-sheet row."""
        return f"{format_qty(self.amount)} {self.unit} {self.text}"


@dataclass
class IngredientGroup:
    name: str
    ingredients: list[Ingredient] = field(default_factory=list)


def _sorted(items: list[Ingredient]) -> list[Ingredient]:
    return sorted(items, key=lambda i: (-i.weight, i.name.casefold()))


def printed_name(comp: Component) -> str:
    """The name on the documents: the Megjelenítési név EXACTLY as typed if set
    (brand names keep their capitals: Nutella, Lubeca), else the component name
    lower-cased (ingredient lists are lower case; the name may be capitalised for
    the catalogue)."""
    display = (comp.display_name or "").strip()
    return display or comp.name.strip().lower()


def _merge_key(ing: Ingredient) -> tuple[str, str, str]:
    """Label entries merge only when they print the same AND contain the same.

    Two products sharing a printed name (two brands of mascarpone) can have
    different ingredient lists. Merging them would print one list and silently
    drop the other — allergens marked only in the dropped list included — so
    the sub-ingredient list is part of the key (spacing, case and hand-made marks
    the app makes itself are ignored).
    """
    subs = allergens.mark(ing.sub_ingredients or "").casefold()
    return ing.name.strip().casefold(), ing.unit.strip().lower(), subs


def collect(
    session: Session, pairs: list[tuple[int, Decimal]]
) -> tuple[list[Ingredient], list[IngredientGroup]]:
    """(merged list for the label, per-group lists for the sheet), both sorted.

    An offer line belongs to its COMPONENT's group, so sugar used in the sponge AND
    the filling is two components, one per group, that PRINT the same (same name,
    or the same Megjelenítési név). The sheet keeps them in their own columns; the
    label merges by printed name + unit + sub-ingredient list, so the customer
    reads "kristálycukor" once (with the summed amount deciding its place), case
    ignored — while two same-named products with DIFFERENT contents stay two
    entries, each with its own list. Every name is `printed_name()`.

    The Extra group is on neither document (owner's rule): it holds the add-ons of
    a handover, such as candles and sparklers, not what the cake is made of.
    """
    ids = [cid for cid, amount in pairs if amount > 0]
    if not ids:
        return [], []
    comps = {
        c.id: c
        for c in session.scalars(
            select(Component)
            .options(selectinload(Component.group))
            .where(Component.id.in_(ids), Component.type == "ingredient")
        )
    }
    per_group: dict[int, dict[int, Ingredient]] = {}
    for cid, amount in pairs:
        comp = comps.get(cid)
        if comp is None or amount <= 0 or comp.group.name == EXTRA_GROUP_NAME:
            continue
        bucket = per_group.setdefault(comp.group_id, {})
        if cid in bucket:
            bucket[cid].amount += amount
        else:
            bucket[cid] = Ingredient(
                component_id=cid,
                name=printed_name(comp),
                unit=comp.unit,
                amount=amount,
                allergen=comp.allergen,
                sub_ingredients=comp.sub_ingredients,
            )

    merged: dict[tuple[str, str, str], Ingredient] = {}
    for items in per_group.values():
        for ing in items.values():
            seen = merged.get(_merge_key(ing))
            if seen is None:
                merged[_merge_key(ing)] = replace(ing)
            else:
                seen.amount += ing.amount
                # Same name and same contents: either copy flagged → allergen.
                seen.allergen = seen.allergen or ing.allergen

    def order(gid: int) -> tuple[int, str]:
        group = comps[next(iter(per_group[gid]))].group
        return group.sort_order, group.name

    group_list = [
        IngredientGroup(
            name=comps[next(iter(per_group[gid]))].group.name,
            ingredients=_sorted(list(per_group[gid].values())),
        )
        for gid in sorted(per_group, key=order)
    ]
    return _sorted(list(merged.values())), group_list


def allergen_names(ingredients: list[Ingredient]) -> list[str]:
    """Every allergen in the names and sub-ingredient lists, deduplicated."""
    seen: dict[str, None] = {}
    for ing in ingredients:
        seen.update(dict.fromkeys(allergens.names(ing.name, whole_if_unknown=ing.allergen)))
        seen.update(dict.fromkeys(allergens.names(ing.sub_ingredients or "")))
    return list(seen)


# --- 2. render (sandboxed) ----------------------------------------------------


def _add_days(value: dt.date | None, days: int) -> dt.date | None:
    if value is None:
        return None
    return value + dt.timedelta(days=int(days))


def _hu_date(value: dt.date | None) -> str:
    return format_date(value) if value is not None else ""


def _ucfirst(value: Any) -> str:
    """First letter upper-cased, the rest untouched (Jinja's `capitalize` lowers it)."""
    text = "" if value is None or isinstance(value, Undefined) else str(value)
    return text[:1].upper() + text[1:]


# Bounds for the two operators that can blow up memory/CPU from one expression:
# 'x' * 10**10 builds a 10 GB string, 2 ** 1000000000 a ~300 M-digit number. A
# label never needs either; refusing them keeps one saved template from
# OOM-killing the pod.
MAX_REPEAT_LENGTH = 10_000
MAX_EXPONENT = 100


class _Sandbox(ImmutableSandboxedEnvironment):
    intercepted_binops = frozenset({"*", "**"})

    def call_binop(self, context: Any, operator: str, left: Any, right: Any) -> Any:
        if operator == "**" and _is_number(right) and abs(right) > MAX_EXPONENT:
            raise SecurityError(t("documents.exponent_limit", n=MAX_EXPONENT))
        if operator == "*":
            for seq, times in ((left, right), (right, left)):
                if (
                    isinstance(seq, str | list | tuple)
                    and isinstance(times, int)
                    and len(seq) * times > MAX_REPEAT_LENGTH
                ):
                    raise SecurityError(t("documents.repeat_limit", n=MAX_REPEAT_LENGTH))
        return super().call_binop(context, operator, left, right)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float | Decimal) and not isinstance(value, bool)


_env = _Sandbox(
    autoescape=False,  # noqa: S701 — output is plain text, escaped by markup.blocks()
    undefined=Undefined,  # a typo'd variable prints nothing rather than failing
    # No trim_blocks: the chef mostly writes INLINE conditions ("… {% if portions
    # %}torta{% endif %}") at a line end, and trimming would swallow the newline
    # after them — silently merging two paragraphs. `{%- -%}` remains available.
    trim_blocks=False,
    lstrip_blocks=False,
    keep_trailing_newline=False,
)
_env.filters["add_days"] = _add_days
_env.filters["hu_date"] = _hu_date
_env.filters["ucfirst"] = _ucfirst


def validate_template(source: str) -> None:
    """Raise DocumentTemplateError if `source` cannot be saved."""
    if len(source) > MAX_TEMPLATE_LENGTH:
        raise DocumentTemplateError(t("documents.template_too_long", n=MAX_TEMPLATE_LENGTH))
    try:
        _env.parse(source)
    except TemplateError as exc:
        raise DocumentTemplateError(_describe(exc)) from exc


def _describe(exc: TemplateError) -> str:
    line = getattr(exc, "lineno", None)
    where = t("documents.error_line", line=line) if line else ""
    return t("documents.error", where=where, detail=exc.message or exc.__class__.__name__)


@dataclass(frozen=True)
class OfferFacts:
    """The offer data a template may read — plain values only."""

    theme: str | None = None
    flavor: str | None = None
    sponge: str | None = None
    portions: int | None = None
    customer: str | None = None
    due_date: dt.date | None = None


def build_context(
    facts: OfferFacts,
    ingredients: list[Ingredient],
    groups: list[IngredientGroup],
    *,
    table_token: str,
    today: dt.date,
) -> dict[str, Any]:
    return {
        "ingredient_list": ", ".join(i.text for i in ingredients),
        "ingredient_table": table_token,
        "ingredients": ingredients,
        "groups": groups,
        "allergens": allergen_names(ingredients),
        "theme": facts.theme,
        "flavor": facts.flavor,
        "sponge": facts.sponge,
        "portions": facts.portions,
        "customer": facts.customer,
        "due_date": facts.due_date,
        "today": today,
    }


def render_text(source: str, context: dict[str, Any]) -> str:
    try:
        return _env.from_string(source).render(context)
    except TemplateError as exc:
        raise DocumentTemplateError(_describe(exc)) from exc
    except Exception as exc:
        # A runtime slip in the chef's template — {{ 1 / 0 }}, add_days('x'),
        # a number used as a date — is the template's fault, not the server's:
        # report it like a syntax error (friendly 422 page) instead of a 500.
        raise DocumentTemplateError(t("documents.error", where="", detail=exc)) from exc


# --- 3. escape + markup -------------------------------------------------------


def ingredient_table(groups: list[IngredientGroup]) -> Markup:
    """One column per group (Piskóta | Töltelék …), rows sorted within a column."""
    if not groups:
        return Markup("")
    head = "".join(f"<th>{markup.inline(g.name)}</th>" for g in groups)
    depth = max(len(g.ingredients) for g in groups)
    rows = []
    for i in range(depth):
        cells = "".join(
            f"<td>{markup.inline(g.ingredients[i].line) if i < len(g.ingredients) else ''}</td>"
            for g in groups
        )
        rows.append(f"<tr>{cells}</tr>")
    return Markup(  # noqa: S704  # nosec B704 — user values all went through markup.inline()
        f'<table class="ingredients"><thead><tr>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def render_body(
    source: str,
    facts: OfferFacts,
    ingredients: list[Ingredient],
    groups: list[IngredientGroup],
    *,
    today: dt.date,
) -> Markup:
    """Template → safe HTML body (paragraphs), ready for the PDF page."""
    token = f"\x1bTABLE{secrets.token_hex(8)}\x1b"
    context = build_context(facts, ingredients, groups, table_token=token, today=today)
    text = render_text(source, context)
    return markup.blocks(text, {token: ingredient_table(groups)})


# --- 4. PDF -------------------------------------------------------------------


def _no_fetching() -> Any:
    """A WeasyPrint fetcher that allows NO protocol (http, file, data …).

    The documents embed nothing external, so there is nothing to fetch — and
    refusing outright means even a future template change cannot turn the PDF
    renderer into a request-forger (SSRF) or a local-file reader.
    """
    from weasyprint.urls import URLFetcher

    return URLFetcher(allowed_protocols=(), allow_redirects=False, timeout=1)


def html_to_pdf(html: str) -> bytes:
    from weasyprint import HTML  # heavy import (Pango): only when a PDF is asked for

    pdf = HTML(string=html, base_url=None, url_fetcher=_no_fetching()).write_pdf()
    if pdf is None:  # pragma: no cover - write_pdf() without a target returns bytes
        raise ValueError("WeasyPrint returned no PDF")
    return pdf


def html_to_single_page_pdf(build_html: Callable[[float], str], sizes: list[float]) -> bytes:
    """Render with the largest font size in `sizes` (descending) that fits ONE page.

    `build_html(size)` returns the document at that font size. A sticker that
    spills onto a second page is useless, so shrink until it fits; the smallest
    size is used as-is if even that overflows. The largest size is tried first
    (a normal label fits at once: one render), then a binary search — a long
    list costs ~log2(len(sizes)) layouts instead of one per step.
    """
    from weasyprint import HTML

    if not sizes:
        raise ValueError("no font sizes given")
    fetcher = _no_fetching()

    def layout(size: float) -> Any:
        return HTML(string=build_html(size), base_url=None, url_fetcher=fetcher).render()

    best = layout(sizes[0])
    if len(best.pages) > 1:
        best = None
        lo, hi = 1, len(sizes) - 1  # sizes[0] is known not to fit
        while lo <= hi:
            mid = (lo + hi) // 2
            doc = layout(sizes[mid])
            if len(doc.pages) <= 1:
                best, hi = doc, mid - 1  # fits: try a larger font
            else:
                lo = mid + 1
        if best is None:  # nothing fits: the smallest it is
            best = layout(sizes[-1])
    pdf = best.write_pdf()
    if pdf is None:  # pragma: no cover
        raise ValueError("WeasyPrint returned no PDF")
    return pdf
