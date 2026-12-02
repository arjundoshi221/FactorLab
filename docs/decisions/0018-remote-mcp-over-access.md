---
id: ADR-0018
title: Remote ClickHouse MCP server on its own hostname behind a Cloudflare Access app with Managed OAuth
status: accepted
date: 2026-12-02
status_note: The owner approved the design on 2026-12-02; implementation is feature F-050 and is in progress.
status_confirmed: false
---
# ADR-0018 — Remote ClickHouse MCP server on its own hostname behind a Cloudflare Access app with Managed OAuth

## Context

- There is no path for an LLM to read FactorLab data. The only programmatic read access is
  `scripts/read_clickhouse.py`: a CLI over an SSH tunnel that returns at most 30 rows. The
  hub API (`components/api`) is a backend for the UI, not a tool surface for an LLM.
- We want Claude clients (Claude Code, Claude Desktop, claude.ai, mobile) to query the
  ClickHouse v2 data directly, through discovery tools, a guarded SQL tool and a few domain
  tools. Clients other than Claude Code cannot use a local stdio server, so the server has
  to be reachable remotely.
- ClickHouse listens on loopback only. The hub has no in-app login, and Cloudflare Access,
  reached through the outbound tunnel, is its only authentication
  ([ADR-0016](0016-edge-routing-and-access.md)). Nothing may get a public port.
- ClickHouse is memory-tight (4.5 GiB server cap, with a history of OOM loops). SQL written
  by an LLM must therefore be capped by the server, not only by a keyword filter in Python.
- `broker.*` and `book.*` hold IBKR account data. Anyone who can reach the tool can read
  them.
- Repository rules apply: components cannot import each other, environment variables are
  read only in `factorlab.core`, and `fastapi`/`uvicorn` may ship only in the api image.

## Decision

- **An `mcp` service in the api image.** The server lives in
  `components/api/src/factorlab/components/api/mcp/`, with the console script
  `factorlab-mcp`. It uses the official `mcp` Python SDK (FastMCP, Streamable HTTP,
  stateless JSON). It reuses the api's catalog descriptions and repositories, which a
  separate component could not import. It runs as its own compose service: own process,
  port `127.0.0.1:8300`, `mem_limit: 384m`, read-only filesystem, network `backend`, and
  its own ClickHouse user. Its blast radius is therefore separate from the hub's.
  `--transport stdio` exists for local development only.
- **Its own hostname: `mcp.arjundoshi221.com`.** A tunnel ingress rule sends the hostname to
  `http://127.0.0.1:8300`. A separate self-hosted Access application covers that hostname
  only. It has **Managed OAuth** turned on, with dynamic client registration, redirect URIs
  allowed for claude.ai and Claude Code, a 15-minute access token and a 1–2 week grant. Its
  policy allows only named emails. The hub's Access application and its browser-SSO
  behaviour are unchanged.
- **The origin re-verifies Access.** ASGI middleware (`mcp/auth.py`) verifies
  `Cf-Access-Jwt-Assertion` against the team's JWKS
  (`https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`) and the app's AUD tag. It
  fails closed with 401 and takes the caller's email from the token for the audit trail.
  `FACTORLAB_MCP_ACCESS_TEAM_DOMAIN` and `FACTORLAB_MCP_ACCESS_AUD` are read through
  `factorlab.core` settings.
- **A constrained ClickHouse user, `mcp_reader`.** secrets-agent generates it next to
  `factorlab` and `monitor`, with password secret `CLICKHOUSE_MCP_PASSWORD`, rendered into
  the tmpfs volume `mcp_runtime`.
  - Profile: `readonly=2`, `max_execution_time=30`, `max_memory_usage=500000000`,
    `max_threads=4`, `max_rows_to_read=500000000`, `max_bytes_to_read=4000000000`
    (`read_overflow_mode=throw`), `max_result_rows=10000` (`result_overflow_mode=break`),
    `max_concurrent_queries_for_user=2`.
  - `<constraints>` cap these values and make `readonly` const, so a query's `SETTINGS`
    clause cannot raise them.
  - A quota on queries and rows read per hour.
  - Grants: `SELECT` on `ref`, `market`, `fundamentals`, `alt`, `derived`, `broker`,
    `book`, `risk`, `meta` and `research`. No `raw.*`, no legacy `factorlab.*`, no writes.
- **One SQL guard.** `validate_sql` moves from `scripts/read_clickhouse.py` into
  `factorlab.clickhouse.readonly.validate_select` (`libs/clickhouse`). The script and the
  MCP server both import it. The guard accepts one SELECT/WITH statement. The app adds a
  concurrency semaphore of 2, a row cap of 1,000 and a response cap of about 32 KB.
- **Every query is attributable.** Each query carries
  `log_comment='mcp:<tool>:<email>'`, so `system.query_log` shows `user='mcp_reader'` and
  the tool and caller. Each tool call also writes one JSON line to
  `/var/log/factorlab/api/mcp.jsonl`.

## Consequences

- Claude clients can explore and query the data without SSH. The safety limits are
  enforced by ClickHouse itself (profile, constraints, quota and grants), so a guard bypass
  still cannot write, read `raw.*`, or exhaust server memory.
- **The edge invariant changes.** `deploy/edge/README.md` and ADR-0016 say that only the
  api and web routes are served, on the hub hostname. A second public hostname with a
  second Access application is now part of the edge. The README must document it, with its
  own invariants: tunnel-only DNS, an Access app covering the whole hostname, and no
  Bypass. This adds a second place where authentication is decided, which ADR-0016 avoided
  for the hub. We accept that because the MCP app needs OAuth for non-browser clients,
  and the hub app should keep plain browser SSO.
- **The edge canary must cover the new hostname.**
  [`edge-canary.yml`](../../.github/workflows/edge-canary.yml) must request
  `https://mcp.arjundoshi221.com/mcp` without credentials and fail on anything except a
  401/403 or a redirect to Access. A 200 is a failure.
- The Access policy is the only thing protecting `broker.*` and `book.*` from an
  authenticated caller. `mcp_reader` can read them by design.
- The api image grows by the `mcp` SDK and `pyjwt[crypto]`. UI branch trials of the api
  image must also replace and verify the `mcp` service (`deploy/testing/ui_test.py`,
  `branch-ui-deploy.yml`).
- **Risk: claude.ai may not send the token.** There are community reports that claude.ai's
  custom connector completes the Access OAuth flow and then does not send the bearer
  token. If that happens, Claude Code and Claude Desktop still work (Desktop through
  `mcp-remote` if needed), and the claude.ai problem is tracked separately. It is not a
  reason to weaken the origin check.
- Implementation, deploy wiring and verification are tracked in F-050.

## Alternatives considered

- **Local stdio server only.** Run `factorlab-mcp` on the user's PC over the existing SSH
  tunnel. Rejected: only Claude Code can use it; claude.ai, Desktop on other machines and
  mobile cannot. It also hands an SSH key to every client machine. stdio is kept for local
  development.
- **Mount the server on the hub hostname** (for example `arjundoshi221.com/mcp`, through
  the existing Access app). Rejected: MCP clients need OAuth (Managed OAuth with dynamic
  client registration). Turning that on for the hub app would change its browser-SSO
  behaviour. Scoping a separate app to a path is the path-scoped Access pattern that
  ADR-0016 rejects, because it can shadow the hostname-wide app. A separate hostname keeps
  both apps hostname-wide and independent.
