"""Finds the allergens in a plain Hungarian ingredient text.

The chef types the manufacturer's list as plain text; this module decides which
part is printed bold + underlined on the Címke / Gyártmánylap. The substances are
the 14 groups of Annex II of Regulation (EU) 1169/2011. The regulation names
substances, not Hungarian words, so the word list below is ours.

Only the allergen part of a compound is marked ("tej" in "tejpor"), as point 16
of the Commission's guidance C(2017) 4864 allows. A word that names a product of
an allergen without containing its name ("vaj", "sajt") is marked itself.

Two kinds of mistake are possible, and they are not equal: a missed allergen is a
health risk, a needless mark is only ugly. Add an exception to `_NOT_ALLERGEN`
only for a whole word or phrase that can never contain the allergen, and cover
both directions in tests/test_allergens.py.

Lecithin (E322) is always marked, unless the text says it is from sunflower or
rapeseed: the owner's rule, because it is usually soy and the manufacturers often
leave that out.

The app cannot know what the text does not say: `unclear()` lists the words whose
source is missing ("lecitinek", "liszt"), for a warning on the component form.
"""

from __future__ import annotations

import re
import unicodedata

from app.services import markup

# Not preceded by a letter: "zab" but not "szabályozó".
_START = r"(?<!\w)"

_E322 = r"E[ -]?322\w*"
# What lecithin can be made from without being an allergen.
_OILSEED = r"(?:napraforgó|repc[eé])(?:mag)?(?:b[óő]l)?"

# Words that contain an allergen's name but not the allergen. Matched first.
_NOT_ALLERGEN = (
    r"\w+mentes\w*",  # laktózmentes, tejmentes, tojásmentes
    r"tejsav(?![óo])\w*",  # lactic acid and its bacteria; "tejsavó" is whey
    r"(?:kakaó|shea|karité|kókusz|pálma|mangó|alma|szilva)[ -]?vaj\w*",
    r"(?:kókusz|rizs|mák|köles)[ -]?tej\w*",
    r"(?:növényi|veg[aá]n)[ -](?:hab|krém)?(?:tej|vaj|sajt|joghurt|mascarpone|túró|kefir)\w*",
    r"sajtol\w*",  # hidegen sajtolt
    r"(?:szerecsen|kókusz|kóla)dió\w*",
    r"búzavirág\w*",
    # "napraforgó-lecitin (E322)", "repcelecitin", "lecitinek (napraforgó)". The
    # bracket must name nothing else, so "(napraforgó, szója)" is still marked.
    rf"(?:{_E322} ?[(-]? ?)?{_OILSEED}[ -]?lecith?in\w*(?: ?\({_E322}\))?",
    (
        rf"(?:lecith?in\w*|{_E322})(?: ?\({_E322}\))? ?"
        rf"\((?:{_E322}[,:;]? ?)?{_OILSEED}(?:(?:, ?| és | vagy | ?/ ?){_OILSEED})*\)"
    ),
)

# What the allergen is called in {{ allergens }} → the words that mean it.
# Vowel-final words allow the long vowel of their inflected forms (búzát).
_ALLERGENS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Before "mogyoró": these are peanuts, not hazelnuts.
    ("földimogyoró", (r"földi ?mogyor[óo]", r"amerikai mogyor[óo]", r"mogyor[óo](?=[ -]?vaj)")),
    ("mogyoró", (r"török ?mogyor[óo]", r"mogyor[óo]")),
    ("mandula", (r"mandul[aá]",)),
    ("pisztácia", (r"piszt[áa]ci[aá]",)),
    ("kesudió", (r"kesudió", r"kesu(?!\w)")),
    ("pekándió", (r"pek[áa]ndió", r"pekán")),
    ("brazil dió", (r"brazil ?dió", r"paradió")),
    ("makadámia", (r"makad[áa]mi[aá](?:dió)?", r"queenslandi dió")),
    ("dió", (r"dió",)),
    ("búza", (r"(?:tönköly|durum)?b[úu]z[aá]", r"tönköly", r"kamut")),
    ("rozs", (_START + r"rozs(?!maring|d)",)),
    ("árpa", (_START + r"(?:sör)?árp[aá]",)),
    ("zab", (_START + r"zab",)),
    ("tojás", (r"toj[áa]s", r"lizozim", r"ovalbumin")),
    ("szója", (r"sz[óo]ja[ -]?lecith?in", r"sz[óo]j[aá]", _START + r"tofu")),
    ("lecitin", (r"lecith?in", _START + _E322)),
    (
        "tej",
        (
            r"tej",
            r"laktóz",
            r"kazein",
            r"laktalbumin",
            r"laktoglobulin",
            _START + r"savó",
            _START + r"író(?:por)?(?!\w)",
            r"vaj",
            r"sajt",
            r"joghurt",
            r"kefir",
            r"túró",
            r"mascarpone",
            r"mozzarella",
            r"ricotta",
        ),
    ),
    ("zeller", (r"zeller",)),
    ("mustár", (r"must[áa]r",)),
    ("szezámmag", (r"szez[áa]m(?:mag)?", r"tahini")),
    ("szulfit", (r"szulfit", r"kén-?dioxid", _START + r"E[ -]?22[0-8](?!\d)")),
    ("csillagfürt", (r"csillagfürt", _START + r"lupin")),
    (
        "hal",
        (
            _START + r"(?:ton|tőke)?hal(?!\w)",
            _START + r"hal(?=liszt|olaj|fehérje|zselatin|kivonat|ikra|at\b|ból\b)",
            r"szardella",
            r"ajóka",
            r"lazac",
        ),
    ),
    ("rák", (_START + r"rák(?!\w)", _START + r"rák(?=fél|hús|olló)", r"garnél[aá]", r"homár")),
    ("puhatestű", (r"puhatestű", r"kagyló", r"tintahal", r"osztrig[aá]")),
)

_FINDER = re.compile(
    "|".join(
        [f"(?P<skip>{'|'.join(_NOT_ALLERGEN)})"]
        + [f"(?P<a{n}>{'|'.join(words)})" for n, (_, words) in enumerate(_ALLERGENS)]
    ),
    re.IGNORECASE,
)
# A plant "milk", "butter" or "yoghurt": the plant counts, the dairy word does not.
_AFTER_PLANT = re.compile(r"[ -]?(?:tej|vaj|sajt|joghurt)\w*", re.IGNORECASE)
_PLANTS = frozenset(
    {
        "földimogyoró",
        "mogyoró",
        "mandula",
        "pisztácia",
        "kesudió",
        "dió",
        "zab",
        "szója",
        "szezámmag",
    }
)

# What the chef marked by hand: ==x==.
_BY_HAND = re.compile(r"==(\S(?:[^\n]*?\S)?)==")
# Characters a copied label can carry inside a word: soft hyphen, zero-width ones.
_INVISIBLE = re.compile("[\u00ad\u200b\u200c\u200d\u2060\ufeff]")

# One ingredient of a list, for looking around an unclear word.
_ITEM = re.compile(r"[^,;:]+")
_LECITHIN = re.compile(r"lecit(?:h)?in", re.IGNORECASE)
_LECITHIN_SOURCE = re.compile(r"sz[óo]ja|napraforgó|repce|tojás", re.IGNORECASE)
_CEREAL_WORD = re.compile(
    r"(?<!\w)(?:(?:finom|sima|rétes|kenyér|sütemény|torta)?liszt(?:keverék)?(?!\w)"
    r"|glutén(?!mentes)\w*|maláta\w*)",
    re.IGNORECASE,
)
_CEREAL_SOURCE = re.compile(
    r"b[úu]z[aá]|rozs|árpa|zab|tönköly|kamut|rizs|kukorica|hajdina|köles|mandula|kókusz",
    re.IGNORECASE,
)
_SWEET = re.compile(r"(?<!\w)(?:marcipán|nugát|praliné|keksz|piskóta|ostya)\w*", re.IGNORECASE)


def clean(text: str) -> str:
    """`text` on one line, accents composed, invisible characters removed.

    macOS and PDFs can hand over "é" as "e" + accent; no word would match then.
    """
    return " ".join(_INVISIBLE.sub("", unicodedata.normalize("NFC", text)).split())


def _find(text: str) -> list[tuple[int, int, str]]:
    """(start, end, allergen) of every allergen word, left to right."""
    found: list[tuple[int, int, str]] = []
    pos = 0
    while match := _FINDER.search(text, pos):
        pos = match.end()
        group = match.lastgroup or "skip"
        if group == "skip":
            continue
        name = _ALLERGENS[int(group[1:])][0]
        found.append((match.start(), match.end(), name))
        # "mandulatej": the milk word right after a plant is not milk.
        if name in _PLANTS and (dairy := _AFTER_PLANT.match(text, pos)):
            pos = dairy.end()
    return found


def _mark_plain(text: str) -> str:
    out: list[str] = []
    pos = 0
    for start, end, _name in _find(text):
        out += [text[pos:start], markup.allergen(text[start:end])]
        pos = end
    return "".join(out) + text[pos:]


def _split_by_hand(text: str) -> list[tuple[str, bool]]:
    """`text` as (part, marked by hand) pairs.

    A hand mark around ONE ingredient the app recognises itself is dropped, so
    "==tejpor==" prints like a plain "tejpor". Any other is kept as it is.
    """
    parts: list[tuple[str, bool]] = []
    pos = 0
    for match in _BY_HAND.finditer(text):
        inner = match[1]
        known = bool(_find(inner)) and not re.search(r"[,;]", inner)
        parts += [(text[pos : match.start()], False), (inner, not known)]
        pos = match.end()
    return [*parts, (text[pos:], False)]


def mark(text: str, *, whole_if_unknown: bool = False) -> str:
    """`text` with every allergen wrapped in the ``==…==`` markup.

    `whole_if_unknown` is the component's Allergén checkbox: when the app finds
    nothing to mark, the whole text is marked, because the chef said so.
    """
    text = clean(text)
    marked = "".join(
        markup.allergen(part) if by_hand else _mark_plain(part)
        for part, by_hand in _split_by_hand(text)
    )
    if whole_if_unknown and marked == text and "==" not in text:
        return markup.allergen(text)
    return marked


def names(text: str, *, whole_if_unknown: bool = False) -> list[str]:
    """The allergens in `text` by their common name ("vaj" → "tej"), no repeats."""
    text = clean(text)
    found: list[str] = []
    for part, by_hand in _split_by_hand(text):
        known = [name for _start, _end, name in _find(part)]
        found += known or ([part] if by_hand else [])
    if whole_if_unknown and not found:
        found = [text]
    return list(dict.fromkeys(found))


def unclear(text: str) -> list[str]:
    """Words that may hide an allergen because their source is not written down."""
    found: list[str] = []
    for item in _ITEM.findall(clean(text)):
        if _LECITHIN.search(item) and not _LECITHIN_SOURCE.search(item):
            found.append("lecitin")
        if (word := _CEREAL_WORD.search(item)) and not _CEREAL_SOURCE.search(item):
            found.append(word[0].lower())
        if (word := _SWEET.search(item)) and not _find(item):
            found.append(word[0].lower())
    return list(dict.fromkeys(found))
