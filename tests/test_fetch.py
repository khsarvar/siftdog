import gc

import httpcore
import httpx
import lxml.etree
import lxml.html
import pytest

from siftdog import __version__
from siftdog.config import Settings
from siftdog.extract import _images_and_links, extract
from siftdog.fetch import Fetcher, FetchError, Page, PublicOnlyBackend, public_only_transport
from siftdog.sanitize import strip_hidden_html


def fetcher(handler) -> Fetcher:
    settings = Settings(_env_file=None)
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handler)), settings)


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/", "http://10.0.0.5/admin", "http://[::1]/", "file:///etc/passwd"]
)
async def test_blocks_private_and_non_http(url):
    with pytest.raises(FetchError):
        await fetcher(lambda r: httpx.Response(200))._fetch(url)


async def test_blocks_redirect_to_private_address():
    def handler(request):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})

    with pytest.raises(FetchError, match="non-public"):
        await fetcher(handler).fetch("http://93.184.216.34/")


async def test_rejects_binary_content():
    def handler(request):
        return httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})

    with pytest.raises(FetchError, match="content type"):
        await fetcher(handler).fetch("http://93.184.216.34/doc.pdf")


async def test_user_agent_names_the_running_version():
    agents = []

    def handler(request):
        agents.append(request.headers["user-agent"])
        return httpx.Response(200, html="<p>hi</p>")

    await fetcher(handler).fetch("http://93.184.216.34/")
    assert agents == [f"siftdog/{__version__} (+https://siftdog.com/)"]


def live_lxml_documents() -> int:
    gc.collect()
    return sum(
        1
        for o in gc.get_objects()
        if type(o).__name__ == "_Document" and type(o).__module__ == "lxml.etree"
    )


def test_extract_keeps_no_parsed_page_alive():
    """Extraction runs in worker threads. If anything from the parsed page outlived the call
    (lxml's "smart" strings keep their element, and urljoin caches its arguments), the page
    would be freed later on another thread, racing libxml2 in the thread that parsed it."""
    html = (
        '<html><body><a href="http://other.example/x">x</a><a href="/a">a</a>'
        '<img src="http://cdn.example/i.png"><img src="/i.png"><p>text</p></body></html>'
    )
    before = live_lxml_documents()
    doc = extract(Page(url="https://site.example/", html=html, content_type="text/html"))
    assert live_lxml_documents() <= before
    assert doc.links == ["http://other.example/x", "https://site.example/a"]
    assert all(type(v) is str for v in [*doc.links, *doc.images])


def test_html_is_never_parsed_with_lxml_shared_parser(monkeypatch):
    """lxml.html's default parser is one object shared by all threads, and a thread whose first
    parse uses it adopts another thread's string dictionary: concurrent extractions then write
    to one dictionary and crash the process. Our parsing must use parsers of its own."""
    parsed = []

    class Recorder(lxml.html.HtmlElementClassLookup):
        def lookup(self, node_type, document, namespace, name):
            parsed.append(name)
            return super().lookup(node_type, document, namespace, name)

    shared = lxml.html.HTMLParser()
    shared.set_element_class_lookup(Recorder())
    monkeypatch.setattr(lxml.html, "html_parser", shared)
    lxml.html.fromstring("<p>x</p>")
    assert parsed, "the recorder should see lxml.html's default parser in use"
    parsed.clear()

    html = '<html><body><p hidden>x</p><a href="/a">a</a><img src="/i.png"><p>t</p></body></html>'
    assert strip_hidden_html(html)[1] == 1
    images, links = _images_and_links("https://site.example/", html)
    assert (images, links) == (["https://site.example/i.png"], ["https://site.example/a"])
    assert parsed == []


def test_extract_resolves_links_and_images():
    html = """<html><head><title>T</title><base href="https://site.com/dir/"></head><body>
      <article><p>Enough body text here to be kept by the extractor as main content of
      this page, repeated so it clears the minimum length threshold comfortably.</p>
      <a href="page#frag">x</a><a href="javascript:void(0)">y</a><img src="img.png"></article>
      </body></html>"""
    doc = extract(Page(url="https://site.com/dir/index", html=html, content_type="text/html"))
    assert "main content" in doc.content
    assert doc.links == ["https://site.com/dir/page"]
    assert doc.images == ["https://site.com/dir/img.png"]


_BODY = """<article><p>Enough body text here to be kept by the extractor as main content of
  this page, repeated so it clears the minimum length threshold comfortably. Python 3.14
  was released on 7 October 2025, and this project has been around since 2002.</p></article>
  <footer>&copy; Copyright 2002-2026, Example Foundation. Last updated Mar 14, 2010.</footer>"""


def test_extract_does_not_guess_dates_from_page_text():
    # Reference pages mention many dates; guessing from free text gave docs.python.org's
    # "What's new in Python 3.14" a published_date of 2010-03-14.
    html = f"<html><head><title>T</title></head><body>{_BODY}</body></html>"
    doc = extract(
        Page(
            url="https://docs.example.org/3/whatsnew/3.14.html", html=html, content_type="text/html"
        )
    )
    assert doc.published_date is None


def test_extract_reads_dates_from_page_metadata():
    html = f"""<html><head><title>T</title>
      <meta property="article:published_time" content="2025-10-08T09:30:00+00:00">
      </head><body>{_BODY}</body></html>"""
    doc = extract(Page(url="https://news.example.com/story", html=html, content_type="text/html"))
    assert doc.published_date == "2025-10-08"


class RecordingBackend(httpcore.AsyncMockBackend):
    """Mock network: records the address connected to and the TLS server_hostname."""

    def __init__(self):
        super().__init__([b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n", b"\r\n"])
        self.connected: list[str] = []
        self.tls_hostnames: list[str] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.connected.append(host)
        stream = await super().connect_tcp(host, port)
        tls_hostnames = self.tls_hostnames

        async def start_tls(ssl_context, server_hostname=None, timeout=None):
            tls_hostnames.append(server_hostname)
            return stream

        stream.start_tls = start_tls
        return stream


def guarded(answers: list[list[str]]) -> tuple[httpx.AsyncClient, RecordingBackend]:
    """Client over public_only_transport whose resolver returns `answers` in turn."""
    inner = RecordingBackend()

    async def resolve(host, port):
        return answers.pop(0)

    transport = public_only_transport(PublicOnlyBackend(inner, resolve=resolve))
    return httpx.AsyncClient(transport=transport), inner


async def test_connects_to_the_checked_address_with_original_hostname_for_tls():
    client, inner = guarded([["93.184.216.34"]])
    async with client:
        resp = await client.get("https://example.com/")
    assert resp.status_code == 200
    assert inner.connected == ["93.184.216.34"]
    assert inner.tls_hostnames == ["example.com"]


@pytest.mark.parametrize(
    "addresses",
    [["10.0.0.1"], ["93.184.216.34", "127.0.0.1"], ["::ffff:169.254.169.254"], []],
)
async def test_refuses_non_public_addresses_at_connect_time(addresses):
    client, inner = guarded([addresses])
    async with client:
        with pytest.raises(httpx.ConnectError):
            await client.get("http://rebind.test/")
    assert inner.connected == []


async def test_dns_rebinding_after_precheck_is_blocked():
    # Fetcher's pre-check sees a public IP literal; the connect-time lookup (simulating a
    # rebinding DNS answer) returns a private one, and the connection must be refused.
    client, inner = guarded([["10.0.0.1"]])
    fetcher = Fetcher(client, Settings(_env_file=None))
    with pytest.raises(FetchError, match="non-public"):
        await fetcher.fetch("http://93.184.216.34/")
    assert inner.connected == []
