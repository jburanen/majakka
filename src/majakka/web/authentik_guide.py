"""Guided Authentik setup, shared by the first-run wizard and the settings pages.

  1. Ask only for what the blueprint needs: Majakka's address, the Authentik
     host and the groups. Save the login method, still disabled.
  2. Offer the blueprint, with import steps.
  3. Connect: read Authentik's metadata (SAML) or take the client secret
     (OIDC), check that Authentik answers, and only then enable the method.

Everything else keeps the Authentik preset's values; the full form
(:mod:`majakka.web.provider_forms`) is the "advanced" way to change them.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from majakka.core.auth.models import RoleMapping
from majakka.core.auth.providers import SPECS, ProviderType, authentik
from majakka.core.auth.providers import oidc as oidc_provider
from majakka.core.auth.providers import saml as saml_provider
from majakka.core.auth.service import AuthError
from majakka.core.db import AuthProviderRecord
from majakka.web import render
from majakka.web.forms import lines
from majakka.web.provider_forms import Mode, public_url_field, submitted_public_url
from majakka.web.security import flash, verify_csrf

PRESET = "authentik"


def _urls(mode: Mode, type_: str, provider_id: int | None = None) -> dict[str, str]:
    if mode == "setup":
        return {
            "form": "/setup/authentik",
            "connect": "/setup/authentik/connect",
            "blueprint": "/setup/authentik-blueprint",
            "back": f"/setup/method?type={type_}",
            "done": "/setup/finish",
            "advanced": f"/setup/provider?type={type_}&preset={PRESET}&advanced=1",
        }
    record = f"/settings/auth/providers/{provider_id}"
    return {
        "form": "/settings/auth/authentik",
        "connect": f"{record}/connect",
        "blueprint": f"{record}/authentik-blueprint",
        "back": f"/settings/auth/add?type={type_}",
        "done": "/settings/auth",
        "advanced": record
        if provider_id
        else f"/settings/auth/providers/new?type={type_}&preset={PRESET}&advanced=1",
    }


def _type(value: str) -> ProviderType:
    try:
        ptype = ProviderType(value)
    except ValueError as exc:
        raise HTTPException(404, "unknown login method type") from exc
    if not authentik.supports(ptype, PRESET):
        raise HTTPException(404, "no guided setup for this login method type")
    return ptype


async def _unfinished(rt: Any, ptype: ProviderType) -> AuthProviderRecord | None:
    """A guided login method still waiting for its connect step: going back and
    submitting again updates it instead of leaving a duplicate."""
    for rec in await rt.auth.list_providers():
        if rec.type == ptype and authentik.unfinished(rec):
            return rec  # type: ignore[no-any-return]
    return None


async def guide_form(
    request: Request,
    *,
    mode: Mode,
    type_: str,
    values: dict[str, str] | None = None,
    errors: list[str] | None = None,
    status_code: int = 200,
) -> Response:
    rt = request.app.state.runtime
    ptype = _type(type_)
    spec = SPECS[ptype]
    if not spec.available:
        errors = [spec.unavailable_reason]
    rec = await _unfinished(rt, ptype)
    if values is None:
        mapping = RoleMapping.model_validate(rec.role_mapping) if rec else RoleMapping()
        values = {
            "authentik_host": str(rec.config.get("authentik_host", "")) if rec else "",
            "read_only_groups": "\n".join(mapping.read_only_groups),
            "operator_groups": "\n".join(mapping.operator_groups),
            "administrator_groups": "\n".join(mapping.administrator_groups),
        }
    return await render(
        request,
        "auth/authentik_form.html",
        status_code=status_code,
        mode=mode,
        type=ptype.value,
        urls=_urls(mode, ptype.value),
        public_url=public_url_field(rt, values.get("public_url"), new=rec is None),
        values=values,
        errors=errors or [],
    )


async def guide_submit(request: Request, *, mode: Mode) -> Response:
    await verify_csrf(request)
    rt = request.app.state.runtime
    form = await request.form()
    ptype = _type(str(form.get("type", "")))
    spec = SPECS[ptype]
    values = {
        k: str(form.get(k, ""))
        for k in (
            "public_url",
            "authentik_host",
            "read_only_groups",
            "operator_groups",
            "administrator_groups",
        )
    }

    async def again(*errors: str) -> Response:
        return await guide_form(
            request,
            mode=mode,
            type_=ptype.value,
            values=values,
            errors=list(errors),
            status_code=400,
        )

    if not spec.available:
        return await again(spec.unavailable_reason)
    rec = await _unfinished(rt, ptype)
    try:
        public_url = submitted_public_url(request, form)
        if ptype is ProviderType.SAML and not public_url.startswith("https://"):
            raise AuthError(
                "Majakka's address: SAML sign-in needs https. Enter the https address your "
                "reverse proxy serves, or go back and choose OIDC."
            )
        config = authentik.apply_host(
            ptype,
            PRESET,
            {
                **spec.preset(PRESET).values,
                **(rec.config if rec else {}),
                "authentik_host": values["authentik_host"],
            },
        )
        for other in await rt.auth.list_providers():
            if (
                other.type == ptype
                and other.preset == PRESET
                and (rec is None or other.id != rec.id)
                and authentik.same_host(other, values["authentik_host"])
            ):
                # Both would use the same application slug in Authentik.
                raise AuthError(
                    f"This Authentik is already set up as {other.name!r}. "
                    "Edit or delete that login method instead."
                )
        saved = await rt.auth.save_provider(
            rec.id if rec else None,
            type_=ptype,
            name=rec.name if rec else "Authentik",
            preset=PRESET,
            enabled=False,
            config=config,
            new_secrets={},
            mapping=RoleMapping(
                read_only_groups=lines(values["read_only_groups"]),
                operator_groups=lines(values["operator_groups"]),
                administrator_groups=lines(values["administrator_groups"]),
            ),
        )
    except ValueError as exc:  # AuthError included
        return await again(str(exc))
    await rt.auth.set_public_url(public_url)
    if mode == "setup":
        request.session["setup_provider"] = saved.id
    return RedirectResponse(_urls(mode, ptype.value, saved.id)["connect"], 303)


async def connect_page(
    request: Request,
    record: AuthProviderRecord,
    *,
    mode: Mode,
    error: str = "",
    status_code: int = 200,
) -> Response:
    rt = request.app.state.runtime
    if not authentik.supports(record.type, record.preset):
        raise HTTPException(404, "no guided setup for this login method")
    cfg = rt.auth.config(record)
    try:
        admin_url = authentik.admin_url(cfg.authentik_host)
    except ValueError:  # saved before the host field existed
        admin_url = ""
    return await render(
        request,
        "auth/authentik_connect.html",
        status_code=status_code,
        mode=mode,
        record=record,
        urls=_urls(mode, record.type, record.id),
        unfinished=authentik.unfinished(record),
        base_url=rt.auth.base_url,
        admin_url=admin_url,
        docs_url=authentik.DOCS_URL,
        secret_set=bool(record.config.get("client_secret")),
        error=error,
    )


async def connect_submit(request: Request, record: AuthProviderRecord, *, mode: Mode) -> Response:
    await verify_csrf(request)
    rt = request.app.state.runtime
    if not authentik.supports(record.type, record.preset):
        raise HTTPException(404, "no guided setup for this login method")
    form = await request.form()
    cfg = rt.auth.config(record)
    secrets: dict[str, str] = {}

    async def failed(message: str) -> Response:
        return await connect_page(request, record, mode=mode, error=message, status_code=400)

    if record.type == ProviderType.OIDC:
        secrets["client_secret"] = str(form.get("client_secret", "")).strip()
        if not secrets["client_secret"] and not record.config.get("client_secret"):
            return await failed("Paste the client secret from Authentik.")
    try:
        if record.type == ProviderType.OIDC:
            await oidc_provider.check_discovery(cfg)
        else:
            cfg = await asyncio.to_thread(saml_provider.fill_from_metadata, cfg)
            if not (cfg.idp_entity_id and cfg.idp_sso_url and cfg.idp_x509_cert):
                raise ValueError("the metadata is incomplete")
    except Exception as exc:  # noqa: BLE001 - shown to the admin
        url = cfg.discovery_url if record.type == ProviderType.OIDC else cfg.idp_metadata_url
        return await failed(
            f"Majakka could not read {url} ({exc}). Check that the blueprint import succeeded, "
            "and that the Majakka container can reach Authentik and trusts its certificate."
        )
    try:
        await rt.auth.save_provider(
            record.id,
            type_=ProviderType(record.type),
            name=record.name,
            preset=record.preset,
            enabled=True,
            config=cfg.model_dump(),
            new_secrets=secrets,
            mapping=rt.auth.mapping(record),
        )
    except AuthError as exc:
        return await failed(str(exc))
    flash(
        request,
        f"{record.name} is connected, and the sign-in page now offers it. Try it in a private "
        "window before you sign out here.",
        "success",
    )
    return RedirectResponse(_urls(mode, record.type, record.id)["done"], 303)
