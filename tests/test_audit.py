"""Audit log: one JSON line per operation with the key name, request, fetches and outcome."""

import json

import httpx
import pytest
from conftest import FakeProvider, mock_transport
from fastapi.testclient import TestClient
from mcp.client import Client

from siftdog.app import create_app
from siftdog.audit import AuditLog
from siftdog.config import Settings
from siftdog.fetch import BLOCKED, Fetcher
from siftdog.mcp_server import build_mcp
from siftdog.policy import Policy, PolicySet
from siftdog.search import SearchService

POLICY = """
[keys.docs]
key = "k-docs"
allowed_domains = ["docs.example.com"]
endpoints = ["search", "extract", "crawl", "map"]
"""


def records(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def audited_client(tmp_path, hits):
    def _make(policy: str = POLICY, include_queries: bool = True, transport=None) -> TestClient:
        policy_path = tmp_path / "policy.toml"
        policy_path.write_text(policy)
        settings = Settings(
            policy_file=str(policy_path), allow_private_networks=True, _env_file=None
        )
        fetcher = Fetcher(httpx.AsyncClient(transport=transport or mock_transport()), settings)
        audit = AuditLog(str(tmp_path / "audit.jsonl"), include_queries)
        service = SearchService(FakeProvider(hits), fetcher, None, audit)
        return TestClient(create_app(settings, service))

    return _make


AUTH = {"Authorization": "Bearer k-docs"}


def test_search_record_has_key_query_scope_fetches_and_results(audited_client, tmp_path):
    with audited_client() as api:
        resp = api.post(
            "/search", json={"query": "install example", "search_depth": "advanced"}, headers=AUTH
        )
    assert resp.status_code == 200
    (rec,) = records(tmp_path / "audit.jsonl")
    assert rec["event"] == "search" and rec["key"] == "docs"
    assert rec["outcome"] == "ok" and rec["status"] == 200
    assert rec["query"] == "install example"
    assert rec["include_domains"] == ["docs.example.com"]  # effective scope after policy
    assert rec["results"] == [r["url"] for r in resp.json()["results"]]
    assert {f["url"] for f in rec["fetches"]} == set(rec["results"])  # advanced read each page
    assert all(f["outcome"] == "ok" for f in rec["fetches"])
    assert rec["time"].endswith("Z") and isinstance(rec["duration_ms"], int)
    assert "k-docs" not in (tmp_path / "audit.jsonl").read_text()  # the key itself never


def test_queries_can_be_left_out(audited_client, tmp_path):
    with audited_client(include_queries=False) as api:
        api.post("/search", json={"query": "secret project name"}, headers=AUTH)
    (rec,) = records(tmp_path / "audit.jsonl")
    assert "query" not in rec
    assert "secret project name" not in (tmp_path / "audit.jsonl").read_text()


def test_extract_records_blocked_urls_and_redirects(audited_client, tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/hop":
            return httpx.Response(302, headers={"location": "https://other.org/x"})
        if request.url.path == "/moved":
            return httpx.Response(301, headers={"location": "/install"})
        return mock_transport().handle_request(request)

    urls = [
        "https://other.org/x",
        "https://docs.example.com/hop",
        "https://docs.example.com/moved",
    ]
    with audited_client(transport=httpx.MockTransport(handler)) as api:
        api.post("/extract", json={"urls": urls}, headers=AUTH)
    (rec,) = records(tmp_path / "audit.jsonl")
    assert rec["event"] == "extract" and rec["urls"] == urls
    assert rec["results"] == ["https://docs.example.com/moved"]
    assert {f["url"]: f["error"] for f in rec["failed"]} == {
        "https://other.org/x": BLOCKED,
        "https://docs.example.com/hop": BLOCKED,
    }
    fetches = {f["url"]: f for f in rec["fetches"]}
    assert "https://other.org/x" not in fetches  # refused before any request was made
    assert fetches["https://docs.example.com/hop"]["outcome"] == "blocked"
    assert (
        fetches["https://docs.example.com/moved"]["final_url"] == "https://docs.example.com/install"
    )


def test_crawl_and_map_record_start_url_limit_and_results(audited_client, tmp_path):
    with audited_client() as api:
        api.post("/crawl", json={"url": "https://docs.example.com/", "limit": 2}, headers=AUTH)
        api.post("/map", json={"url": "https://docs.example.com/"}, headers=AUTH)
    crawl, map_ = records(tmp_path / "audit.jsonl")
    assert crawl["event"] == "crawl" and crawl["url"] == "https://docs.example.com/"
    assert crawl["limit"] == 2 and len(crawl["results"]) <= 2 and crawl["fetches"]
    assert map_["event"] == "map" and "https://docs.example.com/install" in map_["results"]


def test_refusals_are_recorded(audited_client, tmp_path):
    with audited_client() as api:
        api.post("/search", json={"query": "q"})  # no key
        api.post("/map", json={"url": "https://other.org/"}, headers=AUTH)  # outside policy
    unauthorized, outside = records(tmp_path / "audit.jsonl")
    assert unauthorized == {
        "time": unauthorized["time"],
        "event": "search",
        "key": None,
        "outcome": "refused",
        "status": 401,
        "error": "Unauthorized: missing or invalid API key",
    }
    assert outside["key"] == "docs" and outside["outcome"] == "refused"
    assert outside["status"] == 403 and "outside the domains" in outside["error"]
    assert outside["fetches"] == []


async def test_mcp_tool_calls_are_recorded(tmp_path, hits):
    settings = Settings(allow_private_networks=True, _env_file=None)
    fetcher = Fetcher(httpx.AsyncClient(transport=mock_transport()), settings)
    audit = AuditLog(str(tmp_path / "audit.jsonl"))
    svc = SearchService(FakeProvider(hits), fetcher, None, audit)
    policies = PolicySet(default=Policy(name="local"))
    async with Client(build_mcp(lambda: svc, settings, policies)) as mcp:
        await mcp.call_tool("siftdog_extract", {"urls": ["https://docs.example.com/install"]})
    (rec,) = records(tmp_path / "audit.jsonl")
    assert rec["event"] == "extract" and rec["key"] == "local" and rec["outcome"] == "ok"


def test_write_failure_does_not_fail_the_request(hits, tmp_path, caplog):
    settings = Settings(allow_private_networks=True, _env_file=None)
    fetcher = Fetcher(httpx.AsyncClient(transport=mock_transport()), settings)
    audit = AuditLog(str(tmp_path / "missing-dir" / "audit.jsonl"))
    app = create_app(settings, SearchService(FakeProvider(hits), fetcher, None, audit))
    with TestClient(app) as api:
        assert api.post("/search", json={"query": "q"}).status_code == 200
    assert "audit log write failed" in caplog.text


def test_stdout_and_stderr_sinks(capsys):
    AuditLog("-").write({"event": "search"})
    AuditLog("stderr").write({"event": "map"})
    out = capsys.readouterr()
    assert json.loads(out.out) == {"event": "search"}
    assert json.loads(out.err) == {"event": "map"}


def test_audit_log_off_by_default():
    assert AuditLog.from_settings(Settings(_env_file=None)) is None
