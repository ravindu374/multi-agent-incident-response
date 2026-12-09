"""MCP over HTTP, for Docker (Block 9c): the servers in their own containers on an internal network.

On the laptop the service starts the MCP servers as child processes and talks to them over a private pipe
(stdio). In Docker each kind of server is its own container, reached over the MCP streamable HTTP transport
on a network with no way in from outside (docker-compose.app.yml), and every request must carry a shared
secret token (Authorization: Bearer ...). Two locks: the network, and the token.

    one app, several servers   the evidence container serves all four domains, each at /mcp/<domain>
    /healthz                   the one path without a token (Docker's health check); says nothing else
    secrets                    read from NAME, or from the file NAME_FILE names (Docker secrets mount files
                               at /run/secrets/..., so a secret never appears in `docker inspect`)
"""
from __future__ import annotations

import hmac
import json
import os
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any


class MissingSecret(RuntimeError):
    pass


def secret_from_env(name: str, required: bool = True) -> str | None:
    """The secret in NAME, or in the file whose path is in NAME_FILE."""
    value = os.environ.get(name)
    path = os.environ.get(f"{name}_FILE")
    if not value and path:
        try:
            with open(path, encoding="utf-8") as f:
                value = f.read().strip()
        except OSError as exc:  # missing, or the empty folder Docker mounts when the secret file was never made
            raise MissingSecret(f"{name}_FILE is {path}, which cannot be read ({exc.strerror}); make the secrets "
                                "with: python docker/make_secrets.py") from exc
    if not value and required:
        raise MissingSecret(f"no secret in {name} or {name}_FILE")
    return value or None


class BearerToken:
    """ASGI middleware: every HTTP request needs `Authorization: Bearer <token>`, except the open paths."""

    def __init__(self, app, token: str, open_paths: tuple[str, ...] = ("/healthz",)):
        if not token or len(token) < 16:
            raise ValueError("the MCP token must be at least 16 characters")
        self.app, self.expected, self.open_paths = app, f"Bearer {token}".encode(), open_paths

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] not in self.open_paths:
            given = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                body = json.dumps({"error": "unauthorized: this MCP server needs its token"}).encode()
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def build_app(servers: dict[str, Any], token: str, allowed_hosts: list[str] | None = None):
    """One ASGI app serving each MCPServer at its path (path -> server), behind the token.
    allowed_hosts: Host headers accepted (DNS-rebinding protection), e.g. ["gateway:*"]; localhost always."""
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", *(allowed_hosts or [])]
    security = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts,
                                         allowed_origins=[])
    subs = [server.streamable_http_app(streamable_http_path=path, transport_security=security, host="0.0.0.0")
            for path, server in servers.items()]

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:  # each server's session manager runs for the app's lifetime
            for sub in subs:
                await stack.enter_async_context(sub.router.lifespan_context(sub))
            yield

    async def healthz(request):
        return PlainTextResponse("ok")

    routes = [Route("/healthz", healthz), *(route for sub in subs for route in sub.routes)]
    return BearerToken(Starlette(routes=routes, lifespan=lifespan), token)


def serve(servers: dict[str, Any], token: str, host: str, port: int, allowed_hosts: list[str] | None = None) -> None:
    import uvicorn

    uvicorn.run(build_app(servers, token, allowed_hosts), host=host, port=port, log_level="warning")
