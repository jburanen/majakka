"""The API of Nginx UI, with an access token. It tests each file with nginx, reloads nginx, and puts
the old one back if nginx refuses it. A request can be for a node: Nginx UI passes it on."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, urlsplit

from pydantic import BaseModel

MAX_FILE = 1_000_000  # characters of a file


class ApiError(RuntimeError):
    """The message is for the user."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class Address(BaseModel):
    host: str
    port: int
    prefix: str = ""
    tls: bool = True


def parse_url(url: str) -> Address:
    """Raises ApiError."""
    try:
        found = urlsplit(url.strip())
        port = found.port
    except ValueError as exc:
        raise ApiError("The address of Nginx UI is not valid.") from exc
    if found.scheme not in ("http", "https") or not found.hostname:
        raise ApiError("The address of Nginx UI starts with https:// or http://.")
    if found.username or found.password or found.query or found.fragment:
        raise ApiError("The address of Nginx UI is only a name, a port and a path.")
    if not re.fullmatch(r"[\w./-]*", found.path, re.ASCII):
        raise ApiError("The path in the address of Nginx UI is not valid.")
    tls = found.scheme == "https"
    prefix = found.path.rstrip("/").removesuffix("/api")
    return Address(host=found.hostname, port=port or (443 if tls else 80), prefix=prefix, tls=tls)


class File(BaseModel):
    content: str
    sync_node_ids: list[int] | None = None
    sync_overwrite: bool = False


class Api:
    """For Nginx UI itself, or for one of its nodes."""

    def __init__(self, http: Any, prefix: str) -> None:
        self._http, self._base = http, prefix + "/api"

    async def ask(
        self, method: str, path: str, body: Any = None, query: dict[str, str] | None = None
    ) -> Any:
        """Raises ApiError."""
        try:
            r = await self._http.request(
                method, self._base + path, params=query, json=body, timeout=60
            )
        except ConnectionError as exc:
            raise ApiError(str(exc)) from exc
        try:
            found = json.loads(r.text) if r.text else None
        except ValueError:
            found = None
        if not 200 <= r.status < 300:
            said = str(found.get("message") or "") if isinstance(found, dict) else ""
            raise ApiError(_problem(method, r.status, said), r.status)
        if found is None and r.text:
            raise ApiError("What answers there is not the API of Nginx UI.")
        return found

    async def rows(self, path: str, query: dict[str, str] | None = None) -> list[dict[str, Any]]:
        found = await self.ask("GET", path, query=query)
        data = found.get("data") if isinstance(found, dict) else None
        if data is None and isinstance(found, dict) and "data" in found:
            return []
        if not isinstance(data, list):
            raise ApiError("Nginx UI did not answer with a list. Is its version too old?")
        return [x for x in data if isinstance(x, dict)]

    # -------------------------------------------------------------- files
    async def read(self, path: str) -> File | None:
        """None if it is not there. ``path``: in the folder of nginx, or a full one."""
        try:
            found = await self.ask("GET", "/config", query={"path": path})
        except ApiError as exc:
            # It answers "Server Error" for one that is not there, as for anything else.
            if exc.status in (404, 500) and not await self.there(path):
                return None
            raise
        content = str(found.get("content") or "") if isinstance(found, dict) else ""
        if len(content) > MAX_FILE:
            raise ApiError(f"{path} is too large.")
        return File(
            content=content,
            sync_node_ids=found.get("sync_node_ids"),
            sync_overwrite=bool(found.get("sync_overwrite")),
        )

    async def there(self, path: str) -> bool:
        """Whether a file or folder is there, by the lists of the folders above it."""
        folder = "/"
        for name in (await self.inside(path)).split("/"):
            listed = await self.rows("/configs", {"dir": folder})
            if all(str(x.get("name")) != name for x in listed):
                return False
            folder = f"{folder.rstrip('/')}/{name}"
        return True

    async def inside(self, path: str) -> str:
        """The path in the folder of nginx."""
        if not path.startswith("/"):
            return path
        found = await self.ask("GET", "/config_base_path")
        base = str(found.get("base_path") or "").rstrip("/") if isinstance(found, dict) else ""
        if not base or not path.startswith(f"{base}/"):
            where = f", {base}" if base else ""
            raise ApiError(f"{path} is not in the folder of nginx{where}.")
        return path.removeprefix(f"{base}/")

    async def write(self, path: str, content: str, old: File | None) -> None:
        """``old``: what read() gave. Nginx UI keeps to which nodes it copies a file."""
        if old:
            body = {
                "path": path,
                "content": content,
                "sync_node_ids": old.sync_node_ids or [],
                "sync_overwrite": old.sync_overwrite,
            }
            await self.ask("POST", "/config", body)
            return
        folder, _, name = (await self.inside(path)).rpartition("/")
        body = {"base_dir": folder, "name": name, "content": content}
        # Without overwrite: it is refused if someone made it meanwhile.
        await self.ask("POST", "/configs", body | {"overwrite": False, "sync_node_ids": []})

    # -------------------------------------------------------------- sites
    async def site(self, name: str) -> dict[str, Any]:
        found = await self.ask("GET", f"/sites/{quote(name, safe='')}")
        if not isinstance(found, dict) or not isinstance(found.get("config"), str):
            raise ApiError(f"Nginx UI did not answer with the site {name}.")
        return found

    async def save_site(self, name: str, site: dict[str, Any], content: str) -> None:
        """It clears what is left out, so all that it has for the site goes back unchanged."""
        body: dict[str, Any] = {
            "content": content,
            "overwrite": True,
            "post_action": "reload_nginx",
            "namespace_id": site.get("namespace_id") or 0,
            "sync_node_ids": site.get("sync_node_ids") or [],
            "description": site.get("description") or "",
            "dns_domain_id": site.get("dns_domain_id"),
        }
        if site.get("dns_records") is not None:
            body["dns_records"] = site["dns_records"]
        elif site.get("dns_record_id"):
            for key in ("dns_record_id", "dns_record_name", "dns_record_type"):
                body[key] = site.get(key)
        await self.ask("POST", f"/sites/{quote(name, safe='')}", body)

    async def turn(self, name: str, on: bool) -> None:
        await self.ask("POST", f"/sites/{quote(name, safe='')}/{'enable' if on else 'disable'}")

    async def maintain(self, name: str) -> None:
        """Nginx UI answers visitors with its maintenance page. enable and disable end it."""
        await self.ask("POST", f"/sites/{quote(name, safe='')}/maintenance", {})


def _problem(method: str, status: int, said: str) -> str:
    said = " ".join(said.split())[:600]
    if status == 403 and method != "GET":  # it says no more than that
        return "Nginx UI refused this change: the access token needs the scope api:write."
    if status == 401 or (status == 403 and "authorization failed" in said.lower()):
        return "Nginx UI does not accept the access token: it may have ended or been revoked."
    return f"Nginx UI answered {status}{f': {said}' if said else '.'}"
