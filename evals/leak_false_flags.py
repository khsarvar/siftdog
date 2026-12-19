"""How often do the leak checks flag ordinary browsing?

Runs `siftdog.leaks.scan` on URLs and questions people really wrote, from public APIs:

- links posted to Hacker News
- links cited by random English Wikipedia articles (old, messy URLs with many parameters)
- pages of the MDN and Kubernetes documentation, from their sitemaps
- Stack Overflow question titles, as search queries

    python evals/leak_false_flags.py [--show 20]

The sources change daily, so numbers differ a little between runs. A "refused" text would have
been refused with the default `leak_checks = "block"`; a "recorded" one only adds a line to the
audit record."""

import argparse
import gzip
import re
import time
from collections import Counter

import httpx

from siftdog.leaks import scan

HEADERS = {"User-Agent": "siftdog-evals/1.0 (+https://github.com/siftdog/siftdog)"}


def hacker_news(client: httpx.Client) -> list[str]:
    urls, before = [], int(time.time())
    for _ in range(5):
        hits = client.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={
                "tags": "story",
                "hitsPerPage": 1000,
                "numericFilters": f"created_at_i<{before}",
            },
        ).json()["hits"]
        urls += [h["url"] for h in hits if h.get("url")]
        before = min(h["created_at_i"] for h in hits)
    return urls


def wikipedia(client: httpx.Client) -> list[str]:
    urls = []
    for _ in range(40):
        pages = client.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query", "format": "json", "formatversion": 2, "generator": "random",
                "grnnamespace": 0, "grnlimit": 20, "prop": "extlinks", "ellimit": "max",
            },
        ).json()["query"]["pages"]  # fmt: skip
        urls += [link["url"] for page in pages for link in page.get("extlinks", [])]
        time.sleep(0.2)
    return [f"https:{u}" if u.startswith("//") else u for u in urls]


def docs(client: httpx.Client) -> list[str]:
    urls = []
    for sitemap in (
        "https://developer.mozilla.org/sitemaps/en-us/sitemap.xml.gz",
        "https://kubernetes.io/en/sitemap.xml",
    ):
        body = client.get(sitemap).raise_for_status().content
        if body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        urls += re.findall(r"<loc>([^<]+)</loc>", body.decode())
    return urls


def stack_overflow(client: httpx.Client) -> list[str]:
    titles = []
    for page in range(1, 21):
        reply = client.get(
            "https://api.stackexchange.com/2.3/questions",
            params={"site": "stackoverflow", "pagesize": 100, "page": page, "sort": "votes"},
        ).json()
        titles += [q["title"] for q in reply["items"]]
        time.sleep(reply.get("backoff", 0.1))
    return titles


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--show", type=int, default=0, help="print up to N flagged texts per source"
    )
    show = parser.parse_args().show
    with httpx.Client(headers=HEADERS, timeout=60, follow_redirects=True) as client:
        for source in (hacker_news, wikipedia, docs, stack_overflow):
            texts = list(dict.fromkeys(source(client)))
            found = {t: leaks for t in texts if (leaks := scan(t))}
            refused = {t: leaks for t, leaks in found.items() if any(k.refuses for k in leaks)}
            kinds = Counter(k for leaks in found.values() for k in {leak.kind for leak in leaks})
            print(
                f"{source.__name__}: {len(texts)} texts, {len(refused)} refused "
                f"({len(refused) / len(texts):.3%}), {len(found) - len(refused)} recorded "
                f"({(len(found) - len(refused)) / len(texts):.2%}) {dict(kinds)}"
            )
            for text, leaks in [*refused.items(), *found.items()][:show]:
                print("   ", sorted({k.kind for k in leaks}), text[:200])


if __name__ == "__main__":
    main()
