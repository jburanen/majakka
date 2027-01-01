"""The Nginx Proxy Manager REST API: signing in, and what it has: proxy hosts, certificates,
access lists and logs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

PORT = 81
TIMEOUT = 20.0
SHOW_TIMEOUT = 8.0  # while someone waits for a drawer or a panel
REQUEST_TIMEOUT = 600.0  # Let's Encrypt, which may wait for DNS

PROXY_HOSTS = "proxy-hosts"
CERTIFICATES = "certificates"
ACCESS_LISTS = "access-lists"


class ApiError(RuntimeError):
    """The NPM API said no. The message is for the user."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class AuthError(ApiError):
    """Wrong credentials or the token was refused."""


def _said(r: Any) -> str:
    """Why it said no: in the answer, or else what goes with the status."""
    try:
        message = r.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = ""
    text = message if isinstance(message, str) and message else r.reason
    return " ".join(text.split())[:500] or "error"


class Api:
    """The API of one Nginx Proxy Manager instance, over ``HttpsApi``."""

    def __init__(self, http: Any) -> None:
        self._http = http

    async def _ask(self, method: str, path: str, **more: Any) -> Any:
        r = await self._http.request(method, path, **{"timeout": TIMEOUT, **more})
        if r.status == 401:
            raise AuthError("Nginx Proxy Manager refused the request. Sign in again.", 401)
        if not r.ok:
            raise ApiError(f"Nginx Proxy Manager answered: {_said(r)} ({r.status}).", r.status)
        return r

    async def _call(self, method: str, path: str, **more: Any) -> Any:
        r = await self._ask(method, path, **more)
        if not r.text.strip():
            return None
        try:
            return r.json()
        except ValueError as exc:
            raise ApiError("The answer is not JSON.") from exc

    async def authenticate(self, email: str, password: str) -> dict[str, str]:
        """Sign in and return ``{"token": "...", "expires": "ISO datetime"}``."""
        r = await self._http.request(
            "POST",
            "/api/tokens",
            json={"identity": email, "secret": password},
            timeout=TIMEOUT,
        )
        if r.status == 401:
            raise AuthError("Invalid email or password for Nginx Proxy Manager.", 401)
        if not r.ok:
            raise ApiError(f"Cannot authenticate with Nginx Proxy Manager ({r.status}).", r.status)
        try:
            data = r.json()
            if data.get("requires_2fa"):
                raise ApiError(
                    "This account asks for a second factor. Give Majakka an account without one."
                )
            return {"token": str(data["token"]), "expires": str(data["expires"])}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ApiError("The answer is not from the Nginx Proxy Manager API.") from exc

    # ------------------------------------------------------------------ all kinds
    async def _all(self, kind: str, expand: str = "", timeout: float = TIMEOUT) -> list[Any]:
        params = {"expand": expand} if expand else None
        found = await self._call("GET", f"/api/nginx/{kind}", params=params, timeout=timeout)
        return [x for x in found if isinstance(x, dict)] if isinstance(found, list) else []

    async def get(self, kind: str, id: int) -> dict[str, Any]:
        found = await self._call("GET", f"/api/nginx/{kind}/{id}", timeout=SHOW_TIMEOUT)
        if not isinstance(found, dict):
            raise ApiError("The answer is not from the Nginx Proxy Manager API.")
        return found

    async def create(
        self, kind: str, body: Mapping[str, Any], timeout: float = TIMEOUT
    ) -> dict[str, Any]:
        """Returns it as it is then, with its id."""
        made = await self._call("POST", f"/api/nginx/{kind}", json=body, timeout=timeout)
        if not isinstance(made, dict) or not isinstance(made.get("id"), int):
            raise ApiError("Nginx Proxy Manager did not say what it made. Read the host again.")
        return made

    async def update(self, kind: str, id: int, body: Mapping[str, Any]) -> None:
        """Only what is in ``body``. The rest stays as it is."""
        await self._call("PUT", f"/api/nginx/{kind}/{id}", json=body)

    async def delete(self, kind: str, id: int, timeout: float = TIMEOUT) -> None:
        await self._call("DELETE", f"/api/nginx/{kind}/{id}", timeout=timeout)

    # ------------------------------------------------------------------ proxy hosts
    async def proxy_hosts(self) -> list[dict[str, Any]]:
        """All proxy hosts."""
        return await self._all(PROXY_HOSTS)

    async def add_proxy_host(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Add a proxy host, which is on at once. Returns it as it is then."""
        return await self.create(PROXY_HOSTS, spec, timeout=60.0)

    async def enable(self, proxy_host_id: int) -> None:
        """Enable a proxy host."""
        await self._call("POST", f"/api/nginx/proxy-hosts/{proxy_host_id}/enable")

    async def disable(self, proxy_host_id: int) -> None:
        """Disable a proxy host."""
        await self._call("POST", f"/api/nginx/proxy-hosts/{proxy_host_id}/disable")

    async def log(self, proxy_host_id: int, channel: str, lines: int, search: str) -> list[str]:
        """The end of the log of a proxy host. ``channel``: access or error."""
        params: dict[str, str | int] = {
            "type": "host",
            "host_type": "proxy",
            "host_id": proxy_host_id,
            "channel": channel,
            "lines": lines,
        }
        if search:
            params["search"] = search
        found = await self._call("GET", "/api/logs/tail", params=params, timeout=SHOW_TIMEOUT)
        lines_ = found.get("lines") if isinstance(found, dict) else None
        return [str(x) for x in lines_] if isinstance(lines_, list) else []

    # ------------------------------------------------------------------ access lists
    async def access_lists(self, timeout: float = TIMEOUT) -> list[dict[str, Any]]:
        """All access lists, with their users ("items", without passwords) and rules ("clients").
        The API gives one of those at a time."""
        found = await self._all(ACCESS_LISTS, "items", timeout)
        rules = {x.get("id"): x for x in await self._all(ACCESS_LISTS, "clients", timeout)}
        for x in found:
            if "clients" in (other := rules.get(x.get("id"), {})):
                x["clients"] = other["clients"]
        return found

    # ------------------------------------------------------------------ certificates
    async def certificates(self) -> list[dict[str, Any]]:
        """All SSL certificates."""
        return await self._all(CERTIFICATES)

    async def dns_providers(self) -> dict[str, str]:
        """Those that Let's Encrypt can use for a DNS challenge: id -> name."""
        path = "/api/nginx/certificates/dns-providers"
        found = await self._call("GET", path, timeout=SHOW_TIMEOUT)
        rows = [x for x in found if isinstance(x, dict)] if isinstance(found, list) else []
        return {str(x["id"]): str(x.get("name") or x["id"]) for x in rows if x.get("id")}

    async def renew(self, certificate_id: int) -> None:
        path = f"/api/nginx/certificates/{certificate_id}/renew"
        await self._call("POST", path, timeout=REQUEST_TIMEOUT)

    async def validate(self, files: Mapping[str, tuple[str, bytes]]) -> None:
        """Raises ApiError if it does not want these files."""
        await self._call("POST", "/api/nginx/certificates/validate", files=files)

    async def upload(self, certificate_id: int, files: Mapping[str, tuple[str, bytes]]) -> None:
        await self._call("POST", f"/api/nginx/certificates/{certificate_id}/upload", files=files)

    async def download(self, certificate_id: int) -> bytes:
        """A zip file with the certificate and its private key."""
        r = await self._ask("GET", f"/api/nginx/certificates/{certificate_id}/download")
        data: bytes = r.content
        if not data.startswith(b"PK"):
            raise ApiError("Nginx Proxy Manager did not send a zip file.")
        return data
