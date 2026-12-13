"""The `siftdog` command: logging, the listen-address check, and startup errors."""

import logging
import logging.config

import httpx
import pytest
from uvicorn.config import LOGGING_CONFIG

from siftdog import __main__ as cli
from siftdog.__main__ import configure_logging, stdio_settings, uvicorn_log_config
from siftdog.config import Settings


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


def test_startup_log_names_key_count_and_audit_destination(serve, caplog):
    with caplog.at_level(logging.INFO):
        serve([], api_keys=["k1", "k2"], audit_log_queries=False)
    assert "API keys: 2" in caplog.text
    assert "audit log: stdout (search queries left out)" in caplog.text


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
