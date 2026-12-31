"""Sign-in and sign-out: password form (local + LDAP), OIDC and SAML."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from authlib.integrations.base_client.errors import OAuthError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from itsdangerous import BadSignature, TimestampSigner

from majakka.core.auth.models import Principal
from majakka.core.auth.providers import ProviderType
from majakka.core.auth.providers import oidc as oidc_provider
from majakka.core.auth.providers import saml as saml_provider
from majakka.core.db import AuthProviderRecord
from majakka.core.secrets import derive_key
from majakka.log import get_logger
from majakka.web import render
from majakka.web.security import (
    client_address,
    current_principal,
    flash,
    safe_next,
    sign_in,
    sign_out,
    verify_csrf,
)

router = APIRouter(include_in_schema=False)
log = get_logger(__name__)
SAML_RID_COOKIE = "majakka_saml_rid"
_used = saml_provider.UsedAssertions()


def _rt(request: Request) -> Any:
    return request.app.state.runtime


async def _provider(request: Request, provider_id: int, type_: ProviderType) -> AuthProviderRecord:
    rec = await _rt(request).auth.get_provider(provider_id)
    if rec is None or not rec.enabled or rec.type != type_.value:
        raise HTTPException(404, "login method not found")
    return rec  # type: ignore[no-any-return]


async def _finish(
    request: Request,
    rec: AuthProviderRecord,
    principal: Principal | None,
    error: str,
    username: str = "",
) -> Response:
    auth = _rt(request).auth
    if principal is None:
        await auth.audit.record(
            "auth.login",
            username or None,
            actor="anonymous",
            success=False,
            login_method=rec.name,
            reason=error,
        )
        flash(request, error, "error")
        return RedirectResponse("/login", 303)
    target = safe_next(request.session.get("login_next"))
    sign_in(request, principal)
    await auth.record_login(principal)
    log.info(
        "auth.login",
        username=principal.username,
        provider=principal.provider,
        role=principal.role.label,
    )
    return RedirectResponse(target, 303)


# ------------------------------------------------------------------ password
@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = "/", password: bool = False) -> Response:
    if await current_principal(request):
        return RedirectResponse(safe_next(next), 303)
    providers = await _rt(request).auth.list_providers(enabled_only=True)
    return await render(
        request,
        "auth/login.html",
        next=safe_next(next),
        sso=[p for p in providers if p.type != ProviderType.LDAP],
        password_open=password,  # the form is collapsed if there are other ways to sign in
        has_ldap=any(p.type == ProviderType.LDAP for p in providers),
    )


@router.post("/login")
async def login_submit(request: Request) -> Response:
    await verify_csrf(request)
    form = await request.form()
    next_url = safe_next(str(form.get("next", "/")))
    result = await _rt(request).auth.login_password(
        str(form.get("username", "")), str(form.get("password", "")), client_address(request)
    )
    if result.principal is None:
        flash(request, result.error, "error")
        return RedirectResponse(f"/login?password=1&next={quote(next_url, safe='/')}", 303)
    sign_in(request, result.principal)
    return RedirectResponse(next_url, 303)


@router.post("/logout")
async def logout(request: Request) -> Response:
    await verify_csrf(request)
    if await current_principal(request):
        await _rt(request).auth.audit.record("auth.logout")
    await sign_out(request)
    flash(request, "You have signed out.")
    return RedirectResponse("/login", 303)


# ------------------------------------------------------------------ OIDC
@router.get("/auth/oidc/{provider_id}/login")
async def oidc_login(request: Request, provider_id: int, next: str = "/") -> Response:
    rt = _rt(request)
    rec = await _provider(request, provider_id, ProviderType.OIDC)
    cfg = rt.auth.config(rec)
    client = oidc_provider.client_for(rec.id, cfg, rt.auth.secret(rec, "client_secret"))
    request.session["login_next"] = safe_next(next)
    redirect_uri = f"{rt.auth.base_url}/auth/oidc/{rec.id}/callback"
    try:
        # authlib has types for it from 1.10 on, and none before.
        redirect: Response = await client.authorize_redirect(request, redirect_uri)
        return redirect
    except Exception as exc:  # noqa: BLE001 - IdP unreachable or misconfigured
        log.warning("auth.oidc_unavailable", provider=rec.id, error=repr(exc))
        flash(request, f"{rec.name} is not reachable right now.", "error")
        return RedirectResponse("/login", 303)


@router.get("/auth/oidc/{provider_id}/callback")
async def oidc_callback(request: Request, provider_id: int) -> Response:
    rt = _rt(request)
    rec = await _provider(request, provider_id, ProviderType.OIDC)
    cfg = rt.auth.config(rec)
    client = oidc_provider.client_for(rec.id, cfg, rt.auth.secret(rec, "client_secret"))
    try:
        token = await client.authorize_access_token(request)
    except OAuthError as exc:
        log.warning("auth.oidc_failed", provider=rec.id, error=exc.error)
        return await _finish(request, rec, None, f"Sign-in with {rec.name} failed.")
    claims = dict(token.get("userinfo") or {})
    if cfg.groups_claim not in claims:  # some IdPs only put groups in /userinfo
        try:
            claims.update(dict(await client.userinfo(token=token)))
        except Exception as exc:  # noqa: BLE001
            log.warning("auth.oidc_userinfo_failed", provider=rec.id, error=repr(exc))
    identity = oidc_provider.identity_from_claims(cfg, claims)
    principal = rt.auth.principal_for(rec, identity) if identity else None
    return await _finish(
        request,
        rec,
        principal,
        "Your account is not in any group allowed to use Majakka.",
        identity.username if identity else "",
    )


# ------------------------------------------------------------------ SAML
def _saml_auth(
    request: Request, rec: AuthProviderRecord, post: dict[str, str] | None = None
) -> Any:
    from onelogin.saml2.auth import OneLogin_Saml2_Auth

    rt = _rt(request)
    base = rt.auth.base_url
    settings = saml_provider.build_settings(
        rt.auth.config(rec), rt.auth.secret(rec, "sp_private_key"), base, rec.id
    )
    data = saml_provider.request_data(
        base, request.url.path, dict(request.query_params), post or {}
    )
    return OneLogin_Saml2_Auth(data, settings)


def _rid_signer(request: Request) -> TimestampSigner:
    return TimestampSigner(derive_key(_rt(request).master_key, "saml-request-id"))


@router.get("/auth/saml/{provider_id}/login")
async def saml_login(request: Request, provider_id: int, next: str = "/") -> Response:
    if not saml_provider.AVAILABLE:
        raise HTTPException(404, "SAML is not available in this build")
    rec = await _provider(request, provider_id, ProviderType.SAML)
    auth = _saml_auth(request, rec)
    url = auth.login(return_to=safe_next(next))
    response = RedirectResponse(url, 303)
    # The IdP posts back cross-site, where the Lax session cookie is not sent,
    # so the request ID travels in its own short-lived, signed cookie.
    https = _rt(request).auth.base_url.startswith("https://")
    response.set_cookie(
        SAML_RID_COOKIE,
        _rid_signer(request).sign(auth.get_last_request_id()).decode(),
        max_age=600,
        path=f"/auth/saml/{rec.id}",
        httponly=True,
        secure=https,
        samesite="none" if https else "lax",
    )
    return response


@router.post("/auth/saml/{provider_id}/acs")
async def saml_acs(request: Request, provider_id: int) -> Response:
    # No CSRF token here: the IdP's signed SAML response is the proof.
    if not saml_provider.AVAILABLE:
        raise HTTPException(404, "SAML is not available in this build")
    rt = _rt(request)
    rec = await _provider(request, provider_id, ProviderType.SAML)
    form = await request.form()
    post = {k: str(v) for k, v in form.items()}
    request_id = None
    if cookie := request.cookies.get(SAML_RID_COOKIE):
        try:
            request_id = _rid_signer(request).unsign(cookie, max_age=600).decode()
        except BadSignature:
            request_id = None
    auth = _saml_auth(request, rec, post)
    cfg = rt.auth.config(rec)
    auth.process_response(request_id=request_id)
    reason = ""
    if auth.get_errors() or not auth.is_authenticated():
        reason = auth.get_last_error_reason() or "not authenticated"
    elif not saml_provider.is_answer(cfg, request_id, auth.get_last_response_in_response_to()):
        reason = "it does not answer a request of this browser"
    elif not _used.use(
        rec.id, auth.get_last_assertion_id(), auth.get_last_assertion_not_on_or_after()
    ):
        reason = "the assertion was used before"
    if reason:
        log.warning("auth.saml_failed", provider=rec.id, errors=auth.get_errors(), reason=reason)
        text = f"Sign-in with {rec.name} failed. Try again from this page."
        response = await _finish(request, rec, None, text)
    else:
        identity = saml_provider.identity_from_assertion(
            cfg, auth.get_nameid(), auth.get_attributes()
        )
        principal = rt.auth.principal_for(rec, identity) if identity else None
        request.session["login_next"] = safe_next(post.get("RelayState"))
        response = await _finish(
            request,
            rec,
            principal,
            "Your account is not in any group allowed to use Majakka.",
            identity.username if identity else "",
        )
    response.delete_cookie(SAML_RID_COOKIE, path=f"/auth/saml/{rec.id}")
    return response


@router.get("/auth/saml/{provider_id}/metadata")
async def saml_metadata(request: Request, provider_id: int) -> Response:
    if not saml_provider.AVAILABLE:
        raise HTTPException(404, "SAML is not available in this build")
    rec = await _provider(request, provider_id, ProviderType.SAML)
    settings = _saml_auth(request, rec).get_settings()
    metadata = settings.get_sp_metadata()
    errors = settings.validate_metadata(metadata)
    if errors:
        raise HTTPException(500, f"invalid SP metadata: {errors}")
    return Response(metadata, media_type="application/xml")
