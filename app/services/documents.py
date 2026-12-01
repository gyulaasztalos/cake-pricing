"""Címke (sticker) and Gyártmánylap (production sheet) PDFs for an offer.

Pipeline, deliberately in this order so nothing a user typed can become markup:

1. **Collect** the offer's ingredient lines — only ``type == 'ingredient'``
   (Alapanyag) components, never services or stock items — and sort them by
   amount, descending, as food labelling requires. g and ml compare as equals;
   a ``db`` line (eggs, lemons) counts as **1 g whatever the count** (owner's
   rule: the piece count says nothing about weight). The label merges a
   component used in several groups; the production sheet keeps one column per
   group (Piskóta | Töltelék …), as the sheet's format asks.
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
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from jinja2 import TemplateError, Undefined
from jinja2.sandbox import ImmutableSandboxedEnvironment
from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Component
from app.services import markup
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
        """``==tojás==`` / ``mascarpone (tejszín, ==tej==)`` — markup, not HTML."""
        name = markup.allergen(self.name) if self.allergen else self.name
        subs = " ".join((self.sub_ingredients or "").split())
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


def collect(
    session: Session, pairs: list[tuple[int, Decimal]]
) -> tuple[list[Ingredient], list[IngredientGroup]]:
    """(merged list for the label, per-group lists for the sheet), both sorted."""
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
    merged: dict[int, Ingredient] = {}
    groups: dict[int, tuple[int, str, dict[int, Ingredient]]] = {}
    for cid, amount in pairs:
        comp = comps.get(cid)
        if comp is None or amount <= 0:
            continue
        for bucket in (
            merged,
            groups.setdefault(comp.group_id, (comp.group.sort_order, comp.group.name, {}))[2],
        ):
            if cid in bucket:
                bucket[cid].amount += amount
            else:
                bucket[cid] = Ingredient(
                    component_id=cid,
                    name=comp.name,
                    unit=comp.unit,
                    amount=amount,
                    allergen=comp.allergen,
                    sub_ingredients=comp.sub_ingredients,
                )
    group_list = [
        IngredientGroup(name=name, ingredients=_sorted(list(items.values())))
        for _order, name, items in sorted(groups.values(), key=lambda g: (g[0], g[1]))
    ]
    return _sorted(list(merged.values())), group_list


_ALLERGEN_MARK = re.compile(r"==(\S(?:[^\n]*?\S)?)==")


def allergen_names(ingredients: list[Ingredient]) -> list[str]:
    """Every allergen, flagged or marked inside a sub-ingredient list, deduplicated."""
    seen: dict[str, str] = {}
    for ing in ingredients:
        found = ([ing.name] if ing.allergen else []) + _ALLERGEN_MARK.findall(
            ing.sub_ingredients or ""
        )
        for name in found:
            seen.setdefault(name.strip().casefold(), name.strip())
    return list(seen.values())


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


_env = ImmutableSandboxedEnvironment(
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
        raise DocumentTemplateError(f"A sablon túl hosszú (max. {MAX_TEMPLATE_LENGTH} karakter).")
    try:
        _env.parse(source)
    except TemplateError as exc:
        raise DocumentTemplateError(_describe(exc)) from exc


def _describe(exc: TemplateError) -> str:
    line = getattr(exc, "lineno", None)
    where = f" ({line}. sor)" if line else ""
    return f"Sablonhiba{where}: {exc.message or exc.__class__.__name__}"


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
        raise DocumentTemplateError(f"Sablonhiba: {exc}") from exc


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
    """Render with the largest font size in `sizes` that still fits ONE page.

    `build_html(size)` returns the document at that font size. A sticker that
    spills onto a second page is useless, so shrink until it fits; the smallest
    size is used as-is if even that overflows.
    """
    from weasyprint import HTML

    if not sizes:
        raise ValueError("no font sizes given")
    fetcher = _no_fetching()
    for size in sizes:
        doc = HTML(string=build_html(size), base_url=None, url_fetcher=fetcher).render()
        if len(doc.pages) <= 1:
            break
    pdf = doc.write_pdf()
    if pdf is None:  # pragma: no cover
        raise ValueError("WeasyPrint returned no PDF")
    return pdf
