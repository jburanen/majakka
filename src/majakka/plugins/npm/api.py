"""The Nginx Proxy Manager REST API: authentication, proxy hosts and SSL certificates."""

from __future__ import annotations

from typing import Any

PORT = 81
TIMEOUT = 20.0


class ApiError(RuntimeError):
    """The NPM API said no. The message is for the user."""


class AuthError(ApiError):
    """Wrong credentials or the token was refused."""


class Api:
    """The API of one Nginx Proxy Manager instance, over ``HttpsApi``."""

    def __init__(self, http: Any) -> None:
        self._http = http

    async def _call(self, method: str, path: str, **more: Any) -> Any:
        r = await self._http.request(method, path, **more)
        if r.status == 401:
            raise AuthError("Nginx Proxy Manager refused the request. Sign in again.")
        if not r.ok:
            reason = " ".join(r.reason.split())[:300]
            raise ApiError(f"Nginx Proxy Manager answered: {reason or 'error'} ({r.status}).")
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
            raise AuthError("Invalid email or password for Nginx Proxy Manager.")
        if not r.ok:
            raise ApiError(f"Cannot authenticate with Nginx Proxy Manager ({r.status}).")
        try:
            data = r.json()
            return {"token": str(data["token"]), "expires": str(data["expires"])}
        except (ValueError, KeyError, TypeError) as exc:
            raise ApiError("The answer is not from the Nginx Proxy Manager API.") from exc

    async def proxy_hosts(self) -> list[dict[str, Any]]:
        """All proxy hosts."""
        result = await self._call("GET", "/api/nginx/proxy-hosts", timeout=TIMEOUT)
        return result if isinstance(result, list) else []

    async def certificates(self) -> list[dict[str, Any]]:
        """All SSL certificates."""
        result = await self._call("GET", "/api/nginx/certificates", timeout=TIMEOUT)
        return result if isinstance(result, list) else []

    async def access_lists(self) -> list[dict[str, Any]]:
        """All access lists."""
        result = await self._call("GET", "/api/nginx/access-lists", timeout=TIMEOUT)
        return result if isinstance(result, list) else []

    async def add_proxy_host(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Add a proxy host, which is on at once. Returns it as it is then."""
        result = await self._call("POST", "/api/nginx/proxy-hosts", json=spec, timeout=60.0)
        return result if isinstance(result, dict) else {}

    async def enable(self, proxy_host_id: int) -> None:
        """Enable a proxy host."""
        await self._call("POST", f"/api/nginx/proxy-hosts/{proxy_host_id}/enable", timeout=TIMEOUT)

    async def disable(self, proxy_host_id: int) -> None:
        """Disable a proxy host."""
        await self._call("POST", f"/api/nginx/proxy-hosts/{proxy_host_id}/disable", timeout=TIMEOUT)
