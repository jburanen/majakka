"""The login-method form, shared by the first-run wizard and the settings pages."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import ValidationError
from starlette.datastructures import FormData

from majakka.core.auth.models import Role, RoleMapping
from majakka.core.auth.providers import SPECS, ProviderType, authentik
from majakka.core.auth.providers import saml as saml_provider
from majakka.core.auth.providers.ldap import LdapConfig, TestReport
from majakka.core.auth.providers.ldap_discovery import DiscoveryReport
from majakka.core.auth.service import AuthError
from majakka.core.auth.urls import parse_origin
from majakka.core.db import AuthProviderRecord
from majakka.core.secrets import check_reference
from majakka.web import render
from majakka.web.forms import error_messages, fields_for, lines, parse_form
from majakka.web.security import flash, verify_csrf

Mode = Literal["setup", "settings"]


def _urls(mode: Mode, provider_id: int | None) -> dict[str, str]:
    if mode == "setup":
        return {"action": "/setup/provider", "cancel": "/setup/method", "done": "/setup/finish"}
    target = (
        f"/settings/auth/providers/{provider_id}" if provider_id else "/settings/auth/providers/new"
    )
    return {"action": target, "cancel": "/settings/auth", "done": "/settings/auth"}


async def choose_method(request: Request, *, mode: Mode, type_: str | None) -> Response:
    """First how people sign in (LDAP, OIDC, SAML), then with which provider."""
    spec = None
    if type_ is not None:
        try:
            spec = SPECS[ProviderType(type_)]
        except ValueError as exc:
            raise HTTPException(404, "unknown login method type") from exc
        if not spec.available:
            spec = None  # the first page says why
    if mode == "setup":
        urls = {
            "choose": "/setup/method",
            "guided": "/setup/authentik",
            "manual": "/setup/provider",
        }
    else:
        urls = {
            "choose": "/settings/auth/add",
            "guided": "/settings/auth/authentik",
            "manual": "/settings/auth/providers/new",
        }
    return await render(
        request, "auth/choose.html", mode=mode, specs=list(SPECS.values()), spec=spec, urls=urls
    )


def public_url_field(rt: Any, value: str | None = None, *, new: bool) -> dict[str, Any]:
    """The "Majakka's address" input. With nothing reliable saved or configured,
    majakka.js fills in the address the admin has open."""
    known = not new or rt.auth.public_url or rt.auth.base_url.startswith("https://")
    return {
        "value": rt.auth.base_url if value is None else value,
        "use_browser": value is None and not known,
    }


def submitted_public_url(request: Request, form: FormData) -> str:
    """Majakka's address from the form. Raises AuthError."""
    origin = parse_origin(str(form.get("public_url", "")))
    if origin is None:
        raise AuthError(
            "Majakka's address: enter the address people open in their browser, without a path, "
            "such as https://majakka.example.lan"
        )
    # The browser knows the real scheme, even behind a proxy.
    seen = parse_origin(request.headers.get("origin", ""))
    if seen and seen != origin and seen.partition("://")[2] == origin.partition("://")[2]:
        raise AuthError(f"Majakka's address: you have it open at {seen}, not {origin}.")
    return origin


def endpoints(base_url: str, type_: ProviderType, provider_id: int | None) -> dict[str, str]:
    if provider_id is None:
        return {}
    base = base_url.rstrip("/")
    if type_ is ProviderType.OIDC:
        return {"Redirect URI": f"{base}/auth/oidc/{provider_id}/callback"}
    if type_ is ProviderType.SAML:
        urls = saml_provider.sp_urls(base, provider_id)
        return {
            "SP entity ID / metadata URL": urls["metadata"],
            "Assertion consumer service (ACS) URL": urls["acs"],
        }
    return {}


def blueprint_info(
    rt: Any, record: AuthProviderRecord | None, url: str, *, setup: bool = False
) -> dict[str, Any] | None:
    """What the Authentik blueprint box needs, or None when it does not apply."""
    if record is None or not authentik.supports(record.type, record.preset):
        return None
    cfg = rt.auth.config(record)
    try:
        admin = authentik.admin_url(cfg.authentik_host)
    except ValueError:  # saved before the host field existed
        admin = ""
    return {
        "url": url,
        "type": record.type,
        "setup": setup,
        "admin_url": admin,
        "docs_url": authentik.DOCS_URL,
        "idp_url": cfg.discovery_url if record.type == ProviderType.OIDC else cfg.idp_metadata_url,
        # SAML: the IdP fields fill in once Authentik serves the metadata.
        "metadata_pending": record.type == ProviderType.SAML and not cfg.idp_entity_id,
    }


def blueprint_response(rt: Any, record: AuthProviderRecord) -> Response:
    """The Authentik blueprint for a saved OIDC or SAML login method, as a download."""
    if not authentik.supports(record.type, record.preset):
        raise HTTPException(404, "no Authentik blueprint for this login method")
    base = rt.auth.base_url
    if record.type == ProviderType.OIDC:
        body = authentik.oidc_blueprint(rt.auth.config(record), base, record.id)
    else:
        body = authentik.saml_blueprint(base, record.id)
    name = authentik.filename(record.type, record.id)
    return Response(
        body,
        media_type="application/yaml",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


async def provider_form(
    request: Request,
    *,
    mode: Mode,
    record: AuthProviderRecord | None = None,
    type_: str | None = None,
    preset_id: str | None = None,
    values: dict[str, Any] | None = None,
    name: str | None = None,
    enabled: bool = True,
    mapping: RoleMapping | None = None,
    errors: list[str] | None = None,
    public_url: str | None = None,
    report: TestReport | None = None,
    report_role: str | None = None,
    discovery: DiscoveryReport | None = None,
    discover_target: str = "",
    test_username: str = "",
    advanced: bool = True,
    status_code: int = 200,
) -> Response:
    rt = request.app.state.runtime
    try:
        ptype = ProviderType(record.type if record else type_ or "")
    except ValueError as exc:
        raise HTTPException(404, "unknown login method type") from exc
    spec = SPECS[ptype]
    preset = spec.preset(preset_id or (record.preset if record else None))
    guided = record is None and not advanced and preset.assist == "discovery"
    if values is None:
        values = dict(record.config) if record else dict(preset.values)
    if mapping is None:
        mapping = RoleMapping.model_validate(record.role_mapping) if record else RoleMapping()
    return await render(
        request,
        "auth/ldap_guide.html" if guided else "auth/provider_form.html",
        status_code=status_code,
        mode=mode,
        urls=_urls(mode, record.id if record else None),
        spec=spec,
        preset=preset,
        record=record,
        name=name if name is not None else (record.name if record else preset.label),
        enabled=enabled if record is None else (record.enabled if name is None else enabled),
        values=values,
        test_username=test_username,
        fields=fields_for(spec.config_model, values, preset.id),
        mapping=mapping,
        endpoints=endpoints(rt.auth.base_url, ptype, record.id if record else None),
        blueprint=blueprint_info(
            rt,
            record,
            f"/settings/auth/providers/{record.id}/authentik-blueprint" if record else "",
        )
        if mode == "settings"
        else None,
        errors=errors or [],
        public_url=public_url_field(rt, public_url, new=record is None),
        report=report,
        report_role=report_role,
        discovery=discovery,
        discover_target=discover_target,
    )


async def handle_provider_post(
    request: Request, *, mode: Mode, record: AuthProviderRecord | None
) -> Response:
    await verify_csrf(request)
    rt = request.app.state.runtime
    form = await request.form()
    try:
        ptype = ProviderType(record.type if record else str(form.get("type", "")))
    except ValueError as exc:
        raise HTTPException(400, "unknown login method type") from exc
    spec = SPECS[ptype]
    preset_id = str(form.get("preset") or "") or None
    name = str(form.get("name", "")).strip()
    enabled = "enabled" in form
    mapping = RoleMapping(
        read_only_groups=lines(str(form.get("read_only_groups", ""))),
        operator_groups=lines(str(form.get("operator_groups", ""))),
        administrator_groups=lines(str(form.get("administrator_groups", ""))),
    )
    config, new_secrets = parse_form(spec.config_model, form)
    again: dict[str, Any] = {
        "mode": mode,
        "record": record,
        "type_": ptype.value,
        "preset_id": preset_id,
        "name": name,
        "enabled": enabled,
        "mapping": mapping,
        # Keep secret references of the saved record so "(set)" still shows.
        "values": {**(record.config if record else {}), **config},
        "public_url": str(form["public_url"]) if "public_url" in form else None,
        "advanced": "guided" not in form or form.get("action") == "edit",
        "test_username": str(form.get("test_username", "")).strip(),
    }

    if not spec.available:
        return await provider_form(
            request, errors=[spec.unavailable_reason], status_code=400, **again
        )

    if form.get("action") == "edit":  # from the guided form to the full one
        return await provider_form(request, **again)

    if form.get("action") == "discover" and ptype is ProviderType.LDAP:
        target = str(form.get("discover_target", "")).strip()
        timeout = config.get("timeout")
        discovery = await rt.auth.discover_ldap(
            target,
            verify_tls=bool(config.get("verify_tls", True)),
            ca_cert_file=str(config.get("ca_cert_file") or ""),
            timeout=timeout if isinstance(timeout, int) and 0 < timeout <= 60 else 10,
        )
        again["values"] = {**again["values"], **discovery.values}
        return await provider_form(request, discovery=discovery, discover_target=target, **again)

    if form.get("action") == "test" and ptype is ProviderType.LDAP:
        report, role = await _test_ldap(
            rt, record, config, new_secrets, mapping, str(form.get("test_username", ""))
        )
        return await provider_form(request, report=report, report_role=role, **again)

    if form.get("action") == "connect" and ptype is ProviderType.LDAP:
        report, role = await _test_ldap(
            rt, record, config, new_secrets, mapping, again["test_username"]
        )
        if report.ok and role == Role.NONE.label:
            report.ok = False
            report.steps.append(
                f"{again['test_username']!r} is in none of the groups you entered, so they "
                "could not sign in. Check the group names."
            )
        if not report.ok:
            return await provider_form(request, report=report, status_code=400, **again)

    with_blueprint = authentik.supports(ptype, preset_id)
    public_url = None
    try:
        if ptype is not ProviderType.LDAP and "public_url" in form:
            public_url = submitted_public_url(request, form)
        config = authentik.apply_host(ptype, preset_id, config)
    except ValueError as exc:
        return await provider_form(request, errors=[str(exc)], status_code=400, **again)

    metadata_pending = False
    if ptype is ProviderType.SAML and config.get("idp_metadata_url"):
        try:
            cfg = saml_provider.SamlConfig.model_validate({**config, "sp_private_key": ""})
            filled = await asyncio.to_thread(saml_provider.fill_from_metadata, cfg)
            config.update(filled.model_dump(exclude={"sp_private_key"}))
            again["values"] = {**again["values"], **config}
        except Exception as exc:  # noqa: BLE001 - shown to the admin
            if not with_blueprint:
                return await provider_form(
                    request,
                    errors=[f"Could not read the IdP metadata: {exc}"],
                    status_code=400,
                    **again,
                )
            # Expected before the blueprint is imported: the Authentik
            # application does not exist yet. Save, and ask for a second save.
            metadata_pending = True

    try:
        saved = await rt.auth.save_provider(
            record.id if record else None,
            type_=ptype,
            name=name,
            preset=preset_id,
            enabled=enabled,
            config=config,
            new_secrets=new_secrets,
            mapping=mapping,
        )
    except ValidationError as exc:
        return await provider_form(
            request, errors=error_messages(spec.config_model, exc), status_code=400, **again
        )
    except AuthError as exc:
        return await provider_form(request, errors=[str(exc)], status_code=400, **again)

    if public_url:
        await rt.auth.set_public_url(public_url)
    flash(request, f"Saved login method {saved.name!r}.", "success")
    if metadata_pending:
        flash(
            request,
            "Authentik's SAML metadata is not available yet. Import the blueprint, then "
            "save this login method again so Majakka can read it.",
            "warn",
        )
    if mode == "setup":
        request.session["setup_provider"] = saved.id  # finish page shows its URLs
        return RedirectResponse(_urls(mode, saved.id)["done"], 303)
    if record is None and ptype is not ProviderType.LDAP:
        # Show the redirect/ACS URLs the IdP needs.
        flash(request, "Copy the URLs below into your identity provider.", "info")
        return RedirectResponse(f"/settings/auth/providers/{saved.id}", 303)
    return RedirectResponse(_urls(mode, saved.id)["done"], 303)


async def _test_ldap(
    rt: Any,
    record: AuthProviderRecord | None,
    config: dict[str, Any],
    new_secrets: dict[str, str],
    mapping: RoleMapping,
    username: str,
) -> tuple[TestReport, str | None]:
    report = TestReport()
    try:
        cfg = LdapConfig.model_validate({**config, "bind_password": ""})
    except ValidationError as exc:
        report.steps += error_messages(LdapConfig, exc)
        return report, None
    password = new_secrets.get("bind_password", "")
    if password.startswith("secret:"):
        ref = password[len("secret:") :].strip()
        try:
            check_reference(ref)
            password = rt.auth.secrets.get(ref).reveal()
        except (KeyError, ValueError):
            report.steps.append("The referenced secret was not found.")
            return report, None
    elif not password and record is not None:
        password = rt.auth.secret(record, "bind_password")
    report = await rt.auth.make_ldap_authenticator(cfg, password).test(username.strip())
    role = None
    if report.identity is not None:
        role = mapping.resolve(report.identity.groups).label
    return report, role
