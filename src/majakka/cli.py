"""Command-line entry point (``majakka``)."""

from __future__ import annotations

import argparse
import asyncio
import json

import uvicorn

from majakka import __version__
from majakka.config import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(prog="majakka")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the web server")
    sub.add_parser("plugins", help="list discovered plugins and load errors")
    args = parser.parse_args()

    settings = get_settings()
    if args.cmd == "serve":
        uvicorn.run(
            "majakka.main:create_app",
            factory=True,
            host=settings.host,
            port=settings.port,
            proxy_headers=False,  # ForwardedClient does this, set in the web UI
        )
    elif args.cmd == "plugins":
        asyncio.run(_list_plugins())


async def _list_plugins() -> None:
    from majakka.core.runtime import Runtime

    rt = Runtime.build(get_settings())
    await rt.plugins.load_all()
    out = {
        "loaded": {
            pid: {
                "version": p.instance.manifest.version,
                "tier": p.instance.manifest.tier,
                "capabilities": sorted(p.capabilities),
                "source": p.source,
            }
            for pid, p in rt.plugins.plugins.items()
        },
        "errors": [e.__dict__ for e in rt.plugins.errors],
    }
    print(json.dumps(out, indent=2, default=str))
    await rt.plugins.unload_all()


if __name__ == "__main__":
    main()
