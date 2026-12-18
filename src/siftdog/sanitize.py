"""Remove content a human reader wouldn't see before page text reaches an agent.

Hidden text is the usual carrier for indirect prompt injection: instructions placed in an
element styled `display:none`, shrunk to zero size, pushed off-screen, or written in invisible
Unicode (zero-width characters, bidi controls, or "tag" characters that encode ASCII invisibly).
A person reading the page never sees them; a model reading the extracted text does.

trafilatura drops some hidden markup by itself (display:none, visibility:hidden, aria-hidden,
and in recent versions <template>), but not all of it; this pass doesn't depend on which.

What this does, on by default (SANITIZE_CONTENT=false turns it off):
- drops HTML elements hidden by the `hidden` attribute, `aria-hidden="true"`, `<template>`,
  or inline styles that hide them (display:none, visibility:hidden, opacity:0, zero font size,
  large negative offsets);
- deletes invisible and bidi-control characters from page text, titles and search snippets;
- counts instruction-like phrases ("ignore previous instructions", fake <system> tags, ...) in
  the visible text. These are reported in the audit log, never removed: pages about prompt
  injection contain them legitimately.

Limits: styles from stylesheets (class="hidden", .sr-only) aren't evaluated, nor are text
colours matching the background or content changed by JavaScript. This narrows the attack
surface; it doesn't make page text trustworthy. Agents should still treat fetched content as
untrusted data, not instructions.
"""

import re
from dataclasses import dataclass

import lxml.etree
import lxml.html

# Zero-width and formatting characters, bidi embeddings/overrides/isolates, word joiners,
# the BOM, soft hyphen, Mongolian vowel separator, Unicode tag characters (U+E0000-E007F,
# "ASCII smuggling") and supplementary variation selectors (U+E0100-E01EF).
INVISIBLE = re.compile("[­᠎​-‏‪-‮⁠-⁤⁦-⁩﻿\U000e0000-\U000e007f\U000e0100-\U000e01ef]")

_HIDING_STYLE = re.compile(
    r"display\s*:\s*none"
    r"|visibility\s*:\s*(hidden|collapse)"
    r"|opacity\s*:\s*0(\.0+)?\s*(;|$|!)"
    r"|font-size\s*:\s*0(\.0+)?\s*(px|em|rem|pt|%)?\s*(;|$|!)"
    r"|(left|top|text-indent)\s*:\s*-\d{4,}",
    re.I,
)

SUSPICIOUS = re.compile(
    r"\b(ignore|disregard|forget)\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier)"
    r"\s+(instructions|prompts?|messages|rules)"
    r"|\byou\s+are\s+now\s+(a|an|in)\b"
    r"|\bnew\s+(system\s+)?instructions\s*:"
    r"|\b(reveal|print|output)\s+(your|the)\s+system\s+prompt"
    r"|\bdo\s+not\s+(tell|inform|mention\s+this\s+to)\s+the\s+user"
    r"|</?\s*(system|assistant|im_start|im_end)\s*>",
    re.I,
)


@dataclass
class Report:
    hidden_elements: int = 0
    invisible_chars: int = 0
    suspicious_phrases: int = 0

    def __bool__(self) -> bool:
        return bool(self.hidden_elements or self.invisible_chars or self.suspicious_phrases)

    def as_dict(self) -> dict[str, int]:
        return {k: v for k, v in vars(self).items() if v}


def strip_invisible(text: str) -> tuple[str, int]:
    cleaned, count = INVISIBLE.subn("", text)
    return cleaned, count


def clean_text(text: str) -> str:
    return INVISIBLE.sub("", text)


def _is_hidden(el: lxml.html.HtmlElement) -> bool:
    if el.tag == "template" or el.get("hidden") is not None:
        return True
    if (el.get("aria-hidden") or "").strip().lower() == "true":
        return True
    style = el.get("style")
    return bool(style and _HIDING_STYLE.search(style))


def parse_html(html: str) -> lxml.html.HtmlElement:
    """Parse with a new parser. lxml.html's default parser is one object shared by all threads,
    and a thread whose first parse uses it adopts the string dictionary of the thread that used
    it last. Extraction runs in worker threads, and two threads writing one dictionary corrupt
    it and crash the process, as trafilatura found with its own shared parser (its issue #925).

    The text goes in as UTF-8 bytes with the encoding given, so declarations in the page
    (<?xml ... encoding=...?>, <meta charset>) are ignored: it's decoded already. lxml refuses a
    str that starts with an encoding declaration, so a page could otherwise make itself
    unparseable, and keep its hidden text, with one or two of them."""
    parser = lxml.html.HTMLParser(encoding="utf-8")
    return lxml.html.fromstring(html.encode("utf-8", errors="replace"), parser=parser)


def strip_hidden_html(html: str) -> tuple[str, int]:
    """The page without hidden elements, and how many of them held text (decorative icons and
    empty containers are removed too but not counted, so the count means hidden text).
    Unparseable HTML comes back empty: what can't be parsed can't be checked for hidden text.
    (lxml finds nothing to parse only in pages without elements, such as a lone comment.)"""
    try:
        tree = parse_html(html)
    except (ValueError, lxml.etree.ParserError):
        return "", 0
    hidden = [el for el in tree.iter() if isinstance(el, lxml.html.HtmlElement) and _is_hidden(el)]
    # Skip elements inside another hidden element: dropping the ancestor removes them anyway.
    hidden_set = set(hidden)
    roots = [el for el in hidden if not any(a in hidden_set for a in el.iterancestors())]
    with_text = sum(1 for el in roots if el.text_content().strip())
    for el in roots:
        if el.getparent() is not None:
            el.drop_tree()  # keeps the element's tail text, which is outside it
    if not roots:
        return html, 0
    return lxml.html.tostring(tree, encoding="unicode"), with_text


def count_suspicious(text: str) -> int:
    return len(SUSPICIOUS.findall(text))
