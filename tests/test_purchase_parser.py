"""Vásárlások, pure parts: the Lidl receipt parser, name matching, pack sizes and
the bookmarklet. No DB.

The receipt fixture is INVENTED content in the real Hungarian layout, as served
by lidl.hu's /mre/api/v1 (Dec 2026). The parser itself was validated against 380
real receipts (every one's lines add up to its printed RÉSZÖSSZEG); each rule
below is one that real data forced.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import urllib.parse
from decimal import Decimal
from pathlib import Path

import pytest

from app.models import Component, PurchaseArticle
from app.services import purchases
from app.services.receipts_lidl import ReceiptFormatError, parse_export, parse_lines, parse_ticket

FIXTURE = Path(__file__).parent / "fixtures" / "lidl_ticket_hu.json"


def _receipt():
    return parse_ticket(json.loads(FIXTURE.read_text(encoding="utf-8")))


def _line(article_id):
    return next(ln for ln in _receipt().lines if ln.article_id == article_id)


# --- receipt parser -------------------------------------------------------------


def test_lines_add_up_to_the_printed_subtotal():
    receipt = _receipt()
    assert receipt.subtotal == Decimal(6853)  # "RÉSZÖSSZEG:  6 853 Ft" (NBSP)
    assert receipt.line_sum == receipt.subtotal
    assert receipt.reconciles


def test_quantity_line_printed_before_the_article_is_not_an_article():
    # "    2,000 db  *  499,00 Ft /db" comes BEFORE "PILOS VAJ  998  B00" and repeats
    # its data-*: counting it would double every multi-buy.
    butter = [ln for ln in _receipt().lines if ln.article_id == "0059587"]
    assert [(ln.quantity, ln.unit_price, ln.amount) for ln in butter] == [
        (Decimal(2), Decimal(499), Decimal(998))
    ]


def test_unindented_repeat_is_a_second_scan_and_is_kept():
    span = (
        '<span id="purchase_list_line_{n}" class="article" data-art-id="1" '
        'data-art-description="LISZT" data-unit-price="177,00">LISZT   177  C00</span>'
    )
    assert len(parse_lines(span.format(n=1) + span.format(n=2))) == 2


def test_weighed_article_is_priced_per_kg():
    strawberry = _line("0080805")
    assert strawberry.weighed
    assert (strawberry.quantity, strawberry.unit_price, strawberry.amount) == (
        Decimal("0.512"),
        Decimal(2998),
        Decimal(1535),  # "1 535", not 535
    )


def test_item_discount_with_lowercase_vat_prefix_is_read():
    # "LIDL PLUS KEDVEZMÉNY  -60 eB00": the 'e' prefix once hid every discount.
    cream = _line("0026724")
    assert cream.discount == Decimal(60)
    assert cream.unit_price == Decimal(359)  # the shelf price stays the shelf price


def test_quote_broken_description_falls_back_to_the_printed_name():
    gouda = _line("0001578")
    assert (gouda.name, gouda.unit_price) == ("MILBONA GOUDA SA", Decimal(519))


def test_nonfood_article_number_suffix_is_stripped():
    assert _line("0521991").name == "CSOMPAPÍR"


def test_raw_lidl_detail_response_is_accepted():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    wrapped = {"type": "HTML", "ticket": raw}
    assert len(parse_ticket(wrapped).lines) == len(_receipt().lines)


def test_export_shape_is_checked():
    with pytest.raises(ReceiptFormatError):
        list(parse_export({"tables": {}}))  # e.g. the app's own data export
    with pytest.raises(ReceiptFormatError):
        list(parse_export({"tickets": [{"id": "x"}]}))  # no date
    assert len(list(parse_export({"tickets": [json.loads(FIXTURE.read_text())]}))) == 1


def test_2021_receipts_without_a_subtotal_reconcile_against_fizetendo():
    html = (
        '<span id="purchase_list_line_1" class="article" data-art-id="0002121" '
        'data-unit-price="249,00" data-art-description="SÜTŐPOR">SÜTŐPOR   249  C00</span>'
        '<span id="purchase_list_line_2" class="article" data-art-id="6009177" '
        'data-unit-price="699,00" data-art-description="MASCARPONE">MASCARPONE   699  B00</span>'
        '<span id="purchase_summary_1">LIDL PLUS KEDVEZMÉNY      -100 eB00</span>'
        '<span id="purchase_summary_2">FIZETENDŐ                  848</span>'
        '<span id="purchase_summary_3">BANKKÁRTYA                 848</span>'
    )
    receipt = parse_ticket(
        {"id": "old", "date": "2021-06-04T10:00:00Z", "htmlPrintedReceipt": html}
    )
    assert receipt.subtotal == Decimal(948)  # 848 paid + 100 basket discount
    assert receipt.reconciles


def test_a_receipt_that_does_not_add_up_is_flagged():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["htmlPrintedReceipt"] = raw["htmlPrintedReceipt"].replace("6 853 Ft", "9 999 Ft")
    assert not parse_ticket(raw).reconciles


# --- matching ---------------------------------------------------------------------

COMPONENTS = [
    Component(id=i, name=name, unit="g")
    for i, name in enumerate(
        [
            "Mascarpone",
            "Laktózmentes mascarpone",
            "Habtejszín",
            "Fehércsoki",
            "Étcsoki",
            "Vaj",
            "Laktózmentes vaj",
            "Porcukor",
            "Vaniliás cukor",
            "Liszt",
            "Mandulaliszt",
            "Kókuszreszelék",
            "Sütőpor",
            "Tej",
            "Eperlekvár",
            "Vaniliás pudingpor",
        ],
        start=1,
    )
]


@pytest.mark.parametrize(
    ("receipt_name", "expected"),
    [
        # Real receipt spellings: upper case, cut at 18 characters.
        ("MASCARPONE", "Mascarpone"),
        ("PILOS VAJ", "Vaj"),
        ("PILOS HABTEJSZÍN 30", "Habtejszín"),
        ("FEHÉR CSOKOLÁDÉ", "Fehércsoki"),  # split words + csokoládé → csoki
        ("FINOMLISZT", "Liszt"),  # head noun last
        ("KÓKUSZRESZELÉK, 25", "Kókuszreszelék"),
        ("SÜTŐPOR", "Sütőpor"),
        ("MASCARPONE LAKTÓZM", "Laktózmentes mascarpone"),  # cut at 18 characters
        ("PUDINGPOR VANÍLIA", "Vaniliás pudingpor"),  # only a suffix differs
    ],
)
def test_right_component_is_the_first_suggestion(receipt_name, expected):
    hits = purchases.suggest(receipt_name, COMPONENTS)
    assert hits and hits[0].component.name == expected
    assert hits[0].score >= purchases.STRONG_MATCH


@pytest.mark.parametrize(
    ("receipt_name", "wrong"),
    [
        ("SERTÉSTARJA SZEL.", "Kókuszreszelék"),  # a fragment inside the compound
        ("GLUTÉNMENTES LISZT", "Mandulaliszt"),  # the receipt is LESS specific
        ("FEHÉR KENYÉR", "Fehércsoki"),  # a prefix is not the head noun
        ("KAKAÓS TEJ 1%", "Tej"),  # cocoa milk is not the component "Tej"
        ("TEJ.-MOGY. DESSZER", "Tej"),
        ("VAJ.KEKSZ TELJ.K(5", "Vaj"),  # butter biscuits
        ("EPER 500G", "Eperlekvár"),  # strawberries; 'EPER' is not shortened
    ],
)
def test_compound_fragments_are_not_strong_matches(receipt_name, wrong):
    for hit in purchases.suggest(receipt_name, COMPONENTS):
        if hit.component.name == wrong:
            assert hit.score < purchases.STRONG_MATCH


def test_unrelated_article_gets_no_suggestion():
    assert purchases.suggest("LEFOLYÓTISZTÍTÓ", COMPONENTS) == []


# --- pack sizes -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("KÓKUSZOLAJ 500ML", (Decimal(500), "ml")),
        ("TÚRÓDESSZERT 5X30G", (Decimal(150), "g")),
        ("FINOMLISZT 1KG", (Decimal(1000), "g")),
        ("TEJ 1,5 L", (Decimal(1500), "ml")),
        ("TOJÁS 10DB", (Decimal(10), "db")),
        ("MASCARPONE", None),
    ],
)
def test_pack_from_name(name, expected):
    assert purchases.pack_from_name(name) == expected


def test_default_pack_respects_the_component_unit():
    oil = PurchaseArticle(name="KÓKUSZOLAJ 500ML", weighed=False)
    assert purchases.default_pack(oil, Component(unit="ml")) == (Decimal(500), False)
    banana = PurchaseArticle(name="BANÁN KG", weighed=True)
    assert purchases.default_pack(banana, Component(unit="g")) == (Decimal(1000), False)


def test_without_a_printed_size_the_base_amount_is_offered_as_a_guess():
    masc = PurchaseArticle(name="MASCARPONE", weighed=False)
    assert purchases.default_pack(masc, Component(unit="g"), Decimal(250)) == (Decimal(250), True)
    oil = PurchaseArticle(name="KÓKUSZOLAJ 500ML", weighed=False)
    # 500 ml printed, component in g: 1 ml ≠ 1 g, so the size is not used.
    assert purchases.default_pack(oil, Component(unit="g"), Decimal(1200)) == (Decimal(1200), True)
    assert purchases.default_pack(masc, Component(unit="g")) == (None, False)


def test_arfigyelo_catalog_reads_packs_in_base_units():
    from io import BytesIO

    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Termék azonosító", "név", "kat", "kat", "lánc", "Egység", "Kiszerelés"])
    ws.append(["lidl-0059587", "Pilos vaj", "", "", "Lidl", "kg", "0,25"])
    ws.append(["lidl-0003031", "Tojás 30", "", "", "Lidl", "db", "30"])
    ws.append(["lidl-0001587", "Tej", "", "", "Lidl", "l", "1"])
    ws.append(["5998", "Bad row", "", "", "Spar", "?", "x"])
    buf = BytesIO()
    wb.save(buf)
    assert purchases.arfigyelo_catalog(buf.getvalue()) == {
        "lidl-0059587": (Decimal(250), "g"),
        "lidl-0003031": (Decimal(30), "db"),
        "lidl-0001587": (Decimal(1000), "ml"),
        "5998": None,  # published, but no usable pack
    }


# --- bookmarklet --------------------------------------------------------------------


def test_bookmarklet_is_one_line_with_every_text_filled_in():
    from app.routers.purchases import bookmarklet_href

    href = bookmarklet_href()
    assert href.startswith("javascript:")
    code = urllib.parse.unquote(href.removeprefix("javascript:"))
    assert "\n" not in code
    assert "__" not in code  # every __PLACEHOLDER__ replaced
    assert "/mre/api/v1/tickets" in code
    assert "lidl\\.hu" in code  # refuses to run anywhere else


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node")
def test_bookmarklet_is_valid_javascript(tmp_path):
    from app.routers.purchases import bookmarklet_href

    script = tmp_path / "bm.js"
    script.write_text(urllib.parse.unquote(bookmarklet_href().removeprefix("javascript:")))
    subprocess.run(["node", "--check", str(script)], check=True)  # noqa: S603, S607  # nosec


_BOOKMARKLET_HARNESS = r"""
const answers = JSON.parse(process.env.ANSWERS);
const failId = process.env.FAIL_ID;
const log = { alerts: [], prompts: 0, downloaded: null };
const items = [
  { id: "t3", date: "2026-12-02T10:00:00+00:00" },
  { id: "t2", date: "2026-11-05T10:00:00+00:00" },
  { id: "t1", date: "2026-10-01T10:00:00+00:00" },
];
globalThis.location = { hostname: "www.lidl.hu" };
globalThis.prompt = () => { log.prompts++; return answers.shift() ?? null; };
globalThis.alert = (m) => log.alerts.push(String(m));
globalThis.fetch = async (url) => {
  const ok = (body) => ({ ok: true, status: 200, json: async () => body });
  const page = /page=(\d+)/.exec(url);
  if (page) return ok({ items: page[1] === "1" ? items : [] });
  const id = /tickets\/([^?]+)/.exec(url)[1];
  if (id === failId) {
    return { ok: false, status: 500, json: async () => { throw new Error("html"); } };
  }
  return ok({ ticket: { htmlPrintedReceipt: "<pre>" + id + "</pre>" } });
};
globalThis.Blob = class { constructor(parts) { this.text = parts.join(""); } };
globalThis.URL.createObjectURL = (b) => { log.downloaded = JSON.parse(b.text); return "blob:x"; };
globalThis.document = {
  createElement: () => ({ click() {}, remove() {} }),
  body: { appendChild() {} },
};
"""


def _run_bookmarklet(tmp_path, answers, fail_id=""):
    import os

    from app.routers.purchases import bookmarklet_href

    code = urllib.parse.unquote(bookmarklet_href().removeprefix("javascript:"))
    script = tmp_path / "run.mjs"
    # The bookmarklet is one async IIFE; await it by wrapping its body's promise.
    script.write_text(
        _BOOKMARKLET_HARNESS
        + "await "
        + code.rstrip(";")
        + ";\nprocess.stdout.write(JSON.stringify(log));\n"
    )
    env = {**os.environ, "ANSWERS": json.dumps(answers), "FAIL_ID": fail_id}
    done = subprocess.run(  # noqa: S603  # nosec B603
        ["node", str(script)],  # noqa: S607  # nosec B607
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return json.loads(done.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node")
def test_bookmarklet_accepts_a_hungarian_date_and_exports_from_that_day(tmp_path):
    log = _run_bookmarklet(tmp_path, ["2026. 11. 1."])
    assert log["downloaded"]["since"] == "2026-11-01"
    assert [t["id"] for t in log["downloaded"]["tickets"]] == ["t3", "t2"]  # t1 is older
    assert log["alerts"][-1].startswith("2 ")


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node")
def test_bookmarklet_reprompts_on_a_date_it_cannot_read(tmp_path):
    log = _run_bookmarklet(tmp_path, ["tegnap", "2026-12-1"])
    assert log["prompts"] == 2
    assert log["downloaded"]["since"] == "2026-12-01"


@pytest.mark.skipif(shutil.which("node") is None, reason="requires node")
def test_bookmarklet_downloads_nothing_when_a_receipt_fails(tmp_path):
    # A half export would look complete; the chef must be told instead.
    log = _run_bookmarklet(tmp_path, ["2026-01-01"], fail_id="t2")
    assert log["downloaded"] is None
    assert "HTTP 500" in log["alerts"][-1]
