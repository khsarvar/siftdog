"""Contract tests: the official Tavily clients, pointed at Siftdog, must keep working.

These drive the real `tavily-python` and `langchain-tavily` packages against a Siftdog server
on a local port (search and page fetches are faked, so no network is used). They are skipped
unless the clients are installed: `pip install -e ".[dev,compat]"`. The `compat` workflow runs
them weekly against the latest client releases, to catch upstream changes that break the
drop-in path.
"""

import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from conftest import FakeProvider, mock_transport

from siftdog.app import create_app
from siftdog.config import Settings
from siftdog.fetch import Fetcher
from siftdog.search import SearchService

tavily = pytest.importorskip("tavily")

API_KEY = "tvly-compat-test"


@pytest.fixture(scope="module")
def base_url(request):
    from siftdog.providers import Hit

    hits = [
        Hit("Usage", "https://docs.example.com/usage", "Call run() to process data."),
        Hit("Install", "https://docs.example.com/install", "How to pip install example."),
    ]
    settings = Settings(api_keys=[API_KEY], allow_private_networks=True, _env_file=None)
    fetcher = Fetcher(httpx.AsyncClient(transport=mock_transport()), settings)
    app = create_app(settings, SearchService(FakeProvider(hits), fetcher, None))

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            pytest.fail("Siftdog test server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def client(base_url):
    return tavily.TavilyClient(api_key=API_KEY, api_base_url=base_url)


def test_sdk_search(client):
    body = client.search("pip install example", search_depth="advanced", max_results=2)
    assert body["query"] == "pip install example"
    assert {r["url"] for r in body["results"]} == {
        "https://docs.example.com/install",
        "https://docs.example.com/usage",
    }
    assert all({"title", "url", "content", "score"} <= r.keys() for r in body["results"])


def test_sdk_extract(client):
    body = client.extract(urls=["https://docs.example.com/install"])
    [page] = body["results"]
    assert page["url"] == "https://docs.example.com/install"
    assert "Python 3.11" in page["raw_content"]
    assert body["failed_results"] == []


def test_sdk_crawl(client):
    body = client.crawl("https://docs.example.com/", max_depth=1, limit=5)
    urls = {r["url"] for r in body["results"]}
    assert "https://docs.example.com/install" in urls
    assert all("raw_content" in r for r in body["results"])


def test_sdk_map(client):
    body = client.map("https://docs.example.com/", max_depth=1)
    assert "https://docs.example.com/install" in body["results"]


def test_sdk_rejects_wrong_key(base_url):
    bad = tavily.TavilyClient(api_key="tvly-wrong", api_base_url=base_url)
    with pytest.raises(Exception):  # noqa: B017 - the SDK's error type has changed between releases
        bad.search("q")


def test_async_sdk_search_and_extract(base_url):
    async def run():
        client = tavily.AsyncTavilyClient(api_key=API_KEY, api_base_url=base_url)
        found = await client.search("install", max_results=2)
        pages = await client.extract(urls=["https://docs.example.com/usage"])
        return found, pages

    found, pages = asyncio.run(run())
    assert len(found["results"]) == 2
    assert "run()" in pages["results"][0]["raw_content"]


def test_langchain_search_and_extract(base_url):
    lt = pytest.importorskip("langchain_tavily")
    search = lt.TavilySearch(max_results=2, tavily_api_key=API_KEY, api_base_url=base_url)
    found = search.invoke({"query": "install example"})
    assert any(r["url"] == "https://docs.example.com/install" for r in found["results"])

    extract = lt.TavilyExtract(tavily_api_key=API_KEY, api_base_url=base_url)
    pages = extract.invoke({"urls": ["https://docs.example.com/install"]})
    assert "Python 3.11" in pages["results"][0]["raw_content"]
