"""The allergen finder: what it must mark, what it must leave alone, what it asks."""

from __future__ import annotations

import os
import unicodedata

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import allergens

client = TestClient(app)

needs_db = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="requires DATABASE_URL")


@pytest.mark.parametrize(
    ("text", "marked"),
    [
        # Only the allergen part of a compound.
        ("tejsavópor", "==tej==savópor"),
        ("sovány tejpor", "sovány ==tej==por"),
        ("habtejszín", "hab==tej==szín"),
        ("búzakeményítő", "==búza==keményítő"),
        ("tönkölybúzaliszt", "==tönkölybúza==liszt"),
        # Lecithin is marked unless it is said to be from sunflower or rapeseed.
        ("szójalecitin, szója-lecitin", "==szójalecitin==, ==szója-lecitin=="),
        ("emulgeálószer: lecitinek, E322", "emulgeálószer: ==lecitin==ek, ==E322=="),
        ("lecithin, tojáslecitin", "==lecithin==, ==tojás====lecitin=="),
        ("repceolaj, lecitin", "repceolaj, ==lecitin=="),
        ("lecitinek (repce, szója)", "==lecitin==ek (repce, ==szója==)"),
        ("lecitinek (szója)", "==lecitin==ek (==szója==)"),
        ("lecitinek (napraforgó, szója)", "==lecitin==ek (napraforgó, ==szója==)"),
        ("napraforgóolaj, lecitin", "napraforgóolaj, ==lecitin=="),
        ("lecitin (napraforgóolajban)", "==lecitin== (napraforgóolajban)"),
        ("mandulaliszt", "==mandula==liszt"),
        ("kálium-metabiszulfit", "kálium-metabi==szulfit=="),
        ("mélyalmos tojás", "mélyalmos ==tojás=="),
        # A milk product whose name does not say "tej".
        ("vaj, krémes túró, joghurt", "==vaj==, krémes ==túró==, ==joghurt=="),
        ("vajolaj, laktóz, édes savó", "==vaj==olaj, ==laktóz==, édes ==savó=="),
        # Inflected, upper case, without accents.
        ("búzát és szóját tartalmaz", "==búzá==t és ==szójá==t tartalmaz"),
        ("BÚZALISZT, TEJPOR, SZOJA", "==BÚZA==LISZT, ==TEJ==POR, ==SZOJA=="),
        # Gluten-free oats are still oats (guidance, point 12).
        ("zab - gluténmentes", "==zab== - gluténmentes"),
        # Plant milks and nut butters: the plant only.
        ("mandulatej, zabtej, szójajoghurt", "==mandula==tej, ==zab==tej, ==szója==joghurt"),
        ("tonhal, halolaj, E220", "==tonhal==, ==hal==olaj, ==E220=="),
    ],
)
def test_allergens_are_marked(text, marked):
    assert allergens.mark(text) == marked


@pytest.mark.parametrize(
    "text",
    [
        "savanyúságot szabályozó anyag",  # zab
        "hidegen sajtolt mentaolaj",  # sajt
        "rozsmaring, búzavirág",
        "kakaóvaj, sheavaj, kókuszvaj",
        "kókusztejszín, kókusztejpor, kókusz tej, rizstej",
        "növényi tejszín, növényi habtejszín, vegan mascarpone",
        "tejsav, zsírsavak tejsav-észterei, tejsavbaktériumok",
        "laktózmentes, tejmentes, gluténmentes, tojásmentes",
        "szerecsendió, kókuszdió",
        "zsírsavak mono- és digliceridjei, E471, E2200",
        "napraforgólecitin, napraforgó-lecitin, napraforgó lecitinek",
        "emulgeálószer (lecitinek (napraforgó)), lecitin (E322, napraforgó)",
        "napraforgó lecitin(E322), E322 (napraforgó), E322 napraforgólecitin",
        "repcelecitin, repce-lecitin (E322), lecitinek (repce), lecitin (repcéből)",
        "lecitinek (napraforgó, repce), lecitinek (repce és napraforgó)",
        "halva, rákóczi, laktáz enzim, hajdina",
    ],
)
def test_lookalikes_are_not_marked(text):
    assert allergens.mark(text) == text
    assert allergens.names(text) == []


def test_marks_made_by_hand_still_work():
    # Known words print like the plain text does; unknown ones stay as marked.
    assert allergens.mark("sovány ==tejpor==, ==vaj==") == "sovány ==tej==por, ==vaj=="
    assert allergens.mark("teljes ==mléko==, cukor") == "teljes ==mléko==, cukor"
    # A mark around several ingredients may hide an unknown one: keep all of it.
    assert allergens.mark("==tej, mléko==") == "==tej, mléko=="
    assert allergens.names("==mléko==, tejpor") == ["mléko", "tej"]


def test_the_checkbox_marks_a_name_the_app_does_not_know():
    assert allergens.mark("majonéz", whole_if_unknown=True) == "==majonéz=="
    assert allergens.mark("friss tojás", whole_if_unknown=True) == "friss ==tojás=="
    assert allergens.mark("majonéz") == "majonéz"


def test_names_are_the_common_ones_without_repeats():
    text = "vajolaj, tejpor, tönkölybúza, törökmogyoró, sózott mogyoróvaj, E 223"
    assert allergens.names(text) == ["tej", "búza", "mogyoró", "földimogyoró", "szulfit"]


def test_text_copied_from_a_pdf_is_cleaned():
    decomposed = unicodedata.normalize("NFD", "búzaliszt,\n tojás")
    assert allergens.mark(decomposed) == "==búza==liszt, ==tojás=="
    assert allergens.mark("tej\u00adpor, szó\u200bja") == "==tej==por, ==szója=="


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("cukor, emulgeálószer: lecitinek, aroma", ["lecitin"]),
        ("emulgeálószer (E322 lecitin)", ["lecitin"]),
        ("lecitinek (szója), napraforgó-lecitin, repcelecitin", []),
        ("emulgeálószer (lecitinek (napraforgó))", []),
        ("liszt", ["liszt"]),
        ("finomliszt, glutén, malátakivonat", ["finomliszt", "glutén", "malátakivonat"]),
        ("búzaliszt (glutént tartalmaz), árpamaláta, rizsliszt, gluténmentes", []),
        ("glutén (búza), szentjánoskenyérliszt, lisztkezelőszer", []),
        ("háztartási keksz", ["keksz"]),
    ],
)
def test_unclear_words(text, words):
    assert allergens.unclear(text) == words


def test_label_preview_marks_escapes_and_warns():
    r = client.post(
        "/components/label-preview",
        data={"name": "Étcsoki <b>", "sub_ingredients": "tejpor, lecitinek", "type": "ingredient"},
    )
    assert r.status_code == 200
    assert "étcsoki &lt;b&gt; (<b><u>tej</u></b>por, <b><u>lecitin</u></b>ek)" in r.text
    assert "Nem derül ki, miből készült: lecitin" in r.text


def test_label_preview_is_empty_for_what_is_never_printed():
    for data in ({"name": "Vaj", "type": "service"}, {"name": " ", "type": "ingredient"}):
        assert client.post("/components/label-preview", data=data).text.strip() == ""


@needs_db
def test_edit_form_and_list_show_the_allergens(clean_db, seed_component):
    cid = seed_component("Vaj", "Töltelék", "g", "ingredient", "250", "900")
    form = client.get(f"/components/{cid}/edit").text
    assert "<b><u>vaj</u></b>" in form
    assert client.get("/components/new").status_code == 200
    assert 'title="Allergén: tej"' in client.get("/components").text
