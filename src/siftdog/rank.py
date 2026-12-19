"""Relevance scoring: BM25 to pick the best chunks of a page and to score results, and a reranker
for backends whose own order is weak."""

import math
import re
from collections import Counter
from collections.abc import Sequence
from urllib.parse import urlsplit

_TOKEN = re.compile(r"\w+", re.UNICODE)
_STOPWORDS = frozenset(
    "a an and are as at be by for from has have how in is it its of on or that the this to "
    "was were what when where which who why will with".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS]


def bm25_scores(query: str, docs: list[str], k1: float = 1.5, b: float = 0.75) -> list[float]:
    q_terms = set(tokenize(query))
    tokenized = [tokenize(d) for d in docs]
    if not q_terms or not tokenized:
        return [0.0] * len(docs)
    n = len(tokenized)
    avgdl = sum(len(t) for t in tokenized) / n or 1.0
    df = Counter(term for toks in tokenized for term in set(toks) if term in q_terms)
    scores = []
    for toks in tokenized:
        tf = Counter(toks)
        dl = len(toks)
        s = 0.0
        for term in q_terms:
            if not tf[term]:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            s += idf * tf[term] * (k1 + 1) / (tf[term] + k1 * (1 - b + b * dl / avgdl))
        scores.append(s)
    return scores


def chunk(text: str, max_chars: int = 500) -> list[str]:
    """Split on paragraph boundaries, packing paragraphs into chunks of up to max_chars."""
    chunks: list[str] = []
    current = ""
    for para in (p.strip() for p in re.split(r"\n\s*\n", text)):
        if not para:
            continue
        while len(para) > max_chars:  # hard-wrap oversized paragraphs at a word boundary
            cut = para.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            if current:
                chunks.append(current)
                current = ""
            chunks.append(para[:cut].strip())
            para = para[cut:].strip()
        if current and len(current) + len(para) + 2 > max_chars:
            chunks.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        chunks.append(current)
    return chunks


def best_chunks(query: str, text: str, n: int) -> tuple[list[str], float]:
    """Return the n most relevant chunks (in document order) and the top chunk's BM25 score."""
    chunks = chunk(text)
    if not chunks:
        return [], 0.0
    scores = bm25_scores(query, chunks)
    top = sorted(range(len(chunks)), key=lambda i: scores[i], reverse=True)[:n]
    return [chunks[i] for i in sorted(top)], max(scores)


def combine_scores(relevance: list[float], weight: float = 0.6) -> list[float]:
    """Blend normalized lexical relevance with the search engine's own rank order.

    The upstream engine's ordering already carries strong signals (links, freshness), so
    position acts as a prior; BM25 re-sorts within it. Output is in [0, 1].
    """
    top = max(relevance, default=0.0) or 1.0
    return [
        round(weight * (r / top) + (1 - weight) / (1 + 0.2 * i), 4) for i, r in enumerate(relevance)
    ]


_DOC_HOST = re.compile(r"(docs?|developers?|guides?|api|reference|learn|manual)\.")
_DOC_PATH = re.compile(r"/(docs?|documentation|reference|manual|guides?|api)(/|$)", re.I)
# Subdomains that aren't a site's own documentation: forums, trackers, old versions, translations.
_SIDE_HOST = re.compile(
    r"(discuss|discussions?|community|forums?|users|internals|bugs?|trac|issues|jira|lists?|mail"
    r"|groups|blog|v\d+|[a-z]{2}(-[a-z]{2})?)\."
)
_SECOND_LEVEL = frozenset({"ac", "co", "com", "net", "org"})  # example.co.uk, example.com.au
_NAME_MATCH = 0.6  # share of the site's name the query must spell out
_PER_SITE = 2


def _address(url: str) -> tuple[str, str, str]:
    """(host without www, registered site, path); empty strings for a URL that won't parse."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").removeprefix("www.")
    except ValueError:
        return "", "", ""
    labels = host.split(".")
    size = 3 if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL else 2
    return host, ".".join(labels[-size:]), parts.path


def _name_match(terms: list[str], site: str) -> float:
    """How much of the site's own name the query spells out: 1.0 for postgresql -> postgresql.org
    and for next.js -> nextjs.org, 0 below the threshold."""
    name = site.split(".")[0].replace("-", "")
    words = terms + [a + b for a, b in zip(terms, terms[1:], strict=False)]
    best = max((len(w) / len(name) for w in words if len(w) > 1 and w in name), default=0.0)
    return best if best >= _NAME_MATCH else 0.0


def rerank(query: str, pages: Sequence[tuple[str, str]]) -> list[int]:
    """Order (url, text) pairs, given in the backend's order, best first; returns their indexes.

    Words alone can't tell a project's documentation from the tutorials about it, so this adds two
    signals from the address: the site is named after something in the query, and it looks like
    documentation. Neither proves a site is official: a lookalike name scores the same. At most
    two pages per site come first; the rest follow."""
    terms = tokenize(query)
    relevance = combine_scores(bm25_scores(query, [text for _, text in pages]))
    sites, scores = [], []
    for (url, _), score in zip(pages, relevance, strict=True):
        host, site, path = _address(url)
        if site and (host == site or not _SIDE_HOST.match(host)):
            score += 0.6 * _name_match(terms, site)
            score += 0.3 * bool(_DOC_HOST.match(host) or _DOC_PATH.search(path))
        sites.append(site)
        scores.append(score)
    first: list[int] = []
    rest: list[int] = []
    taken: Counter[str] = Counter()
    for i in sorted(range(len(pages)), key=lambda i: scores[i], reverse=True):
        (first if taken[sites[i]] < _PER_SITE else rest).append(i)
        taken[sites[i]] += 1
    return first + rest
