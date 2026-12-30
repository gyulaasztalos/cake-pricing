"""Címke / Gyártmánylap: markup, ordering, sandboxed templates, PDFs, Settings."""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import documents as doc
from app.services import markup

client = TestClient(app)

needs_db = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="requires DATABASE_URL")

TODAY = dt.date(2026, 12, 1)


def _ing(name, unit, amount, *, allergen=False, subs=None, cid=1):
    return doc.Ingredient(
        component_id=cid,
        name=name,
        unit=unit,
        amount=Decimal(amount),
        allergen=allergen,
        sub_ingredients=subs,
    )


# --- markup -------------------------------------------------------------------


def test_markup_renders_the_three_markers():
    assert markup.inline("==tej==") == "<b><u>tej</u></b>"
    assert markup.inline("**vaj**") == "<b>vaj</b>"
    assert markup.inline("__helyben__") == "<u>helyben</u>"
    # Allergen marker inside a sub-ingredient list, nested parentheses kept.
    out = markup.inline("tejszín, ==tej== (E407), víz")
    assert out == "tejszín, <b><u>tej</u></b> (E407), víz"


def test_markup_escapes_everything_first():
    # A customer-typed theme arrives through intake: it must never become a tag.
    out = markup.inline('<img src="http://x/">**<script>**')
    assert "<img" not in out and "<script>" not in out
    assert "&lt;img" in out and "<b>&lt;script&gt;</b>" in out


def test_markup_needs_hugging_markers_and_never_spans_lines():
    assert markup.inline("2 ** 3 ** 4") == "2 ** 3 ** 4"
    assert "<b>" not in markup.blocks("**eleje\nvége**")
    assert markup.inline("a == b") == "a == b"


def test_blocks_make_paragraphs_and_swap_the_table_token():
    token = "\x1bTOK\x1b"  # noqa: S105 — a placeholder, not a secret
    html = markup.blocks("A\nB\n\n" + token + "\n\nC " + token, {token: markup.Markup("<t/>")})
    assert html == "<p>A<br>B</p>\n<t/>\n<p>C <t/></p>"


# --- ordering -----------------------------------------------------------------


def test_g_and_ml_compare_equally_and_a_db_line_weighs_one_gram():
    items = doc._sorted(
        [
            _ing("tojás", "db", "7"),  # 7 pieces still count as 1 g
            _ing("tejszín", "ml", "250"),
            _ing("cukor", "g", "140"),
            _ing("vanília", "g", "2"),
            _ing("mascarpone", "g", "250"),
        ]
    )
    assert [i.name for i in items] == ["mascarpone", "tejszín", "cukor", "vanília", "tojás"]


def test_ingredient_text_marks_allergens_and_appends_sub_ingredients():
    egg = _ing("tojás", "db", "7", allergen=True)
    masc = _ing("mascarpone", "g", "250", subs="tejszín, ==tej==, E234")
    assert egg.text == "==tojás=="
    assert masc.text == "==mascarpone== (==tej==szín, ==tej==, E234)"
    assert masc.line == "250 g ==mascarpone== (==tej==szín, ==tej==, E234)"
    assert _ing("só", "g", "2.5").line == "2,5 g só"  # Hungarian decimal comma


def test_allergen_names_collects_flags_and_marked_sub_ingredients():
    items = [
        _ing("búzaliszt", "g", "140", allergen=True),
        _ing("mascarpone", "g", "250", subs="tejszín (==tej==), ==Tej==, víz"),
    ]
    assert doc.allergen_names(items) == ["búza", "tej"]


# --- templates ----------------------------------------------------------------


def _body(source, *, portions=None, items=None, groups=None, **facts):
    items = doc._sorted(items or [])  # as collect() hands them over
    return doc.render_body(
        source,
        doc.OfferFacts(portions=portions, **facts),
        items,
        groups or [],
        today=TODAY,
    )


def test_default_label_says_torta_with_portions_and_desszert_without():
    items = [_ing("tojás", "db", "2", allergen=True), _ing("liszt", "g", "100")]
    with_slices = _body(doc.DEFAULT_LABEL_TEMPLATE, portions=12, flavor="citrom", items=items)
    assert "<b>Citrom torta</b> (12 szeletes)" in with_slices
    # Sorted (liszt 100 g before the 1-g egg line), allergen bold + underlined.
    assert "liszt, <b><u>tojás</u></b>" in with_slices
    # Due date absent → today + 3 days.
    assert "2026-12-04" in with_slices

    no_slices = _body(doc.DEFAULT_LABEL_TEMPLATE, flavor="citrom", items=items)
    assert "<b>Citrom desszert</b>" in no_slices and "szeletes" not in no_slices


def test_template_values_are_escaped_after_rendering():
    html = _body("{{ theme }}", theme="<script>alert(1)</script>")
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_production_sheet_table_has_one_column_per_group():
    groups = [
        doc.IngredientGroup("Piskóta", [_ing("liszt", "g", "140"), _ing("tojás", "db", "7")]),
        doc.IngredientGroup("Töltelék", [_ing("mascarpone", "g", "250", subs="==tej==")]),
    ]
    html = _body(doc.DEFAULT_PRODUCTION_SHEET_TEMPLATE, portions=16, flavor="citrom", groups=groups)
    assert "<th>Piskóta</th><th>Töltelék</th>" in html
    assert "<td>140 g liszt</td><td>250 g <b><u>mascarpone</u></b> (<b><u>tej</u></b>)</td>" in html
    assert "<td>7 db <b><u>tojás</u></b></td><td></td>" in html
    assert "<u>helyben átvétel</u>" in html
    # The table is a block of its own, never nested in a <p>.
    assert "<p><table" not in html


def test_sandbox_blocks_python_internals():
    with pytest.raises(doc.DocumentTemplateError):
        _body("{{ ''.__class__.__mro__[1].__subclasses__() }}")
    with pytest.raises(doc.DocumentTemplateError):
        _body("{{ ingredients.append(1) }}", items=[_ing("x", "g", "1")])


def test_sandbox_refuses_huge_repeats_and_exponents_but_allows_small_ones():
    for bomb in (
        "{{ 'x' * 10**10 }}",
        "{{ 10**10 * 'x' }}",
        "{{ 2 ** 1000000000 }}",
        "{{ [1] * 99999 }}",
    ):
        with pytest.raises(doc.DocumentTemplateError):
            _body(bomb)
    assert _body("{{ '-' * 3 }} {{ 2 ** 10 }} {{ 3 * 4 }}") == "<p>--- 1024 12</p>"


def test_validate_template_reports_the_line_of_a_syntax_error():
    with pytest.raises(doc.DocumentTemplateError, match="2. sor"):
        doc.validate_template("ok\n{% if %}")
    with pytest.raises(doc.DocumentTemplateError):
        doc.validate_template("x" * (doc.MAX_TEMPLATE_LENGTH + 1))
    doc.validate_template(doc.DEFAULT_LABEL_TEMPLATE)
    doc.validate_template(doc.DEFAULT_PRODUCTION_SHEET_TEMPLATE)


def test_a_misspelt_variable_prints_nothing_instead_of_failing():
    assert _body("A{{ ingredeint_list }}B") == "<p>AB</p>"


def test_runtime_errors_in_a_template_are_template_errors():
    with pytest.raises(doc.DocumentTemplateError):
        _body("{{ 1 / 0 }}")
    with pytest.raises(doc.DocumentTemplateError):
        _body("{{ today | add_days('x') }}")


def test_an_inline_condition_at_a_line_end_keeps_the_paragraph_break():
    html = _body("A{% if portions %} torta{% endif %}\n\nB", portions=8)
    assert html == "<p>A torta</p>\n<p>B</p>"


# --- PDF ----------------------------------------------------------------------


def test_label_shrinks_its_font_until_it_fits_one_page():
    tried: list[float] = []

    def page(size: float) -> str:
        tried.append(size)
        return (
            "<style>@page{size:40mm 30mm;margin:2mm}</style>"
            f"<body style='font-size:{size}pt'>" + "liszt, " * 60 + "</body>"
        )

    sizes = [x / 2 for x in range(20, 3, -1)]  # 10 … 2 pt, 17 steps
    pdf = doc.html_to_single_page_pdf(page, sizes)
    assert pdf.startswith(b"%PDF")
    assert tried[0] == 10.0 and len(tried) > 1  # it really had to shrink
    # Largest first, then a binary search — not one layout per 0.5 pt step.
    assert len(tried) <= 1 + 5 + 1

    tried.clear()
    doc.html_to_single_page_pdf(page, [2.0])
    assert tried == [2.0]


def test_pdf_renderer_fetches_nothing(monkeypatch):
    import urllib.request

    def boom(*a, **k):  # pragma: no cover - the point is that it is never called
        raise AssertionError("WeasyPrint tried to fetch a URL")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", boom)
    pdf = doc.html_to_pdf(
        '<img src="http://169.254.169.254/latest"><link rel=stylesheet href="file:///etc/passwd">'
    )
    assert pdf.startswith(b"%PDF")


# --- DB-backed ----------------------------------------------------------------


def _component(
    session, name, group, unit, *, ctype="ingredient", allergen=False, subs=None, display=None
):
    from app.models import Component, Group

    gid = session.query(Group).filter_by(name=group).one().id
    c = Component(
        name=name,
        group_id=gid,
        unit=unit,
        type=ctype,
        allergen=allergen,
        sub_ingredients=subs,
        display_name=display,
    )
    session.add(c)
    session.commit()
    return c.id


@pytest.fixture
def session():
    from app.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@needs_db
def test_collect_keeps_only_alapanyag_merges_groups_and_orders(clean_db, session):
    sugar = _component(session, "kristálycukor", "Piskóta", "g")
    egg = _component(session, "tojás", "Piskóta", "db", allergen=True)
    cream = _component(session, "tejszín", "Töltelék", "ml", allergen=True)
    labour = _component(session, "Munkadíj", "Alap", "db", ctype="service")
    box = _component(session, "Doboz", "Doboz", "db", ctype="stock_item")

    merged, groups = doc.collect(
        session,
        [
            (sugar, Decimal(140)),
            (egg, Decimal(7)),
            (cream, Decimal(250)),
            (sugar, Decimal(100)),  # the filling's sugar
            (labour, Decimal(3)),
            (box, Decimal(1)),
            (egg, Decimal(0)),  # an empty line is ignored
        ],
    )
    assert [(i.name, i.amount) for i in merged] == [
        ("tejszín", 250),
        ("kristálycukor", 240),  # merged for the label
        ("tojás", 7),
    ]
    assert [g.name for g in groups] == ["Piskóta", "Töltelék"]  # sort_order, no Alap/Doboz
    assert [i.name for i in groups[0].ingredients] == ["kristálycukor", "tojás"]


@needs_db
def test_same_named_products_with_different_contents_stay_apart_on_the_label(clean_db, session):
    brand_a = _component(
        session, "Mascarpone A", "Töltelék", "g", subs="tejszín, ==tej==", display="mascarpone"
    )
    brand_b = _component(
        session,
        "Mascarpone B",
        "Töltelék",
        "g",
        subs="tejszín, ==tej==, ==szója== lecitin",
        display="mascarpone",
    )
    # Same contents, only spacing, case and hand-made marks differ → still ONE entry.
    brand_c = _component(
        session, "Mascarpone C", "Burkolat", "g", subs="Tejszín,  tej", display="mascarpone"
    )

    merged, groups = doc.collect(
        session, [(brand_a, Decimal(250)), (brand_b, Decimal(100)), (brand_c, Decimal(50))]
    )
    assert [(i.name, i.amount, i.sub_ingredients) for i in merged] == [
        ("mascarpone", 300, "tejszín, ==tej=="),  # A + C merged
        ("mascarpone", 100, "tejszín, ==tej==, ==szója== lecitin"),  # B kept whole
    ]
    # No allergen is lost: the one only B carries is still listed.
    assert doc.allergen_names(merged) == ["tej", "szója", "lecitin"]
    html = _body("{{ ingredient_list }}", items=merged)
    assert html.count("<b><u>mascarpone</u></b> (<b><u>tej</u></b>szín, <b><u>tej</u></b>") == 2
    assert "<b><u>szója</u></b> <b><u>lecitin</u></b>)" in html
    # The production sheet never merged: each product keeps its own row.
    assert [i.amount for i in groups[0].ingredients] == [250, 100]


@needs_db
def test_same_named_components_merge_on_the_label_but_keep_their_columns(clean_db, session):
    sponge_sugar = _component(session, "kristálycukor", "Piskóta", "g")
    filling_sugar = _component(session, "Kristálycukor", "Töltelék", "g")
    flour = _component(session, "búzaliszt", "Piskóta", "g", allergen=True)

    merged, groups = doc.collect(
        session,
        [(sponge_sugar, Decimal(140)), (flour, Decimal(200)), (filling_sugar, Decimal(100))],
    )
    assert [(i.name.casefold(), i.amount) for i in merged] == [
        ("kristálycukor", 240),  # once, and 240 g outranks the 200 g flour
        ("búzaliszt", 200),
    ]
    assert [[(i.name, i.amount) for i in g.ingredients] for g in groups] == [
        [("búzaliszt", 200), ("kristálycukor", 140)],
        [("kristálycukor", 100)],  # printed lower-case
    ]


@needs_db
def test_documents_print_the_display_name_as_typed_or_the_name_lower_cased(clean_db, session):
    plain = _component(session, "Búzaliszt BL55", "Piskóta", "g", allergen=True)
    renamed = _component(
        session, "Kristálycukor (töltelék)", "Töltelék", "g", display="Kristálycukor"
    )
    sponge_sugar = _component(session, "kristálycukor", "Piskóta", "g")
    brand = _component(session, "MOGYORÓKRÉM", "Töltelék", "g", display=" Nutella ")
    blank = _component(session, "Tojás M", "Piskóta", "db", display="   ")

    merged, groups = doc.collect(
        session,
        [
            (sponge_sugar, Decimal(140)),  # first seen: its spelling is printed
            (plain, Decimal(140)),
            (renamed, Decimal(100)),
            (brand, Decimal(50)),
            (blank, Decimal(7)),
        ],
    )
    # The display name keeps its capitals; the plain name is lower-cased; the two
    # sugars still merge into ONE label entry (case is ignored when merging).
    assert [(i.name, i.amount) for i in merged] == [
        ("kristálycukor", 240),
        ("búzaliszt bl55", 140),
        ("Nutella", 50),
        ("tojás m", 7),  # a blank display name falls back to the name
    ]
    assert [i.name for i in groups[1].ingredients] == ["Kristálycukor", "Nutella"]
    assert doc.allergen_names(merged) == ["búza", "tojás"]
    html = _body("{{ ingredient_list }}", items=merged)
    assert html == (
        "<p>kristálycukor, <b><u>búza</u></b>liszt bl55, Nutella, <b><u>tojás</u></b> m</p>"
    )


def _offer_form(session, **extra):
    from app.models import Customer

    cust = Customer(name="Kiss Anna")
    session.add(cust)
    session.commit()
    egg = _component(session, "tojás", "Piskóta", "db", allergen=True)
    masc = _component(session, "mascarpone", "Töltelék", "g", subs="tejszín, ==tej==")
    return {
        "customer_id": str(cust.id),
        "flavor": "citrom",
        "portions": "16",
        "due_date": "2026-12-24",
        "component_id": [str(egg), str(masc)],
        "amount": ["7", "250"],
        **extra,
    }


@needs_db
def test_label_and_production_sheet_endpoints_return_inline_pdfs(clean_db, session):
    form = _offer_form(session)
    for url in ("/offers/label.pdf", "/offers/production-sheet.pdf"):
        r = client.post(url, data=form)
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "application/pdf"
        assert r.headers["content-disposition"].startswith("inline;")
        assert r.content.startswith(b"%PDF")


@needs_db
def test_neither_document_lists_the_extra_group(clean_db, session, monkeypatch):
    from app.models import AppSettings

    row = session.get(AppSettings, 1)
    row.label_template = row.production_sheet_template = (
        "{{ ingredient_table }}\n\n{{ ingredient_list }} | {{ allergens }}"
        "{% for g in groups %} [{{ g.name }}]{% endfor %}"
    )
    session.commit()
    form = _offer_form(session)
    nuts = _component(session, "pisztácia", "Extra", "g")
    form["component_id"].append(str(nuts))
    form["amount"].append("30")

    pages: list[str] = []

    def capture(html: str) -> bytes:
        pages.append(html)
        return b"%PDF"

    monkeypatch.setattr(doc, "html_to_pdf", capture)
    monkeypatch.setattr(
        doc, "html_to_single_page_pdf", lambda build, sizes: capture(build(sizes[0]))
    )
    for url in ("/offers/production-sheet.pdf", "/offers/label.pdf"):
        assert client.post(url, data=form).status_code == 200
    assert len(pages) == 2
    for page in pages:
        assert "mascarpone" in page and "[Töltelék]" in page
        assert "Extra" not in page and "pisztácia" not in page


@needs_db
def test_a_broken_saved_template_shows_an_error_page_not_a_500(clean_db, session):
    from app.models import AppSettings

    row = session.get(AppSettings, 1)
    row.label_template = "{{ portions | add_days('x') }}"
    session.commit()
    r = client.post("/offers/label.pdf", data=_offer_form(session))
    assert r.status_code == 422
    assert "Sablonhiba" in r.text and "/settings#documents" in r.text


@needs_db
def test_settings_saves_templates_and_size(clean_db, session):
    from app.models import AppSettings

    r = client.post(
        "/settings/documents",
        data={
            "label_template": "Saját {{ ingredient_list }}",
            "production_sheet_template": doc.DEFAULT_PRODUCTION_SHEET_TEMPLATE.replace(
                "\n", "\r\n"
            ),  # unchanged (browser line endings) → stays on the default
            "label_width_mm": "60",
            "label_height_mm": "40",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    session.expire_all()
    row = session.get(AppSettings, 1)
    assert row.label_template == "Saját {{ ingredient_list }}\n"
    assert row.production_sheet_template is None
    assert (row.label_width_mm, row.label_height_mm) == (60, 40)
    page = client.get("/settings").text
    assert "Saját {{ ingredient_list }}" in page


@needs_db
def test_settings_refuses_a_broken_template_and_keeps_the_text(clean_db, session):
    from app.models import AppSettings

    r = client.post(
        "/settings/documents",
        data={
            "label_template": "{% if portions %}torta",
            "production_sheet_template": "",
            "label_width_mm": "10",
            "label_height_mm": "70",
        },
    )
    assert r.status_code == 422
    assert "Sablonhiba" in r.text
    assert "{% if portions %}torta" in r.text  # the chef's text is not lost
    assert "20 és 300 mm" in r.text
    session.expire_all()
    assert session.get(AppSettings, 1).label_template is None


@needs_db
def test_backup_carries_the_document_settings(clean_db, session):
    from app.models import AppSettings
    from app.services import portability

    row = session.get(AppSettings, 1)
    row.label_template = "Saját {{ ingredient_list }}"
    row.label_width_mm = 58
    session.commit()
    bundle = portability.export_bundle(session)
    assert bundle["tables"]["app_settings"][0]["label_template"] == "Saját {{ ingredient_list }}"

    row.label_template, row.label_width_mm = None, 100
    session.commit()
    portability.import_bundle(session, bundle)
    session.commit()
    session.expire_all()
    restored = session.get(AppSettings, 1)
    assert (restored.label_template, restored.label_width_mm) == ("Saját {{ ingredient_list }}", 58)

    # An older backup without settings leaves the current ones alone.
    del bundle["tables"]["app_settings"]
    portability.import_bundle(session, bundle)
    session.commit()
    session.expire_all()
    assert session.get(AppSettings, 1).label_width_mm == 58


@needs_db
def test_component_form_saves_allergen_and_sub_ingredients(clean_db, session):
    from app.models import Component, Group

    gid = session.query(Group).filter_by(name="Töltelék").one().id
    r = client.post(
        "/components",
        data={
            "name": "mascarpone",
            "group_id": str(gid),
            "unit": "g",
            "type": "ingredient",
            "active": "true",
            "allergen": "true",
            "display_name": "  Mascarpone krém ",
            "sub_ingredients": "tejszín,\n==tej==,  víz",
            "base_amount": "250",
            "base_price": "900",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    comp = session.query(Component).filter_by(name="mascarpone").one()
    assert comp.allergen is True
    assert comp.sub_ingredients == "tejszín, ==tej==, víz"  # one line: it goes in (…)
    assert comp.display_name == "Mascarpone krém"  # stored verbatim; PDFs lower-case it

    r = client.post(
        f"/components/{comp.id}",
        data={"name": "mascarpone", "group_id": str(gid), "unit": "g", "sub_ingredients": " "},
        follow_redirects=False,
    )
    assert r.status_code == 303
    session.expire_all()
    comp = session.get(Component, comp.id)
    assert comp.allergen is False and comp.sub_ingredients is None
    assert comp.display_name is None  # cleared → the name is printed again


@needs_db
def test_offer_form_has_both_buttons_after_save(clean_db):
    html = client.get("/offers/new").text
    save = html.index('<button type="submit">')
    label = html.index('formaction="/offers/label.pdf"')
    sheet = html.index('formaction="/offers/production-sheet.pdf"')
    # Enter in a field submits via the FIRST submit button — it must be Save.
    assert save < label < sheet
    assert html.count('formtarget="_blank"') == 2
