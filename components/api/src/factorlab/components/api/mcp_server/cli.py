"""``factorlab-mcp``: serve the FactorLab MCP server over Streamable HTTP or stdio.

HTTP (the container default) requires the Cloudflare Access team domain and AUD tag
unless ``FACTORLAB_MCP_ALLOW_UNAUTHENTICATED`` is set for local development. stdio is
for a workstation: ClickHouse is reached through ``CLICKHOUSE_SSH_*`` (an SSH tunnel to
the VPS loopback), e.g. ``uv run --env-file .env factorlab-mcp --transport stdio``.
"""

from __future__ import annotations

import argparse
import atexit
import logging
import sys
import threading

import uvicorn

from factorlab.clickhouse import ClickHouse
from factorlab.components.api.mcp_server.auth import AccessMiddleware, AccessVerifier, LocalCaller
from factorlab.components.api.mcp_server.server import build_server, http_app
from factorlab.components.api.mcp_server.settings import McpSettings
from factorlab.components.api.mcp_server.tools import Backend, Tools
from factorlab.core.build import build_info
from factorlab.core.logging import configure_logging
from factorlab.runtime.monitor import monitor_client

LOGGER = logging.getLogger("factorlab.mcp")


def _tools() -> Tools:
    client = ClickHouse.from_environment(autogenerate_session_id=False).client
    return Tools(Backend.from_client(client))


def start_heartbeat(service: str = "mcp") -> None:
    """UDP heartbeats for the monitor (no-op unless FACTORLAB_MONITOR_ADDR is set)."""

    client = monitor_client(service)
    client.heartbeat("starting")
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(client.interval_s):
            client.heartbeat()

    threading.Thread(target=beat, name="mcp-heartbeat", daemon=True).start()

    def stopping() -> None:
        stop.set()
        client.heartbeat("stopping")

    atexit.register(stopping)


def main(argv: list[str] | None = None) -> int:
    settings = McpSettings()
    parser = argparse.ArgumentParser(prog="factorlab-mcp", description=__doc__)
    parser.add_argument("--transport", choices=("http", "stdio"), default="http")
    parser.add_argument("--host", default=settings.host, help="bind address (FACTORLAB_MCP_HOST)")
    parser.add_argument("--port", type=int, default=settings.port, help="FACTORLAB_MCP_PORT")
    args = parser.parse_args(argv)

    version = build_info().version or ""
    server = build_server(_tools, version=version)
    if args.transport == "stdio":
        # stdout carries the protocol; logs must go to stderr only.
        logging.basicConfig(stream=sys.stderr, level=logging.INFO)
        server.run("stdio")
        return 0

    configure_logging(component="api", service="mcp")
    app = http_app(server, allowed_hosts=settings.host_list)
    if settings.access_team_domain and settings.access_aud:
        verifier = AccessVerifier(settings.access_team_domain, settings.access_aud)
        app = AccessMiddleware(app, verifier.verify)
    elif settings.allow_unauthenticated:
        LOGGER.warning("MCP HTTP auth is OFF (FACTORLAB_MCP_ALLOW_UNAUTHENTICATED); dev only")
        app = LocalCaller(app, "unauthenticated")
    else:
        LOGGER.error(
            "refusing to serve: set FACTORLAB_MCP_ACCESS_TEAM_DOMAIN and FACTORLAB_MCP_ACCESS_AUD"
        )
        return 2
    start_heartbeat()
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
