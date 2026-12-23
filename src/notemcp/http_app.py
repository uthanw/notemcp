"""HTTP transport for notemcp: streamable HTTP at /mcp, for remote MCP clients.

Same server/tools as stdio; deployment is via systemd (notemcp-http.service).
NOTEMCP_HTTP_HOST / NOTEMCP_HTTP_PORT control the bind address (default
127.0.0.1:8930 — set host 0.0.0.0 to expose remotely).
"""

from __future__ import annotations

import os

import uvicorn
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from .server import server

_host = os.environ.get("NOTEMCP_HTTP_HOST", "127.0.0.1")
_port = int(os.environ.get("NOTEMCP_HTTP_PORT", "8930"))

# stateless=True: each POST handled independently, no session affinity needed —
# clients (and load balancers) can reconnect freely. GET (SSE listening) is
# rejected in this mode; typical remote clients use request/response only.
session_manager = StreamableHTTPSessionManager(
    app=server,
    event_store=None,
    json_response=True,
    stateless=True,
)


def run_http() -> None:
    import contextlib
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import Response
    from starlette.routing import Route

    # lifespan must stay running so the session manager can answer requests
    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with session_manager.run():
            yield

    async def handle(request: Request) -> Response:
        # bridge Starlette Request -> raw ASGI for the MCP session manager
        await session_manager.handle_request(
            request.scope, request.receive, request._send
        )
        return Response()

    app = Starlette(
        routes=[Route("/mcp", handle, methods=["GET", "POST", "DELETE"])],
        lifespan=lifespan,
    )
    uvicorn.run(app, host=_host, port=_port, log_level="warning")
