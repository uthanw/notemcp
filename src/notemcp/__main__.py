"""Entry points: `notemcp` (stdio, default) and `notemcp-http` (streamable HTTP)."""

import argparse


def main() -> None:
    parser = argparse.ArgumentParser(prog="notemcp", description="standalone notes MCP server")
    parser.add_argument(
        "--http",
        action="store_true",
        help="run streamable-HTTP transport at /mcp instead of stdio",
    )
    parser.add_argument("--host", default=None, help="http bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="http bind port (default 8930)")
    args = parser.parse_args()

    import asyncio

    if args.http:
        import os

        if args.host:
            os.environ["NOTEMCP_HTTP_HOST"] = args.host
        if args.port:
            os.environ["NOTEMCP_HTTP_PORT"] = str(args.port)
        from .http_app import run_http

        asyncio.run(run_http())
    else:
        from .server import run_stdio

        asyncio.run(run_stdio())


if __name__ == "__main__":
    main()
