"""Command-line entry point (``majakka``)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import socket
import sys
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from majakka import __version__
from majakka.config import get_settings


class Server(uvicorn.Server):
    """Ends the live updates of open pages when it stops: it would wait for them forever."""

    app: FastAPI | None = None

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        if self.app is not None:
            self.app.state.runtime.live.close()
        await super().shutdown(sockets)


def make_server(host: str, port: int) -> Server:
    def factory() -> FastAPI:
        from majakka.main import create_app

        server.app = create_app()
        return server.app

    # ForwardedClient does what proxy_headers would, set in the web UI.
    config = uvicorn.Config(factory, factory=True, host=host, port=port, proxy_headers=False)
    server = Server(config)
    return server


def main() -> None:
    parser = argparse.ArgumentParser(prog="majakka")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the web server")
    sub.add_parser("plugins", help="list discovered plugins and load errors")
    author = sub.add_parser(
        "plugin-manifest", help="write the manifest.json of a plugin, and check that it can import"
    )
    author.add_argument("folder", type=Path, help="the package, with an __init__.py")
    author.add_argument(
        "--check", action="store_true", help="only say whether the file is there and up to date"
    )
    args = parser.parse_args()

    if args.cmd == "plugin-manifest":
        sys.exit(_plugin_manifest(args.folder, check=args.check))
    settings = get_settings()
    if args.cmd == "serve":
        server = make_server(settings.host, settings.port)
        with contextlib.suppress(KeyboardInterrupt):
            server.run()
        if not server.started:
            sys.exit(3)  # as uvicorn.run() does
    elif args.cmd == "plugins":
        asyncio.run(_list_plugins())


def _plugin_manifest(folder: Path, *, check: bool) -> int:
    """For authors of plugins: this runs the code of the plugin."""
    from majakka.core.plugin_package import (
        INIT,
        MANIFEST,
        PackageError,
        check_package,
        read_folder,
        write_manifest,
    )
    from majakka.core.plugins import PluginManifest
    from majakka.core.plugins.manager import PluginManager

    folder = folder.resolve()
    if not (folder / INIT).is_file():
        print(f"{folder} has no {INIT}", file=sys.stderr)
        return 2
    cls = PluginManager.load_class(f"majakka_dropin_{folder.name}", folder / INIT)
    manifest = getattr(cls, "manifest", None)
    if not isinstance(manifest, PluginManifest):
        print("PLUGIN is not a plugin with a manifest", file=sys.stderr)
        return 2
    text, path = write_manifest(manifest), folder / MANIFEST
    if not check:
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"Wrote {path}")
    elif not path.is_file() or path.read_text(encoding="utf-8") != text:
        print(f"{path} is not up to date: run this without --check", file=sys.stderr)
        return 1
    try:
        check_package(read_folder(folder), folder.name)
    except PackageError as exc:
        print("Majakka would not import it:", file=sys.stderr)
        for problem in exc.problems:
            print(f"- {problem.text} {problem.fix}".rstrip(), file=sys.stderr)
        return 1
    print(f"{manifest.long_name} {manifest.version} can be imported.")
    return 0


async def _list_plugins() -> None:
    from majakka.core.runtime import Runtime

    rt = Runtime.build(get_settings())
    with contextlib.suppress(SQLAlchemyError, OSError):  # no database yet: as configured
        await rt.plugin_switch.load(save=False)
    await rt.plugins.load_all()
    out = {
        "loaded": {
            pid: {
                "version": p.instance.manifest.version,
                "tier": p.tier,
                "capabilities": sorted(p.capabilities),
                "source": p.source,
            }
            for pid, p in rt.plugins.plugins.items()
        },
        "disabled": sorted(rt.plugins.unwanted()),
        "errors": [e.__dict__ for e in rt.plugins.errors],
    }
    print(json.dumps(out, indent=2, default=str))
    await rt.plugins.unload_all()
    await rt.db.close()


if __name__ == "__main__":
    main()
