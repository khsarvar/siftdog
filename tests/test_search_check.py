"""The startup check that SearXNG can search: one fixed query, never a user's, and a log line
that says what's wrong and how to fix it."""

import logging

import httpx
import pytest

from siftdog.providers import (
    PROBE_QUERY,
    BraveProvider,
    FallbackProvider,
    SearxngProvider,
)
from siftdog.search_check import check_search, check_searxng, without_userinfo

URL = "http://searxng:8080"
RESULTS = [
    {"url": "https://a.example/", "title": "A", "engines": ["startpage", "mojeek"]},
    {"url": "https://b.example/", "title": "B", "engine": "duckduckgo"},
]


def searxng(*responses, seen: list | None = None, url: str = URL) -> SearxngProvider:
    """A SearxngProvider over a fake SearXNG that answers with `responses` in turn (the last
    one repeats). A response is a JSON body, an HTTP status, or an exception to raise."""
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, Exception):
            raise response
        if isinstance(response, int):
            return httpx.Response(response)
        return httpx.Response(200, json=response)

    return SearxngProvider(httpx.AsyncClient(transport=httpx.MockTransport(handler)), url)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


async def check(provider: SearxngProvider, **kwargs) -> tuple[bool, str]:
    clock = FakeClock()
    return await check_searxng(provider, clock=clock, sleep=clock.sleep, **kwargs)


async def test_working_searxng_names_the_engines_that_answered():
    seen = []
    ok, message = await check(searxng({"results": RESULTS}, seen=seen))
    assert ok
    assert message == "SearXNG works: 2 results from startpage, mojeek, duckduckgo"
    (request,) = seen
    assert request.url.params["q"] == PROBE_QUERY and request.url.params["format"] == "json"


async def test_partly_failing_engines_are_named():
    body = {"results": RESULTS[:1], "unresponsive_engines": [["google", "CAPTCHA"]]}
    ok, message = await check(searxng(body))
    assert ok and message.endswith("; failing now: google (CAPTCHA)")


async def test_every_engine_failing_explains_and_gives_the_fix():
    body = {"results": [], "unresponsive_engines": [["google", "CAPTCHA"], ["mojeek", "timeout"]]}
    ok, message = await check(searxng(body))
    assert not ok
    assert "every SearXNG engine failed from this server: google (CAPTCHA), mojeek (timeout)" in (
        message
    )
    assert "/search returns 502 until one recovers" in message and "BRAVE_API_KEY" in message


async def test_another_provider_in_the_chain_changes_the_advice():
    body = {"results": [], "unresponsive_engines": [["google", "CAPTCHA"]]}
    ok, message = await check(searxng(body), others=["brave"])
    assert not ok and message.endswith("Searches still go to brave.")
    assert "BRAVE_API_KEY" not in message


async def test_json_format_switched_off_gets_a_hint():
    ok, message = await check(searxng(403))
    assert not ok
    assert f"SearXNG at {URL} returned HTTP 403. Is `json` listed under search.formats" in message


async def test_waits_for_a_searxng_that_is_still_starting():
    seen = []
    provider = searxng(httpx.ConnectError("refused"), {"results": RESULTS}, seen=seen)
    ok, _ = await check(provider)
    assert ok and len(seen) == 2


async def test_unreachable_searxng_is_reported_after_waiting():
    seen = []
    provider = searxng(httpx.ConnectError("refused"), seen=seen, url="http://u:pw@searxng:8080")
    ok, message = await check(provider, wait=10, retry_every=2)
    assert not ok and len(seen) == 6  # at 0, 2, ..., 10 seconds
    assert message.startswith("can't reach SearXNG at http://searxng:8080 (ConnectError).")
    assert "pw" not in message


async def test_empty_answer_without_failures_points_at_the_settings():
    ok, message = await check(searxng({"results": []}))
    assert not ok and "check the engines in its settings.yml" in message


def test_userinfo_is_removed_from_urls():
    assert without_userinfo("http://u:p@host:8080/x") == "http://host:8080/x"
    assert without_userinfo("http://host:8080") == "http://host:8080"


async def test_check_search_checks_only_searxng_and_logs_the_result(caplog):
    brave_calls = []
    brave = BraveProvider(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: brave_calls.append(r))), "key"
    )
    chain = FallbackProvider([brave, searxng({"results": RESULTS})])
    with caplog.at_level(logging.INFO, logger="siftdog.search_check"):
        await check_search(chain)
    assert brave_calls == []  # a check of a keyed provider would spend the operator's quota
    (record,) = caplog.records
    assert record.levelno == logging.INFO
    assert record.getMessage().startswith("search check: SearXNG works: 2 results")


async def test_check_search_warns_when_search_fails(caplog):
    body = {"results": [], "unresponsive_engines": [["google", "CAPTCHA"]]}
    with caplog.at_level(logging.INFO, logger="siftdog.search_check"):
        await check_search(searxng(body))
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "every SearXNG engine failed" in record.getMessage()


@pytest.mark.parametrize("error", [RuntimeError("boom"), ValueError("bad")])
async def test_check_search_never_raises(caplog, monkeypatch, error):
    async def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr("siftdog.search_check.check_searxng", broken)
    with caplog.at_level(logging.INFO, logger="siftdog.search_check"):
        await check_search(searxng({"results": RESULTS}))
    assert caplog.records[0].getMessage() == (
        f"search check: failed to run ({type(error).__name__})"
    )
