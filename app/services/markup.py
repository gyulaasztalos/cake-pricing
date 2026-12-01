"""The chef's lightweight text markup, rendered to safe HTML.

Used by the Címke / Gyártmánylap documents: in a component's "Összetevői" field
(mascarpone → ``tejszín, ==tej==, …``) and in the two document templates on the
Beállítások page. Three markers, nothing else:

    ==tej==     bold + underlined — an ALLERGEN (the legally required look)
    **tej**     bold
    __tej__     underlined

Everything is HTML-escaped FIRST and the markers are applied to the escaped
text, so no input (a component name, a customer-typed theme arriving through
intake, the template itself) can ever inject a tag into the PDF. Markers never
span a line break, so one stray ``**`` cannot embolden the rest of the document.
"""

from __future__ import annotations

import re

from markupsafe import Markup, escape

# Order matters: == (both) first, then ** and __. Non-greedy, single-line, and
# the content must not start/end with whitespace ("2 ** 3" is not bold).
_RULES = (
    (re.compile(r"==(\S(?:[^\n]*?\S)?)=="), r"<b><u>\1</u></b>"),
    (re.compile(r"\*\*(\S(?:[^\n]*?\S)?)\*\*"), r"<b>\1</b>"),
    (re.compile(r"__(\S(?:[^\n]*?\S)?)__"), r"<u>\1</u>"),
)


def inline(text: str) -> Markup:
    """One run of text → escaped HTML with the markers applied (no line breaks)."""
    html = str(escape(text))
    for pattern, repl in _RULES:
        html = pattern.sub(repl, html)
    return Markup(html)  # noqa: S704  # nosec B704 — every byte was escaped above


def allergen(text: str) -> str:
    """Wrap `text` in the allergen marker (the inverse of what `inline` renders)."""
    return f"=={text}==" if text.strip() else text


def blocks(text: str, replacements: dict[str, Markup] | None = None) -> Markup:
    """A multi-line text → paragraphs (blank line) and line breaks (newline).

    `replacements` maps an opaque token to pre-built HTML (the ingredient table):
    a paragraph consisting of just the token becomes that block; elsewhere the
    token is swapped in place. Tokens are random per render (see documents.py), so
    nothing a user typed can collide with one.
    """
    replacements = replacements or {}
    out: list[str] = []
    for para in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        stripped = para.strip()
        if not stripped:
            continue
        if stripped in replacements:
            out.append(str(replacements[stripped]))
            continue
        html = "<br>".join(str(inline(line)) for line in stripped.split("\n"))
        for token, block in replacements.items():
            html = html.replace(token, str(block))
        out.append(f"<p>{html}</p>")
    return Markup("\n".join(out))  # noqa: S704  # nosec B704 — built only from inline() + our blocks
