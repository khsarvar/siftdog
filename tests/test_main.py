"""The `siftdog` command: logging, the listen-address check, and startup errors."""

import logging
import logging.config
import os

import httpx
import pytest
from uvicorn.config import LOGGING_CONFIG

from siftdog import __main__ as cli
from siftdog.__main__ import configure_logging, stdio_settings, uvicorn_log_config
from siftdog.config import Settings
from siftdog.keyfile import fingerprint
from siftdog.policy import PolicySet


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


@pytest.fixture
def serve(monkeypatch, restore_httpx_level):
    """Run `siftdog <argv>` with these settings instead of the environment's. uvicorn.run is
    replaced, so nothing listens; returns the keyword arguments it was called with."""
    calls = []
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(cli, "run_mcp_stdio", lambda settings, policies: calls.append({}))

    def _serve(argv: list[str], **settings) -> list[dict]:
        monkeypatch.setattr(cli, "get_settings", lambda: Settings(_env_file=None, **settings))
        cli.main(argv)
        return calls

    _serve.calls = calls
    return _serve


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "siftdog.internal"])
def test_refuses_to_listen_beyond_localhost_without_keys(serve, capsys, host):
    with pytest.raises(SystemExit) as exit_:
        serve(["--host", host])
    assert exit_.value.code == 2
    err = capsys.readouterr().err
    address = f"[{host}]:8000" if ":" in host else f"{host}:8000"
    assert f"refusing to listen on {address} without API keys" in err
    # The message carries the fix for each way of running it.
    assert "openssl rand -hex 32" in err
    assert "docker run -e API_KEYS=<key>" in err
    assert "API_KEYS=<key> to the .env file" in err
    assert "ALLOW_NO_AUTH=true" in err


def test_refusal_starts_nothing(serve):
    with pytest.raises(SystemExit):
        serve(["--host", "0.0.0.0"])
    assert serve.calls == []


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.1.1", "localhost", "::1", "[::1]"])
def test_localhost_runs_without_keys(serve, host):
    (call,) = serve(["--host", host])
    assert call["host"] == host


def test_default_host_is_localhost(serve):
    (call,) = serve([])
    assert call["host"] == "127.0.0.1" and call["port"] == 8000


def test_api_keys_allow_any_address(serve):
    (call,) = serve(["--host", "0.0.0.0"], api_keys=["k1"])
    assert call["host"] == "0.0.0.0"


def test_keys_from_the_policy_file_count(serve, tmp_path):
    policy = tmp_path / "policy.toml"
    policy.write_text('[keys.agent]\nkey = "k-agent"\n')
    (call,) = serve(["--host", "0.0.0.0"], policy_file=str(policy))
    assert call["host"] == "0.0.0.0"


def test_allow_no_auth_runs_open_but_warns(serve, caplog):
    with caplog.at_level(logging.INFO):
        (call,) = serve(["--host", "0.0.0.0"], allow_no_auth=True)
    assert call["host"] == "0.0.0.0"
    warning = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert "ALLOW_NO_AUTH=true" in warning.getMessage()


def test_startup_message_names_keys_search_and_audit_log(serve, capsys):
    serve([], api_keys=["k1", "k2"], audit_log_queries=False)
    err = capsys.readouterr().err
    assert "on http://127.0.0.1:8000 (API docs: http://127.0.0.1:8000/docs)" in err
    assert "API keys: 2 from API_KEYS" in err
    assert "Search: SearXNG at http://localhost:8080 (checking it now)" in err
    assert "Audit log: stdout, one JSON line per request, search queries left out" in err
    # The operator's keys are never printed, and there's no request to try without one.
    assert "k1" not in err and "Try a search" not in err


def test_startup_message_offers_requests_to_try_when_no_key_is_needed(serve, capsys):
    serve([])
    err = capsys.readouterr().err
    assert "API keys: none needed: only this machine can reach the server" in err
    assert "curl http://127.0.0.1:8000/search" in err and "Authorization" not in err
    assert "claude mcp add --transport http siftdog http://127.0.0.1:8000/mcp" in err


def test_startup_message_hides_credentials_in_the_searxng_url(serve, capsys):
    serve(
        [],
        searxng_url="http://user:secret@searxng:8080",
        search_providers=["brave", "searxng"],
        brave_api_key="b",
    )
    err = capsys.readouterr().err
    assert "Search: brave, then SearXNG at http://searxng:8080 (checking SearXNG now)" in err
    assert "secret" not in err


def test_keyed_providers_are_not_checked_at_startup(serve, capsys):
    serve([], search_providers=["brave"], brave_api_key="b")
    assert "Search: brave (not checked at startup" in capsys.readouterr().err


# KEY_FILE: a key made on first start instead of refusing to start


def test_makes_a_key_instead_of_refusing_when_key_file_is_set(serve, capsys, tmp_path):
    key_file = tmp_path / "data" / "api-key"
    (call,) = serve(["--host", "0.0.0.0"], key_file=str(key_file))
    assert call["host"] == "0.0.0.0"
    key = key_file.read_text().strip()
    assert key.startswith("sd_") and len(key) == 67
    assert key_file.stat().st_mode & 0o777 == 0o600
    policies = PolicySet.from_settings(Settings(key_file=str(key_file), _env_file=None))
    assert policies.resolve(key).name == "key-file" and policies.resolve("other") is None
    err = capsys.readouterr().err
    # Shown in full this once, with requests to try that already carry it.
    assert f"saved in {key_file}:\n  {key}\n" in err
    assert f'-H "Authorization: Bearer {key}"' in err
    assert f'--header "Authorization: Bearer {key}"' in err
    assert "on http://localhost:8000" in err


def test_later_starts_reuse_the_key_and_show_only_its_start(serve, capsys, tmp_path):
    key_file = tmp_path / "api-key"
    serve(["--host", "0.0.0.0"], key_file=str(key_file))
    key = key_file.read_text().strip()
    capsys.readouterr()
    serve(["--host", "0.0.0.0"], key_file=str(key_file))
    assert key_file.read_text().strip() == key
    err = capsys.readouterr().err
    assert key[3:7] not in err  # nothing of the key's secret part, not even its start
    assert f"API keys: 1 from KEY_FILE ({fingerprint(key)})\n" in err
    assert "  Show the key from KEY_FILE with `siftdog key`" in err
    assert "Try a search" not in err


@pytest.mark.parametrize(
    ("argv", "settings"),
    [
        ([], {}),  # localhost needs no key
        (["--host", "0.0.0.0"], {"api_keys": ["k1"]}),  # keys are already set
        (["--host", "0.0.0.0"], {"allow_no_auth": True}),  # a proxy in front authenticates
        (["mcp"], {}),
    ],
)
def test_no_key_is_made_when_none_is_needed(serve, tmp_path, argv, settings):
    key_file = tmp_path / "api-key"
    serve(argv, key_file=str(key_file), **settings)
    assert not key_file.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write to a read-only directory")
def test_a_key_file_that_cant_be_written_is_a_clean_error(serve, capsys, tmp_path):
    read_only = tmp_path / "read-only"
    read_only.mkdir(mode=0o500)
    with pytest.raises(SystemExit) as exit_:
        serve(["--host", "0.0.0.0"], key_file=str(read_only / "api-key"))
    assert exit_.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("siftdog: cannot create KEY_FILE") and "Traceback" not in err
    assert serve.calls == []


def test_a_full_disk_on_first_start_is_a_clean_error(serve, capsys, tmp_path, monkeypatch):
    def no_space(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("siftdog.keyfile.os.fsync", no_space)
    key_file = tmp_path / "api-key"
    with pytest.raises(SystemExit) as exit_:
        serve(["--host", "0.0.0.0"], key_file=str(key_file))
    assert exit_.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith(f"siftdog: cannot create KEY_FILE {key_file}: No space left on device")
    assert not key_file.exists() and serve.calls == []  # the next start can try again


def test_an_empty_key_file_is_a_clean_error(serve, capsys, tmp_path):
    key_file = tmp_path / "api-key"
    key_file.write_text("\n")
    with pytest.raises(SystemExit):
        serve(["--host", "0.0.0.0"], key_file=str(key_file))
    assert f"siftdog: KEY_FILE {key_file} is empty" in capsys.readouterr().err
    assert serve.calls == []


def test_key_prints_the_key_alone_on_stdout(serve, capsys, tmp_path):
    key_file = tmp_path / "api-key"
    key_file.write_text("sd_abc123\n")
    assert serve(["key"], key_file=str(key_file)) == []
    assert capsys.readouterr().out == "sd_abc123\n"


def test_key_rotate_replaces_the_key(serve, capsys, tmp_path):
    key_file = tmp_path / "api-key"
    key_file.write_text("sd_old\n")
    serve(["key", "--rotate"], key_file=str(key_file))
    out, err = capsys.readouterr()
    new = key_file.read_text().strip()
    assert out == new + "\n" and new.startswith("sd_") and new != "sd_old"
    assert key_file.stat().st_mode & 0o777 == 0o600
    assert "Restart the server to use it" in err


@pytest.mark.parametrize(
    ("settings", "error"),
    [
        ({}, "KEY_FILE is not set"),
        ({"key_file": "/nonexistent/api-key"}, "there's no key in /nonexistent/api-key yet"),
    ],
)
def test_key_without_a_key_explains_why(serve, capsys, settings, error):
    with pytest.raises(SystemExit) as exit_:
        serve(["key"], **settings)
    assert exit_.value.code == 2
    assert error in capsys.readouterr().err


def test_rotate_belongs_to_the_key_command(serve):
    with pytest.raises(SystemExit) as exit_:
        serve(["--rotate"])
    assert exit_.value.code == 2
    assert serve.calls == []


@pytest.mark.parametrize("command", [[], ["mcp"]])
def test_invalid_policy_file_is_a_clean_error(serve, capsys, tmp_path, command):
    policy = tmp_path / "policy.toml"
    policy.write_text("[keys.agent\n")
    with pytest.raises(SystemExit) as exit_:
        serve(command, policy_file=str(policy))
    assert exit_.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith(f"siftdog: POLICY_FILE {policy} is not valid TOML")
    assert "Traceback" not in err


def test_stdio_needs_no_keys(serve):
    assert serve(["mcp"]) == [{}]


@pytest.mark.parametrize(
    ("audit_log", "expected"),
    [
        ("-", "stderr"),
        ("stderr", "stderr"),
        ("/tmp/audit.jsonl", "/tmp/audit.jsonl"),
        ("off", "off"),
    ],
)
def test_stdio_keeps_audit_records_off_stdout(audit_log, expected):
    # stdout carries the MCP protocol over stdio; an audit line there would corrupt it.
    assert stdio_settings(Settings(audit_log=audit_log, _env_file=None)).audit_log == expected


def test_access_log_goes_to_stderr_so_stdout_is_only_audit_records(serve):
    (call,) = serve([])
    assert call["log_config"]["handlers"]["access"]["stream"] == "ext://sys.stderr"
    assert call["log_config"]["handlers"]["default"]["stream"] == "ext://sys.stderr"
    assert LOGGING_CONFIG["handlers"]["access"]["stream"] == "ext://sys.stdout"  # not mutated
    assert uvicorn_log_config() == call["log_config"]


@pytest.fixture
def restore_uvicorn_loggers():
    loggers = [logging.getLogger(name) for name in ("uvicorn", "uvicorn.error", "uvicorn.access")]
    saved = [(lg, lg.handlers[:], lg.filters[:], lg.level, lg.propagate) for lg in loggers]
    yield
    for lg, handlers, filters, level, propagate in saved:
        lg.handlers[:], lg.filters[:] = handlers, filters
        lg.setLevel(level)
        lg.propagate = propagate


def test_logged_request_paths_leave_out_the_query(restore_uvicorn_loggers, capsys):
    # MCP clients that can't set headers send ?api_key=<key>. uvicorn logs each request's full
    # URL, and each WebSocket handshake's on its error log; these calls mirror its own. The
    # config is applied here, as uvicorn applies it, so its stderr is this test's capture.
    logging.config.dictConfig(uvicorn_log_config())
    access, error = logging.getLogger("uvicorn.access"), logging.getLogger("uvicorn.error")
    line = '%s - "%s %s HTTP/%s" %d'
    access.info(line, "127.0.0.1:5000", "POST", "/mcp?api_key=secret-key", "1.1", 200)
    access.info(line, "127.0.0.1:5000", "POST", "/search", "1.1", 200)
    error.info('%s - "WebSocket %s" 403', "127.0.0.1:5000", "/mcp?api_key=secret-key")
    err = capsys.readouterr().err
    assert "secret-key" not in err
    assert '"POST /mcp?[redacted] HTTP/1.1" 200' in err
    assert '"POST /search HTTP/1.1" 200' in err
    assert '"WebSocket /mcp?[redacted]" 403' in err


def test_health_checks_stay_out_of_the_access_log(restore_uvicorn_loggers, capsys):
    # Docker's healthcheck calls /health every few seconds.
    logging.config.dictConfig(uvicorn_log_config())
    access = logging.getLogger("uvicorn.access")
    line = '%s - "%s %s HTTP/%s" %d'
    access.info(line, "127.0.0.1:5000", "GET", "/health", "1.1", 200)
    access.info(line, "127.0.0.1:5000", "GET", "/healthz", "1.1", 404)
    err = capsys.readouterr().err
    assert "/health " not in err and '"GET /healthz HTTP/1.1" 404' in err
