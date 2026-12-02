"""``FACTORLAB_MCP_*`` settings for the MCP service."""

from __future__ import annotations

from pydantic_settings import SettingsConfigDict

from factorlab.core.settings import FactorLabSettings


class McpSettings(FactorLabSettings):
    """Bind address, Cloudflare Access verification and allowed Host headers.

    ``access_team_domain`` is the Zero Trust team domain (``<team>.cloudflareaccess.com``)
    and ``access_aud`` the Access application's AUD tag. Over HTTP both are required:
    the server refuses to start without them unless ``allow_unauthenticated`` is set,
    which is for local development only.
    """

    model_config = SettingsConfigDict(env_prefix="FACTORLAB_MCP_")

    host: str = "0.0.0.0"  # noqa: S104 - inside the container; compose publishes loopback only
    port: int = 8300
    access_team_domain: str = ""
    access_aud: str = ""
    allow_unauthenticated: bool = False
    # Comma-separated Host header values accepted by the transport (DNS-rebinding guard).
    allowed_hosts: str = "mcp.arjundoshi221.com,127.0.0.1:*,localhost:*"

    @property
    def host_list(self) -> list[str]:
        return [item.strip() for item in self.allowed_hosts.split(",") if item.strip()]
