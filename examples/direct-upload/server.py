"""A small server that takes files straight from the browser, for the example plugin next to it.

    python server.py --token CHANGEME-long-and-random --majakka https://majakka.example.lan

It shows what a server needs for direct uploads, with Python's standard library only. It is not made
for real use: it has no HTTPS of its own, so put it behind a reverse proxy that has.
"""

from __future__ import annotations

import argparse
import hmac
import json
import secrets
import shutil
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

CHUNK = 1024 * 1024
TICKET_LASTS = 300  # seconds until the upload has to begin


@dataclass
class Upload:
    name: str  # what the user calls it: never a path on this server
    size: int
    ticket: str | None  # None: it was used
    until: float
    complete: bool = False


class UploadServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], folder: Path, token: str, majakka: str) -> None:
        super().__init__(address, Handler)
        self.folder = folder
        self.token = token  # of the plugin: it never goes to a browser
        self.majakka = majakka  # the origin of the pages that may send files
        self.uploads: dict[str, Upload] = {}
        self.lock = threading.Lock()

    def received(self, size: int) -> None:
        """After each part of a file: for tests."""


class Handler(BaseHTTPRequestHandler):
    server: UploadServer
    timeout = 60  # seconds without any data

    # ------------------------------------------------------------ from the browser
    def do_OPTIONS(self) -> None:
        """The browser asks first whether a page of Majakka may send a PUT with these headers."""
        self.answer(204)

    def do_PUT(self) -> None:
        upload_id = self.path.removeprefix("/upload/")
        size = self.headers.get("Content-Length", "")
        with self.server.lock:
            upload = self.server.uploads.get(upload_id)
            ticket = upload.ticket if upload else None
            given = self.headers.get("Authorization", "")
            if (
                upload is None
                or ticket is None
                or time.monotonic() > upload.until
                or not hmac.compare_digest(given.encode(), f"Ticket {ticket}".encode())
            ):
                return self.answer(403)
            if size != str(upload.size):
                return self.answer(400)
            upload.ticket = None  # for one use
        if shutil.disk_usage(self.server.folder).free < upload.size:
            return self.answer(507)
        part = self.server.folder / f"{upload_id}.part"
        left = upload.size
        try:
            with part.open("wb") as file:
                while left:
                    data = self.rfile.read(min(left, CHUNK))
                    if not data:  # the browser went away
                        break
                    file.write(data)
                    left -= len(data)
                    self.server.received(upload.size - left)
        except OSError:
            self.close_connection = True
        if left:
            part.unlink(missing_ok=True)
            return None
        part.replace(self.server.folder / upload_id)
        upload.complete = True
        return self.answer(201)

    # ------------------------------------------------------------ from the plugin
    def do_POST(self) -> None:
        """Make a ticket for one file."""
        if not self.is_plugin():
            return self.answer(401)
        given = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        upload_id, ticket = secrets.token_urlsafe(16), secrets.token_urlsafe(32)
        until = time.monotonic() + TICKET_LASTS
        with self.server.lock:
            upload = Upload(str(given["name"]), int(given["size"]), ticket, until)
            self.server.uploads[upload_id] = upload
        return self.answer(201, {"id": upload_id, "ticket": ticket})

    def do_GET(self) -> None:
        if not self.is_plugin():
            return self.answer(401)
        upload = self.server.uploads.get(self.path.removeprefix("/files/"))
        if upload is None:
            return self.answer(404)
        return self.answer(200, {"name": upload.name, "complete": upload.complete})

    def do_DELETE(self) -> None:
        if not self.is_plugin():
            return self.answer(401)
        upload_id = self.path.removeprefix("/files/")
        with self.server.lock:
            upload = self.server.uploads.pop(upload_id, None)
        if upload is None:
            return self.answer(404)
        (self.server.folder / upload_id).unlink(missing_ok=True)
        return self.answer(204)

    def is_plugin(self) -> bool:
        given = self.headers.get("Authorization", "")
        return hmac.compare_digest(given.encode(), f"Bearer {self.server.token}".encode())

    def answer(self, status: int, body: dict[str, Any] | None = None) -> None:
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        # On errors too: without them, the browser cannot tell the user what the status was.
        self.send_header("Access-Control-Allow-Origin", self.server.majakka)
        self.send_header("Access-Control-Allow-Methods", "PUT")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        """Only the method and path of each request are logged by default: never the headers."""
        super().log_message(format, *args)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", required=True, help="the same as in the settings of the plugin")
    parser.add_argument("--majakka", required=True, help="the origin that users open Majakka at")
    parser.add_argument("--folder", type=Path, default=Path("uploads"))
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    with UploadServer((args.bind, args.port), args.folder, args.token, args.majakka) as server:
        server.serve_forever()
