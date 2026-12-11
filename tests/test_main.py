"""Logging set up by the `siftdog` command."""

import logging

import httpx
import pytest

from siftdog.__main__ import configure_logging


@pytest.fixture
def restore_httpx_level():
    logger = logging.getLogger("httpx")
    level = logger.level
    yield
    logger.setLevel(level)


def test_outgoing_request_urls_with_the_query_are_not_logged(caplog, restore_httpx_level):
    configure_logging()
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    with caplog.at_level(logging.INFO):  # the server logs at INFO
        client.get("https://api.search.brave.com/res/v1/web/search", params={"q": "private-query"})
    assert "private-query" not in caplog.text
