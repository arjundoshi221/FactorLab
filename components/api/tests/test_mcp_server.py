"""The MCP server: query guard, rendering, Access auth, tools and the protocol surface."""

# Fakes stand in for the repositories and Tools; structural typing is not the point here.
# pyright: reportArgumentType=false

import time
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import anyio
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import Client
from starlette.testclient import TestClient

from factorlab.components.api.mcp_server import format as fmt
from factorlab.components.api.mcp_server.auth import AccessMiddleware, AccessVerifier
from factorlab.components.api.mcp_server.guard import (
    QueryRejected,
    QueryRunner,
    database_error,
    log_comment,
    query_settings,
)
from factorlab.components.api.mcp_server.server import build_server, http_app
from factorlab.components.api.mcp_server.settings import McpSettings
from factorlab.components.api.mcp_server.tools import Backend, Tools

TEAM = "factorlab.cloudflareaccess.com"
AUD = "aud-tag-123"
LISTING = UUID("11111111-1111-1111-1111-111111111111")


class Result:
    def __init__(self, columns, rows, summary=None):
        self.column_names = columns
        self.result_rows = rows
        self.column_types = []
        self.summary = summary or {}


class FakeClient:
    def __init__(self, result=None, error=None):
        self.calls = []
        self.result = result or Result(["x"], [(1,)])
        self.error = error

    def query(self, sql, parameters=None, settings=None):
        self.calls.append((sql, parameters or {}, settings or {}))
        if self.error:
            raise self.error
        return self.result


def make_tools(client):
    backend = Backend(
        runner=QueryRunner(client),
        catalog=SimpleNamespace(),
        instruments=SimpleNamespace(),
        portfolio=SimpleNamespace(),
    )
    return Tools(backend)


# guard ----------------------------------------------------------------------


def test_query_settings_are_read_only_bounded_and_audited():
    settings = query_settings("run_query", "jai@example.com", max_rows=200)
    assert settings["readonly"] == 2
    assert settings["max_result_rows"] == 201
    assert settings["max_memory_usage"] <= 1_000_000_000
    assert settings["max_execution_time"] <= 30
    assert settings["read_overflow_mode"] == "throw"
    assert settings["log_comment"] == "mcp:run_query:jai@example.com"


def test_log_comment_cannot_be_used_for_injection():
    assert log_comment("t", "a'b\n--c") == "mcp:t:a_b_--c"
    assert log_comment("t", "") == "mcp:t:unknown"


@pytest.mark.parametrize(
    "sql", ["INSERT INTO t VALUES (1)", "SELECT 1 SETTINGS readonly=0", "SELECT 1; SELECT 2"]
)
def test_runner_rejects_unsafe_sql_before_contacting_clickhouse(sql):
    client = FakeClient()
    with pytest.raises(QueryRejected):
        QueryRunner(client).run(sql, tool="run_query", caller="me")
    assert client.calls == []


def test_runner_caps_rows_and_reports_truncation_and_cost():
    client = FakeClient(
        Result(["n"], [(i,) for i in range(6)], {"read_rows": "60", "read_bytes": "480"})
    )
    result = QueryRunner(client).run("SELECT n FROM t", tool="run_query", caller="me", max_rows=5)
    assert len(result.rows) == 5 and result.truncated
    assert result.stats["rows_read"] == 60 and result.stats["bytes_read"] == 480
    assert client.calls[0][2]["max_result_rows"] == 6


def test_runner_clamps_max_rows():
    client = FakeClient()
    QueryRunner(client).run("SELECT 1", tool="run_query", caller="me", max_rows=10**9)
    assert client.calls[0][2]["max_result_rows"] == 1001


def test_database_errors_are_short_and_limits_get_advice():
    limit = database_error(Exception("Code: 241. DB::Exception: Memory limit exceeded"))
    assert "resource limit" in str(limit)
    unknown = database_error(
        Exception(
            "HTTPDriver received ClickHouse error Code: 47. DB::Exception: Unknown "
            "expression identifier `clse` in scope SELECT clse. (UNKNOWN_IDENTIFIER) "
            "(version 25.3.1)\n stack trace ..."
        )
    )
    assert str(unknown).startswith("ClickHouse error: Code: 47.")
    assert "stack trace" not in str(unknown) and "version 25" not in str(unknown)


# format ---------------------------------------------------------------------


def test_table_renders_values_and_stays_under_the_byte_cap():
    out = fmt.table(
        ["a", "b"],
        [[Decimal("1.50"), datetime(2026, 1, 2, tzinfo=UTC)], [None, b"US\0"]],
        stats={"rows_read": 9},
    )
    lines = out.splitlines()
    assert lines[1] == "1.50\t2026-01-02T00:00:00+00:00"
    assert lines[2] == "NULL\tUS"
    assert lines[-1] == "-- 2 rows; rows_read=9"
    big = fmt.table(["x"], [["y" * 250] for _ in range(1000)])
    assert len(big.encode()) <= fmt.MAX_OUTPUT_BYTES
    assert "32 KB" in big.splitlines()[-1]


def test_cells_escape_tabs_and_newlines():
    assert fmt.cell("a\tb\nc") == "a\\tb\\nc"


# auth -----------------------------------------------------------------------


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(key, **overrides):
    now = int(time.time())
    claims = {
        "aud": [AUD],
        "iss": f"https://{TEAM}",
        "iat": now,
        "exp": now + 300,
        "email": "jai@example.com",
        **overrides,
    }
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def verifier(key):
    jwk_client = SimpleNamespace(
        get_signing_key_from_jwt=lambda _: SimpleNamespace(key=key.public_key())
    )
    return AccessVerifier(TEAM, AUD, jwk_client=jwk_client)


def test_verifier_accepts_a_valid_access_token(signing_key):
    assert verifier(signing_key).verify(token(signing_key)) == "jai@example.com"


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": ["other-app"]},
        {"iss": "https://evil.cloudflareaccess.com"},
        {"exp": 1000, "iat": 900},
    ],
)
def test_verifier_rejects_wrong_audience_issuer_or_expired(signing_key, overrides):
    with pytest.raises(jwt.InvalidTokenError):
        verifier(signing_key).verify(token(signing_key, **overrides))


def test_verifier_rejects_a_token_signed_by_another_key(signing_key):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(jwt.InvalidTokenError):
        verifier(signing_key).verify(token(other))


def test_verifier_requires_configuration():
    with pytest.raises(ValueError):
        AccessVerifier("", AUD)


# protocol -------------------------------------------------------------------


class RecordingTools:
    def __init__(self):
        self.callers = []

    def run_query(self, sql, max_rows, caller):
        self.callers.append(caller)
        if "boom" in sql:
            raise QueryRejected("Only one SELECT or WITH query is allowed")
        return f"rows<={max_rows}"

    def list_tables(self, namespace):
        raise RuntimeError("secret internal detail")


def call(server, name, arguments):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, arguments)

    return anyio.run(go)


def text_of(result):
    return "".join(getattr(part, "text", "") for part in result.content)


def test_tools_are_listed_with_read_only_annotations():
    server = build_server(RecordingTools)

    async def go():
        async with Client(server) as client:
            return await client.list_tools()

    listed = anyio.run(go).tools
    names = {tool.name for tool in listed}
    assert {
        "list_tables",
        "describe_table",
        "resolve_instrument",
        "run_query",
        "estimate_query",
        "get_bars",
        "portfolio_snapshot",
        "portfolio_executions",
        "data_freshness",
    } <= names
    assert all(tool.annotations and tool.annotations.read_only_hint for tool in listed)
    assert all("ctx" not in (tool.input_schema.get("properties") or {}) for tool in listed)


def test_rejections_reach_the_model_but_crashes_do_not_leak():
    tools = RecordingTools()
    server = build_server(lambda: tools)
    ok = call(server, "run_query", {"sql": "SELECT 1", "max_rows": 7})
    assert not ok.is_error and text_of(ok) == "rows<=7"
    assert tools.callers == ["local"]
    rejected = call(server, "run_query", {"sql": "boom"})
    assert rejected.is_error and "Only one SELECT" in text_of(rejected)
    crashed = call(server, "list_tables", {})
    assert crashed.is_error and "secret internal detail" not in text_of(crashed)


def test_http_requires_access_and_passes_the_verified_caller(signing_key):
    tools = RecordingTools()
    server = build_server(lambda: tools)
    app = AccessMiddleware(
        http_app(server, allowed_hosts=["testserver"]), verifier(signing_key).verify
    )
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "run_query", "arguments": {"sql": "SELECT 1"}},
    }
    headers = {
        "accept": "application/json, text/event-stream",
        "mcp-protocol-version": "2025-06-18",
    }
    with TestClient(app) as http:
        assert http.get("/health").status_code == 200
        assert http.post("/mcp", json=request, headers=headers).status_code == 401
        bad = {**headers, "cf-access-jwt-assertion": token(signing_key, aud=["x"])}
        assert http.post("/mcp", json=request, headers=bad).status_code == 401
        good = {**headers, "cf-access-jwt-assertion": token(signing_key)}
        response = http.post("/mcp", json=request, headers=good)
    assert response.status_code == 200, response.text
    assert tools.callers == ["jai@example.com"]


def test_http_rejects_unknown_host_headers(signing_key):
    server = build_server(RecordingTools)
    app = AccessMiddleware(
        http_app(server, allowed_hosts=["mcp.example.com"]), verifier(signing_key).verify
    )
    with TestClient(app) as http:
        response = http.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "accept": "application/json, text/event-stream",
                "cf-access-jwt-assertion": token(signing_key),
            },
        )
    assert response.status_code in (400, 421)


# tool logic -----------------------------------------------------------------


def test_run_query_tool_renders_rows_and_cost():
    client = FakeClient(
        Result(["symbol", "close"], [("AAPL", Decimal("190.12"))], {"read_rows": "10"})
    )
    out = make_tools(client).run_query("SELECT symbol, close FROM t", 50, "jai@example.com")
    assert out.splitlines()[:2] == ["symbol\tclose", "AAPL\t190.12"]
    assert "rows_read=10" in out
    assert client.calls[0][2]["log_comment"] == "mcp:run_query:jai@example.com"


def test_estimate_query_validates_then_prefixes_explain():
    client = FakeClient(
        Result(["database", "table", "parts", "rows", "marks"], [("market", "bars", 3, 900, 2)])
    )
    tools = make_tools(client)
    tools.estimate_query("SELECT * FROM market.bars;", "me")
    assert client.calls[0][0] == "EXPLAIN ESTIMATE SELECT * FROM market.bars"
    with pytest.raises(QueryRejected):
        tools.estimate_query("EXPLAIN SELECT 1", "me")


def _instrument(**overrides):
    from factorlab.components.api.instruments import Instrument

    values = {
        "kind": "listing",
        "id": LISTING,
        "listing_id": LISTING,
        "security_id": LISTING,
        "entity_id": LISTING,
        "symbol": "AAPL",
        "name": "Apple Inc.",
        "country": "US",
        "exchange": "XNAS",
        "instrument_type": "common_stock",
        "active": True,
        "configured": True,
    }
    return Instrument(**{**values, **overrides})


def test_get_bars_resolves_a_ticker_and_reports_ambiguity():
    other = UUID("22222222-2222-2222-2222-222222222222")
    pages = {
        "AAPL": [_instrument()],
        "SHEL": [
            _instrument(symbol="SHEL", listing_id=other, id=other, country="GB"),
            _instrument(symbol="SHEL"),
        ],
    }
    history = SimpleNamespace(
        resolution="daily",
        source="eodhd",
        derived=False,
        bars=[SimpleNamespace(t="2026-11-30", open=1, high=2, low=0.5, close=1.5, volume=10)],
    )
    instruments = SimpleNamespace(
        inventory=lambda search, *args: SimpleNamespace(items=pages.get(search, [])),
        prices=lambda listing_id, range_: history,
    )
    tools = Tools(Backend(runner=None, catalog=None, instruments=instruments, portfolio=None))
    out = tools.get_bars("AAPL", "1m")
    assert f"listing_id={LISTING}" in out and "2026-11-30\t1\t2\t0.5\t1.5\t10" in out
    with pytest.raises(QueryRejected, match="several listings"):
        tools.get_bars("SHEL")
    with pytest.raises(QueryRejected, match="resolve_instrument"):
        tools.get_bars("NOPE")


def test_snapshot_picks_the_only_real_account():
    accounts = [
        {"broker_code": "ibkr", "account_id": "U1", "simulated": False},
        {"broker_code": "ibkr", "account_id": "SIM_1", "simulated": True},
    ]
    seen = {}

    def snapshot(account, dataset):
        seen["account"] = account["account_id"]
        return SimpleNamespace(
            snapshot_time=None, freshness="not_reported", source_channel=None, items=[]
        )

    portfolio = SimpleNamespace(accounts=lambda: accounts, snapshot=snapshot)
    tools = Tools(Backend(runner=None, catalog=None, instruments=None, portfolio=portfolio))
    assert "No rows" in tools.portfolio_snapshot()
    assert seen["account"] == "U1"
    with pytest.raises(QueryRejected, match="No such account"):
        tools.portfolio_snapshot(account_id="U9")


def test_settings_parse_allowed_hosts():
    settings = McpSettings(allowed_hosts="a.example.com, 127.0.0.1:*,")
    assert settings.host_list == ["a.example.com", "127.0.0.1:*"]
