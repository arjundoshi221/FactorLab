import hashlib
import importlib.util
import os
import stat
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

import pytest


def _load_agent_module():
    return importlib.reload(importlib.import_module("factorlab.components.secrets_agent.agent"))


def _configure_paths(agent, tmp_path, monkeypatch):
    clickhouse = tmp_path / "clickhouse"
    india = tmp_path / "india"
    us = tmp_path / "us"
    political = tmp_path / "political"
    monkeypatch.setattr(agent, "CLICKHOUSE_DIR", clickhouse)
    monkeypatch.setattr(agent, "INDIA_DIR", india)
    monkeypatch.setattr(agent, "US_DIR", us)
    monkeypatch.setattr(agent, "POLITICAL_DIR", political)
    monkeypatch.setattr(agent, "TOKEN_FILE", india / "UPSTOX_ACCESS_TOKEN")
    monkeypatch.setattr(agent, "TOKEN_EXPIRY_FILE", india / "UPSTOX_ACCESS_TOKEN.expires_at")
    monkeypatch.setattr(agent, "SCHWAB_TOKEN_FILE", us / "SCHWAB_ACCESS_TOKEN")
    monkeypatch.setattr(agent, "SCHWAB_TOKEN_EXPIRY_FILE", us / "SCHWAB_ACCESS_TOKEN.expires_at")
    return clickhouse, india, us, political


def test_render_bundle_writes_static_and_rotating_secrets(tmp_path, monkeypatch):
    agent = _load_agent_module()
    clickhouse, india, us, political = _configure_paths(agent, tmp_path, monkeypatch)
    expiry = (datetime.now(UTC) + timedelta(hours=6)).isoformat()
    payload = {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "secrets": {
            "CLICKHOUSE_PASSWORD": "database-password",
            "CLICKHOUSE_PASSWORD_SHA256": hashlib.sha256(b"database-password").hexdigest(),
            "UPSTOX_ACCESS_TOKEN": "daily-token",
            "SCHWAB_ACCESS_TOKEN": "short-lived-token",
            "EODHD_API_KEY": "eodhd-key",
            "FACTORLAB_API_KEY": "factorlab-api-key",
        },
        "upstox": {"status": "valid", "expires_at": expiry},
        "schwab": {"status": "valid", "access_expires_at": expiry},
    }

    assert agent._render_bundle(payload) == "upstox=valid, schwab=valid"
    assert (india / "UPSTOX_ACCESS_TOKEN").read_text() == "daily-token"
    assert (us / "SCHWAB_ACCESS_TOKEN").read_text() == "short-lived-token"
    assert (india / "CLICKHOUSE_PASSWORD").read_text() == "database-password"
    assert (us / "EODHD_API_KEY").read_text() == "eodhd-key"
    assert (political / "CLICKHOUSE_PASSWORD").read_text() == "database-password"
    assert (political / "FACTORLAB_API_KEY").read_text() == "factorlab-api-key"
    assert (
        "<password_sha256_hex>" + hashlib.sha256(b"database-password").hexdigest()
        in (clickhouse / "runtime-users.xml").read_text()
    )
    assert (
        "<query_profiler_cpu_time_period_ns>0</query_profiler_cpu_time_period_ns>"
        in (clickhouse / "runtime-users.xml").read_text()
    )
    assert (
        "<query_profiler_real_time_period_ns>0</query_profiler_real_time_period_ns>"
        in (clickhouse / "runtime-users.xml").read_text()
    )


def test_render_bundle_removes_an_expired_upstox_token(tmp_path, monkeypatch):
    agent = _load_agent_module()
    _, india, _, _ = _configure_paths(agent, tmp_path, monkeypatch)
    india.mkdir()
    (india / "UPSTOX_ACCESS_TOKEN").write_text("stale-token")
    (india / "UPSTOX_ACCESS_TOKEN.expires_at").write_text("2026-01-01T00:00:00+00:00")
    payload = {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "secrets": {
            "CLICKHOUSE_PASSWORD": "database-password",
            "CLICKHOUSE_PASSWORD_SHA256": hashlib.sha256(b"database-password").hexdigest(),
            "UPSTOX_ACCESS_TOKEN": None,
            "SCHWAB_ACCESS_TOKEN": None,
            "EODHD_API_KEY": "eodhd-key",
            "FACTORLAB_API_KEY": "factorlab-api-key",
        },
        "upstox": {"status": "expired"},
        "schwab": {"status": "reauth_required"},
    }

    assert agent._render_bundle(payload) == "upstox=expired, schwab=reauth_required"
    assert not (india / "UPSTOX_ACCESS_TOKEN").exists()
    assert not (india / "UPSTOX_ACCESS_TOKEN.expires_at").exists()


def test_render_bundle_removes_schwab_token_when_refresh_fails(tmp_path, monkeypatch):
    agent = _load_agent_module()
    _, _, us, _ = _configure_paths(agent, tmp_path, monkeypatch)
    us.mkdir()
    (us / "SCHWAB_ACCESS_TOKEN").write_text("stale-token")
    (us / "SCHWAB_ACCESS_TOKEN.expires_at").write_text("2026-01-01T00:00:00+00:00")
    payload = {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "secrets": {
            "CLICKHOUSE_PASSWORD": "database-password",
            "CLICKHOUSE_PASSWORD_SHA256": hashlib.sha256(b"database-password").hexdigest(),
            "UPSTOX_ACCESS_TOKEN": None,
            "SCHWAB_ACCESS_TOKEN": None,
            "EODHD_API_KEY": "eodhd-key",
            "FACTORLAB_API_KEY": "factorlab-api-key",
        },
        "upstox": {"status": "missing"},
        "schwab": {"status": "refresh_failed"},
    }

    assert agent._render_bundle(payload) == "upstox=missing, schwab=refresh_failed"
    assert not (us / "SCHWAB_ACCESS_TOKEN").exists()
    assert not (us / "SCHWAB_ACCESS_TOKEN.expires_at").exists()


def test_render_bundle_does_not_require_eodhd_for_github_universe(tmp_path, monkeypatch):
    agent = _load_agent_module()
    _, _, us, _ = _configure_paths(agent, tmp_path, monkeypatch)
    payload = {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "secrets": {
            "CLICKHOUSE_PASSWORD": "database-password",
            "CLICKHOUSE_PASSWORD_SHA256": hashlib.sha256(b"database-password").hexdigest(),
            "UPSTOX_ACCESS_TOKEN": None,
            "SCHWAB_ACCESS_TOKEN": None,
            "FACTORLAB_API_KEY": "factorlab-api-key",
        },
        "upstox": {"status": "missing"},
        "schwab": {"status": "reauth_required"},
    }

    assert agent._render_bundle(payload) == "upstox=missing, schwab=reauth_required"
    assert not (us / "EODHD_API_KEY").exists()


def test_render_bundle_writes_ibkr_gateway_and_client_secrets(tmp_path, monkeypatch):
    agent = _load_agent_module()
    _configure_paths(agent, tmp_path, monkeypatch)
    paper, live, ibkr_client = (
        tmp_path / name for name in ("ibkr-paper", "ibkr-live", "ibkr-client")
    )
    for directory in (paper, live, ibkr_client):
        directory.mkdir()
    monkeypatch.setattr(agent, "IBKR_PAPER_DIR", paper)
    monkeypatch.setattr(agent, "IBKR_LIVE_DIR", live)
    monkeypatch.setattr(agent, "IBKR_CLIENT_DIR", ibkr_client)
    (live / "TWS_PASSWORD").write_text("stale-live-password")
    payload = {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "secrets": {
            "CLICKHOUSE_PASSWORD": "database-password",
            "CLICKHOUSE_PASSWORD_SHA256": hashlib.sha256(b"database-password").hexdigest(),
            "FACTORLAB_API_KEY": "factorlab-api-key",
            "IBKR_PAPER_PASSWORD": "paper-password",
            "IBKR_LIVE_PASSWORD": None,
            "IBKR_VNC_PASSWORD": "vnc-password",
            "IBKR_FLEX_TOKEN": "flex-token",
        },
        "upstox": {"status": "missing"},
        "schwab": {"status": "missing"},
    }

    assert agent._render_bundle(payload) == "upstox=missing, schwab=missing, ibkr=paper"
    assert (paper / "TWS_PASSWORD").read_text() == "paper-password"
    assert (paper / "VNC_SERVER_PASSWORD").read_text() == "vnc-password"
    assert not (live / "TWS_PASSWORD").exists()
    assert (live / "VNC_SERVER_PASSWORD").read_text() == "vnc-password"
    assert (ibkr_client / "CLICKHOUSE_PASSWORD").read_text() == "database-password"
    assert (ibkr_client / "IBKR_FLEX_TOKEN").read_text() == "flex-token"


@pytest.mark.skipif(os.name != "posix", reason="re-rendering replaces read-only files")
def test_a_removed_flex_token_is_removed_from_the_client_volume(tmp_path, monkeypatch):
    agent = _load_agent_module()
    client = tmp_path / "ibkr-client"
    client.mkdir()
    monkeypatch.setattr(agent, "IBKR_CLIENT_DIR", client)
    monkeypatch.setattr(agent, "IBKR_PAPER_DIR", tmp_path / "absent-paper")
    monkeypatch.setattr(agent, "IBKR_LIVE_DIR", tmp_path / "absent-live")

    agent._render_ibkr({"IBKR_FLEX_TOKEN": "flex-token"}, "database-password")
    assert (client / "IBKR_FLEX_TOKEN").read_text() == "flex-token"
    agent._render_ibkr({"IBKR_FLEX_TOKEN": None}, "database-password")
    assert not (client / "IBKR_FLEX_TOKEN").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_consumer_secrets_are_readable_by_non_root_consumers(tmp_path):
    agent = _load_agent_module()
    target = tmp_path / "CLICKHOUSE_PASSWORD"
    agent._atomic_write(target, "secret")
    assert stat.S_IMODE(target.stat().st_mode) == 0o444
    assert not list(tmp_path.glob(".CLICKHOUSE_PASSWORD.*")), "no temporary file is left behind"


def _schwab_pool_payload(acct2_status, acct2_token):
    expiry = (datetime.now(UTC) + timedelta(minutes=25)).isoformat()
    return {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "secrets": {
            "CLICKHOUSE_PASSWORD": "database-password",
            "CLICKHOUSE_PASSWORD_SHA256": hashlib.sha256(b"database-password").hexdigest(),
            "SCHWAB_ACCESS_TOKEN": "primary-token",
            "SCHWAB_ACCESS_TOKEN_ACCT2": acct2_token,
            "FACTORLAB_API_KEY": "factorlab-api-key",
        },
        "upstox": {"status": "missing"},
        "schwab": {"status": "valid", "access_expires_at": expiry},
        "schwab_accounts": {
            "primary": {"status": "valid", "access_expires_at": expiry},
            "acct2": {"status": acct2_status, "access_expires_at": expiry},
            "../escape": {"status": "valid", "access_expires_at": expiry},
        },
    }


def test_render_bundle_writes_and_removes_pooled_schwab_accounts(tmp_path, monkeypatch):
    agent = _load_agent_module()
    _, _, us, _ = _configure_paths(agent, tmp_path, monkeypatch)

    status = agent._render_bundle(_schwab_pool_payload("valid", "second-token"))
    assert status == "upstox=missing, schwab=primary:valid,acct2:valid"
    assert (us / "SCHWAB_ACCESS_TOKEN").read_text() == "primary-token"
    assert (us / "SCHWAB_ACCESS_TOKEN_ACCT2").read_text() == "second-token"
    assert (us / "SCHWAB_ACCESS_TOKEN_ACCT2.expires_at").exists()
    assert not (tmp_path / "escape").exists()


def test_render_bundle_removes_invalid_and_orphaned_schwab_accounts(tmp_path, monkeypatch):
    agent = _load_agent_module()
    _, _, us, _ = _configure_paths(agent, tmp_path, monkeypatch)
    us.mkdir()
    for name in ("SCHWAB_ACCESS_TOKEN_ACCT2", "SCHWAB_ACCESS_TOKEN_OLD"):
        (us / name).write_text("stale")
        (us / f"{name}.expires_at").write_text("2099-01-01T00:00:00+00:00")
    status = agent._render_bundle(_schwab_pool_payload("reauth_required", None))
    assert status == "upstox=missing, schwab=primary:valid,acct2:reauth_required"
    assert (us / "SCHWAB_ACCESS_TOKEN").read_text() == "primary-token"
    assert not list(us.glob("SCHWAB_ACCESS_TOKEN_*"))


def test_expired_pooled_schwab_token_is_removed_locally(tmp_path, monkeypatch):
    agent = _load_agent_module()
    _, _, us, _ = _configure_paths(agent, tmp_path, monkeypatch)
    us.mkdir()
    (us / "SCHWAB_ACCESS_TOKEN_ACCT2").write_text("stale")
    (us / "SCHWAB_ACCESS_TOKEN_ACCT2.expires_at").write_text("2026-01-01T00:00:00+00:00")
    agent._expire_local_token()
    assert not list(us.glob("SCHWAB_ACCESS_TOKEN_*"))


MCP_GRANTED_DATABASES = (
    "ref",
    "market",
    "fundamentals",
    "alt",
    "derived",
    "broker",
    "book",
    "risk",
    "meta",
    "research",
)


def _mcp_payload(mcp_password):
    return {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "secrets": {
            "CLICKHOUSE_PASSWORD": "database-password",
            "CLICKHOUSE_PASSWORD_SHA256": hashlib.sha256(b"database-password").hexdigest(),
            "CLICKHOUSE_MCP_PASSWORD": mcp_password,
            "FACTORLAB_API_KEY": "factorlab-api-key",
        },
        "upstox": {"status": "missing"},
        "schwab": {"status": "missing"},
    }


def _render_with_mcp(agent, tmp_path, monkeypatch, mcp_password):
    clickhouse, *_ = _configure_paths(agent, tmp_path, monkeypatch)
    mcp = tmp_path / "mcp"
    mcp.mkdir()
    monkeypatch.setattr(agent, "MCP_DIR", mcp)
    agent._render_bundle(_mcp_payload(mcp_password))
    root = ElementTree.fromstring((clickhouse / "runtime-users.xml").read_text())
    return root, mcp


def test_mcp_reader_user_profile_constraints_quota_and_grants(tmp_path, monkeypatch):
    agent = _load_agent_module()
    root, mcp = _render_with_mcp(agent, tmp_path, monkeypatch, "mcp-password")

    user = root.find("users/mcp_reader")
    assert user is not None
    assert user.findtext("password_sha256_hex") == hashlib.sha256(b"mcp-password").hexdigest()
    assert user.findtext("profile") == "mcp_reader"
    assert user.findtext("quota") == "mcp_reader"
    assert user.find("access_management") is None
    grants = [query.text for query in user.findall("grants/query")]
    assert grants == [
        *(f"GRANT SELECT ON {database}.*" for database in MCP_GRANTED_DATABASES),
        "GRANT SELECT ON system.parts",
        "GRANT SELECT ON system.tables",
        "GRANT SELECT ON system.columns",
    ]

    profile = root.find("profiles/mcp_reader")
    assert profile is not None
    assert {child.tag: child.text for child in profile if child.tag != "constraints"} == {
        "readonly": "2",
        "max_execution_time": "30",
        "max_memory_usage": "500000000",
        "max_threads": "4",
        "max_rows_to_read": "500000000",
        "max_bytes_to_read": "4000000000",
        "read_overflow_mode": "throw",
        "max_result_rows": "10000",
        "result_overflow_mode": "break",
        "max_concurrent_queries_for_user": "2",
    }
    constraints = profile.find("constraints")
    assert constraints is not None
    assert constraints.find("readonly/const") is not None
    assert {
        child.tag: child.findtext("max") for child in constraints if child.tag != "readonly"
    } == {
        "max_memory_usage": "1000000000",
        "max_execution_time": "30",
        "max_rows_to_read": "500000000",
        "max_bytes_to_read": "4000000000",
        "max_threads": "4",
    }
    # The api repositories reused by the MCP server set their own result limits per query.
    for unconstrained in ("max_result_rows", "max_result_bytes", "result_overflow_mode"):
        assert constraints.find(unconstrained) is None

    interval = root.find("quotas/mcp_reader/interval")
    assert interval is not None
    assert interval.findtext("duration") == "3600"
    assert interval.findtext("queries") == "2000"
    assert interval.findtext("read_rows") == "20000000000"

    assert (mcp / "CLICKHOUSE_PASSWORD").read_text() == "mcp-password"
    # The existing users are unchanged.
    assert root.find("users/factorlab") is not None
    assert root.find("users/monitor") is not None


@pytest.mark.parametrize("mcp_password", [None, "", "   "])
def test_mcp_reader_is_omitted_without_its_secret(tmp_path, monkeypatch, mcp_password):
    agent = _load_agent_module()
    root, mcp = _render_with_mcp(agent, tmp_path, monkeypatch, mcp_password)

    assert root.find("users/mcp_reader") is None
    assert root.find("profiles/mcp_reader") is None
    assert root.find("quotas") is None
    assert root.find("users/factorlab") is not None
    assert not (mcp / "CLICKHOUSE_PASSWORD").exists()
