"""Settings → Syslog: where the audit log and the activity log are sent as well."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.syslog import (
    DEFAULT_PORTS,
    FACILITIES,
    PROTOCOLS,
    SyslogExport,
    SyslogSettings,
    check,
)
from majakka.core.transport.certificate import fetch_certificate
from majakka.core.transport.syslog import SyslogProtocol
from majakka.web import render
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Admin = Annotated[Principal, Depends(require_page(Role.ADMINISTRATOR))]
PAGE = "/settings/syslog"


def _service(request: Request) -> SyslogExport:
    return request.app.state.runtime.syslog  # type: ignore[no-any-return]


async def _page(request: Request, values: dict[str, Any], error: str = "") -> Response:
    return await render(
        request,
        "settings/syslog.html",
        status_code=400 if error else 200,
        errors=[error] if error else [],
        values=values,
        protocols=PROTOCOLS,
        ports=DEFAULT_PORTS,
        facilities=FACILITIES,
        saved=_service(request).settings,
        status=_service(request).status,
    )


async def _given(request: Request) -> tuple[dict[str, Any], SyslogSettings | None]:
    """What the form shows again, and the settings in it: None if the protocol or a number is
    not one."""
    form = await request.form()
    values: dict[str, Any] = {
        name: str(form.get(name, "")).strip()
        for name in ("host", "port", "protocol", "facility", "certificate")
    }
    values |= {name: name in form for name in ("enabled", "audit", "activity", "exceptions")}
    try:
        protocol = SyslogProtocol(values["protocol"])
        # Without a port: the usual one.
        port = int(values["port"]) if values["port"] else DEFAULT_PORTS[protocol]
        settings = SyslogSettings(
            **{**values, "protocol": protocol, "port": port, "facility": int(values["facility"])}
        )
    except ValueError:
        return values, None
    return values, settings


@router.get(PAGE, response_class=HTMLResponse)
async def syslog(request: Request, _: Admin) -> Response:
    return await _page(request, asdict(_service(request).settings))


@router.post(PAGE)
async def save_syslog(request: Request, _: Admin) -> Response:
    await verify_csrf(request)
    values, settings = await _given(request)
    if settings is None:
        return await _page(request, values, "Choose a protocol and facility, and enter a port.")
    try:
        await _service(request).save(settings)
    except ValueError as exc:
        return await _page(request, values, str(exc))
    flash(request, "Settings saved.", "success")
    return RedirectResponse(PAGE, 303)


@router.post(PAGE + "/test")
async def test_syslog(request: Request, _: Admin) -> Response:
    await verify_csrf(request)
    service = _service(request)
    try:
        await service.test()
    except (ConnectionError, ValueError) as exc:
        flash(request, str(exc), "error")
    else:
        sure = service.settings.protocol is not SyslogProtocol.UDP
        more = "" if sure else " UDP does not tell whether it arrived."
        flash(request, f"Test message sent: look for it on the server.{more}", "success")
    return RedirectResponse(PAGE, 303)


@router.post(PAGE + "/certificate/{field}")
async def fetch_syslog_certificate(request: Request, field: str, _: Admin) -> dict[str, Any]:
    """The certificate that the server in the form shows now, as for the settings of plugins."""
    await verify_csrf(request)
    if field != "certificate":
        raise HTTPException(404, "no such setting")
    values, settings = await _given(request)
    if settings is None:
        return {"ok": False, "message": "Enter the port of the syslog server first."}
    if settings.protocol is not SyslogProtocol.TLS:
        return {"ok": False, "message": "Only a server with TLS has a certificate."}
    try:
        # What is in the field now may be the reason to fetch another one.
        server = check(SyslogSettings(enabled=True, host=settings.host, port=settings.port))
        found = await fetch_certificate(server.host, server.port)
    except (ConnectionError, ValueError) as exc:
        return {"ok": False, "message": str(exc)}
    same = "".join(values["certificate"].split()) == "".join(found.pem.split())
    return {"ok": True, "same": same, **asdict(found)}
