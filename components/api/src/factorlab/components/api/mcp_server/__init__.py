"""FactorLab's MCP server: read-only ClickHouse access for Claude and other MCP clients.

Runs as its own service (``factorlab-mcp``) from the api image. Over HTTP it sits behind
a Cloudflare Access application with Managed OAuth and re-verifies the Access JWT on
every request; ClickHouse is queried as the constrained ``mcp_reader`` user.
"""
