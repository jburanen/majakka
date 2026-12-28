"""The API of Nginx UI, with an access token. It tests each file with nginx, reloads nginx, and puts
the old one back if nginx refuses it. A request can be for a node: Nginx UI passes it on."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import quote, urlsplit

from pydantic import BaseModel

from majakka.core.plugins import SocketRefusedError

ISSUE_TIME = 900  # seconds to get a certificate: a new DNS record can take minutes to show
MAX_FILE = 1_000_000  # characters of a file
MAX_LOG_PAGES = 10
# At the start of a line, so that nothing in the request of a visitor looks like it.
_STARTED = re.compile(
    r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d \[notice\] \d+#\d+: "
    r"((?:nginx|openresty|tengine|freenginx|angie)/[\w.-]{1,30})",
    re.ASCII | re.IGNORECASE | re.MULTILINE,
)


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

    async def all_rows(self, path: str) -> list[dict[str, Any]]:
        """Of each page of a list that has several."""
        found: list[dict[str, Any]] = []
        for page in range(1, 101):
            query = {"page": str(page), "page_size": "100"}
            answer = await self.ask("GET", path, query=query)
            rows = answer.get("data") if isinstance(answer, dict) else None
            if rows is not None and not isinstance(rows, list):
                raise ApiError("Nginx UI did not answer with a list. Is its version too old?")
            found += [x for x in rows or [] if isinstance(x, dict)]
            pages = answer.get("pagination") if isinstance(answer, dict) else None
            total = pages.get("total_pages") if isinstance(pages, dict) else None
            if not rows or not isinstance(total, int) or page >= total:
                break
        return found

    # -------------------------------------------------------------- versions
    async def version(self) -> str:
        """Of Nginx UI itself."""
        found = await self.ask("GET", "/upgrade/current")
        said = str(found.get("version") or "") if isinstance(found, dict) else ""
        return said.removeprefix("v")[:40]

    async def nginx_version(self, known: str) -> str:
        """As nginx wrote it in its error log when it last started, such as nginx/1.29.4: no other
        answer of Nginx UI has it. ``known``: what was found before, for when that line is no
        longer in the log."""
        for path in ("", "/var/log/nginx/error.local.log"):  # the second: in its container
            page = 0  # the last one
            for _ in range(2 if known else MAX_LOG_PAGES):
                try:
                    found = await self.ask(
                        "POST", "/nginx_log", {"type": "error", "path": path}, {"page": str(page)}
                    )
                except ApiError:  # not a file, or the access token is only to read
                    break
                text = str(found.get("content") or "") if isinstance(found, dict) else ""
                if started := _STARTED.findall(text):
                    return str(started[-1])
                at = found.get("page") if isinstance(found, dict) else None
                if not isinstance(at, int) or at <= 1:
                    break
                page = at - 1
        return known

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

    # -------------------------------------------------------------- certificates
    async def add_certificate(self, name: str, folder: str, chain: str, key: str) -> int:
        """Its id. ``folder``: in that of nginx, and not there yet."""
        found = await self.ask("GET", "/config_base_path")
        base = str(found.get("base_path") or "").rstrip("/") if isinstance(found, dict) else ""
        if not base:
            raise ApiError("Nginx UI did not say where the folder of nginx is.")
        if await self.there(folder):
            raise ApiError(f"There is a folder {base}/{folder} already. Choose another name.")
        path = f"{base}/{folder}/fullchain.cer"
        try:
            made = await self._put_certificate(
                "/certs", name, path, f"{base}/{folder}/private.key", chain, key
            )
        except ApiError:
            # It keeps the entry, also if it could not write the files.
            for row in await self.all_rows("/certs"):
                if row.get("ssl_certificate_path") == path:
                    await self.ask("DELETE", f"/certs/{row['id']}")
            raise
        if not isinstance(made, dict) or not isinstance(made.get("id"), int):
            raise ApiError("Nginx UI did not say which certificate it added.")
        return int(made["id"])

    async def replace_certificate(
        self, id_: int, name: str, path: str, key_path: str, chain: str, key: str
    ) -> None:
        """The files stay where they are, so sites need no change. nginx only reads them again
        when it is reloaded, which Nginx UI leaves to the caller."""
        await self._put_certificate(f"/certs/{id_}", name, path, key_path, chain, key)
        await self.reload()

    async def _put_certificate(
        self, to: str, name: str, path: str, key_path: str, chain: str, key: str
    ) -> Any:
        body = {"name": name, "ssl_certificate_path": path, "ssl_certificate_key_path": key_path}
        if chain:
            body |= {"ssl_certificate": chain, "ssl_certificate_key": key}
        return await self.ask("POST", to, body)

    async def rename_certificate(self, id_: int, name: str, path: str, key_path: str) -> None:
        await self._put_certificate(f"/certs/{id_}", name, path, key_path, "", "")

    async def reload(self) -> None:
        for wait in (3, 6, 0):
            try:
                await self.ask("POST", "/nginx/reload")
                return
            except ApiError as exc:
                # It just did it, or is busy with something else.
                if exc.status not in (409, 429) or not wait:
                    raise
            await asyncio.sleep(wait)

    async def issue(
        self, site: str, names: list[str], how: str, credential: int = 0
    ) -> tuple[str, str, list[str]]:
        """Get a certificate from Let's Encrypt, which Nginx UI then renews. ``how``: "http01" or
        "dns01", with the id of its access to the DNS. Its files, and what Nginx UI said."""
        order = {
            "server_name": names,
            "challenge_method": how,
            "dns_credential_id": credential,
            "key_type": "",
        }
        lines: list[str] = []
        path = f"{self._base}/domain/{quote(site, safe='')}/cert"
        try:
            async with asyncio.timeout(ISSUE_TIME), self._http.open_socket(path) as socket:
                await socket.send(json.dumps(order))
                async for text in socket:
                    said = json.loads(text)
                    line = _filled(said)
                    if said.get("status") == "success":
                        return said["ssl_certificate"], said["ssl_certificate_key"], lines
                    if said.get("status") == "error":
                        hint = said.get("hint")
                        more = _filled(hint) if isinstance(hint, dict) else ""
                        problem = ". ".join(x.rstrip(".") for x in (line, more) if x)
                        raise ApiError(f"{problem or 'It did not work'}.")
                    lines.append(line)
        except SocketRefusedError as exc:
            # Only the scope for changes opens it, though it is a GET.
            raise ApiError(_problem("POST", exc.status, ""), exc.status) from exc
        except TimeoutError as exc:
            raise ApiError("There was no certificate after 15 minutes.") from exc
        except ConnectionError as exc:
            raise ApiError(str(exc)) from exc
        except (ValueError, KeyError, AttributeError) as exc:
            raise ApiError("Nginx UI answered something else than expected.") from exc
        raise ApiError("Nginx UI stopped before there was a certificate.")

    async def listens(self) -> list[str]:
        """What a new site listens on, for HTTP."""
        try:
            found = await self.ask("GET", "/templates/listen")
        except ApiError as exc:
            if exc.status != 404:  # older versions do not say
                raise
            found = None
        rows = found.get("http") if isinstance(found, dict) else None
        good = [x for x in rows or [] if re.fullmatch(r"[\w.:\[\]]{1,60}", str(x), re.ASCII)]
        return good or ["80", "[::]:80"]

    async def challenge_port(self) -> int:
        """Where Nginx UI answers Let's Encrypt itself, behind nginx."""
        found = await self.ask("GET", "/templates/block/letsencrypt.conf")
        port = re.search(r"proxy_pass http://127\.0\.0\.1:(\d{1,5})", json.dumps(found))
        if port is None:
            raise ApiError("Nginx UI did not say how it answers Let's Encrypt.")
        return int(port[1])

    # -------------------------------------------------------------- sites
    async def add_site(self, name: str, content: str) -> None:
        """Off at first. Refused if there is one with this name."""
        body = {"content": content, "overwrite": False, "post_action": "reload_nginx"}
        await self.ask("POST", f"/sites/{quote(name, safe='')}", body)

    async def delete_site(self, name: str) -> None:
        """One that is off. Nginx UI also forgets the certificates that it got for it."""
        await self.ask("DELETE", f"/sites/{quote(name, safe='')}")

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


def _filled(said: dict[str, Any]) -> str:
    """A text of Nginx UI, such as "Site %{name} saved", with what goes in it."""
    args = said.get("args") or said.get("params")
    args = args if isinstance(args, dict) else {}
    text = re.sub(
        r"%\{(\w+)\}", lambda m: str(args.get(m[1], m[0])), str(said.get("message") or "")
    )
    return " ".join(text.split())[:1000]


def _problem(method: str, status: int, said: str) -> str:
    said = " ".join(said.split())[:600]
    if status == 403 and method != "GET":  # it says no more than that
        return "Nginx UI refused this change: the access token needs the scope api:write."
    if status == 401 or (status == 403 and "authorization failed" in said.lower()):
        return "Nginx UI does not accept the access token: it may have ended or been revoked."
    return f"Nginx UI answered {status}{f': {said}' if said else '.'}"
