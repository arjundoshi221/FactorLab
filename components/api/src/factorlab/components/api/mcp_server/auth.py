"""Cloudflare Access verification at the origin (defense in depth behind Managed OAuth).

Access authenticates every MCP client at the edge and forwards a signed
``Cf-Access-Jwt-Assertion``. This ASGI middleware re-verifies it (RS256 against the team's
JWKS, audience = the Access application's AUD tag, issuer = the team domain) and fails
closed, so a misrouted tunnel rule or a request that bypasses Access never reaches a
tool. The verified email becomes the caller recorded in ``log_comment``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import anyio.to_thread
import jwt
from starlette.types import ASGIApp, Receive, Scope, Send

LOGGER = logging.getLogger("factorlab.mcp.auth")
HEADER = b"cf-access-jwt-assertion"
PUBLIC_PATHS = frozenset({"/health"})
CALLER_KEY = "mcp_caller"


class AccessVerifier:
    """Verify Access JWTs; keys are fetched from the team JWKS and cached."""

    def __init__(
        self,
        team_domain: str,
        audience: str,
        *,
        jwk_client: Any | None = None,
        leeway: int = 30,
    ) -> None:
        team = team_domain.strip().removeprefix("https://").rstrip("/")
        if not team or not audience:
            raise ValueError("Cloudflare Access team domain and AUD tag are required")
        self.issuer = f"https://{team}"
        self.audience = audience
        self.leeway = leeway
        self.jwk_client = jwk_client or jwt.PyJWKClient(
            f"{self.issuer}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600, timeout=10
        )

    def verify(self, token: str) -> str:
        """Return the caller (email, or service-token common name); raise on any failure."""

        key = self.jwk_client.get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=self.audience,
            issuer=self.issuer,
            leeway=self.leeway,
            options={"require": ["exp", "iat", "aud", "iss"]},
        )
        caller = claims.get("email") or claims.get("common_name") or claims.get("sub")
        if not caller:
            raise jwt.InvalidTokenError("token names no caller")
        return str(caller)


class AccessMiddleware:
    """Reject every HTTP request except ``/health`` without a valid Access JWT."""

    def __init__(self, app: ASGIApp, verify: Callable[[str], str]) -> None:
        self.app = app
        self.verify = verify

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return
        token = dict(scope.get("headers") or []).get(HEADER, b"").decode("latin-1").strip()
        if not token:
            await _deny(send, "missing Cloudflare Access assertion")
            return
        try:
            caller = await anyio.to_thread.run_sync(self.verify, token)
        except Exception as exc:  # noqa: BLE001 - any failure, including a JWKS fetch error, denies
            LOGGER.warning("access token rejected", extra={"reason": type(exc).__name__})
            await _deny(send, "invalid Cloudflare Access assertion")
            return
        scope.setdefault("state", {})[CALLER_KEY] = caller
        await self.app(scope, receive, send)


class LocalCaller:
    """Mark every request with a fixed caller (stdio, or HTTP with auth explicitly off)."""

    def __init__(self, app: ASGIApp, caller: str) -> None:
        self.app = app
        self.caller = caller

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            scope.setdefault("state", {})[CALLER_KEY] = self.caller
        await self.app(scope, receive, send)


async def _deny(send: Send, reason: str) -> None:
    body = json.dumps({"error": "unauthorized", "detail": reason}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"www-authenticate", b'Bearer realm="factorlab-mcp"'),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
