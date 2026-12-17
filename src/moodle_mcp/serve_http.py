"""Run loyaniu/moodle-mcp as a remote MCP server (Streamable HTTP) with a bearer token.

Upstream moodle-mcp only speaks stdio. This wrapper imports its server object
and serves it over HTTP so a Claude custom connector can reach it, and adds
``download_course_file`` backed by a ``/download/{token}`` route.

Environment variables:
  MOODLE_URL        https://<your-moodle>/webservice/rest/server.php   (required)
  MOODLE_TOKEN      your Moodle web service token                        (required)
  MCP_BEARER_TOKEN  a long random secret; Claude must send it as
                    "Authorization: Bearer <secret>"                      (required)
  MCP_PUBLIC_HOST   the public hostname, e.g. moodle-mcp.example.com     (required)
  MCP_PORT          local port to listen on (default 8000)

Run it with ``moodle-mcp-http`` (installed by ``pip install``), ``python -m moodle_mcp.serve_http``
or ``uvicorn moodle_mcp.serve_http:app``.

Routes:
  /mcp              Streamable HTTP MCP endpoint (protected by MCP_BEARER_TOKEN)
  /download/{token} Single-use, 5-minute file downloads without the bearer token
                    (for Claude's code sandbox to fetch original file bytes)

Run behind an HTTPS reverse proxy (Caddy, nginx, Cloudflare Tunnel) on port 443.
The reverse proxy must forward ``/download/`` as well as ``/mcp`` to this server.
Note that reverse proxy and server access logs will contain the single-use download
tokens from ``/download/{token}`` URLs; restrict access to those logs or redact
the path.
"""

import hmac
import os
import sys

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from moodle_mcp import downloads
from moodle_mcp.server import mcp


class RequireBearer:
    """Reject every HTTP request that lacks the right Authorization header."""

    def __init__(self, app, bearer: str):
        self.app = app
        self.expected = f"Bearer {bearer}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            given = headers.get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app(bearer: str, public_host: str, port: int = 8000):
    """Build the ASGI app serving MCP over Streamable HTTP and single-use file downloads."""
    downloads.register(mcp, base_url=f"https://{public_host}")

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[public_host, f"127.0.0.1:{port}", f"localhost:{port}"],
        allowed_origins=[f"https://{public_host}", "https://claude.ai"],
    )

    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=security,
    )
    protected = RequireBearer(mcp_app, bearer)

    async def dispatcher(scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").startswith("/download/"):
            await downloads.download_app(scope, receive, send)
            return
        await protected(scope, receive, send)

    return dispatcher


def _app_from_env():
    """Build the app from the environment variables above, or exit with what is missing."""
    bearer = os.environ.get("MCP_BEARER_TOKEN", "")
    public_host = os.environ.get("MCP_PUBLIC_HOST", "")
    port = int(os.environ.get("MCP_PORT", "8000"))

    if len(bearer) < 32:
        sys.exit("MCP_BEARER_TOKEN must be set to a random secret of at least 32 characters")
    if not public_host:
        sys.exit("MCP_PUBLIC_HOST must be set to the public hostname of this server")
    return build_app(bearer, public_host, port), port


def __getattr__(name):
    # `uvicorn moodle_mcp.serve_http:app` works: the app is built from the environment on first use.
    if name == "app":
        global app
        app, _ = _app_from_env()
        return app
    raise AttributeError(name)


def main() -> None:
    app, port = _app_from_env()
    # Listen on localhost only; the reverse proxy is the only public entry point.
    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=True)


if __name__ == "__main__":
    main()
