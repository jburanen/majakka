"""Notifications: the rules on Settings > Notifications (read-write), and each user's own rules
in their own settings (every role). Both edit on the same page. See core/notifications.py."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.notifications import (
    MAX_TO,
    CatalogEntry,
    Notifications,
    PersonalRule,
    Rule,
)
from majakka.core.plugins.notify import AddressKind
from majakka.core.profiles import EMAIL_PATTERN
from majakka.web import render
from majakka.web.nav import ACCOUNT
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
SETTINGS = "/settings/notifications"
RULES = f"{SETTINGS}/rules"
MINE = f"{ACCOUNT}/notifications"
MY_RULES = f"{MINE}/rules"
ALL = "all"  # the first of the plugin buttons


def _service(request: Request) -> Notifications:
    return request.app.state.runtime.notifications  # type: ignore[no-any-return]


def _grouped(entries: list[CatalogEntry]) -> list[tuple[str, list[CatalogEntry]]]:
    """By where they come from, Majakka first, as catalog() has them."""
    groups: dict[str, list[CatalogEntry]] = {}
    for entry in entries:
        groups.setdefault(entry.source, []).append(entry)
    return list(groups.items())


async def _page(request: Request, template: str, error: str = "", **values: Any) -> Response:
    return await render(
        request,
        template,
        status_code=400 if error else 200,
        errors=[error] if error else [],
        **values,
    )


# ------------------------------------------------------------------ Settings > Notifications
async def _settings(request: Request, error: str = "", **values: Any) -> Response:
    service = _service(request)
    labels = {e.spec.type: e.spec.label for e in service.catalog()}
    return await _page(
        request,
        "settings/notifications.html",
        error,
        notifiers=service.notifiers(),
        deliveries=service.deliveries,
        rules=service.rules,
        labels=labels,
        plugin_names=service.plugin_names,
        allowed_text=request.app.state.runtime.organization.allowed_text(),
        **values,
    )


@router.get(SETTINGS, response_class=HTMLResponse)
async def notifications(request: Request, _: Writer) -> Response:
    return await _settings(request)


@router.post(f"{SETTINGS}/test")
async def send_test(request: Request, principal: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    plugin_id, to = str(form.get("notifier", "")), str(form.get("to", ""))
    service = _service(request)
    try:
        await service.test(plugin_id, to, principal.given_name)
    except (ValueError, ConnectionError) as exc:
        return await _settings(request, str(exc), test_to={plugin_id: to})
    flash(request, "Test sent. Check that it arrived.", "success")
    return RedirectResponse(SETTINGS, 303)


async def _rule_page(
    request: Request, rule: Rule | None, values: dict[str, Any], error: str = ""
) -> Response:
    service = _service(request)
    return await _page(
        request,
        "settings/notification_rule.html",
        error,
        rule=rule,
        personal=False,
        action=f"{RULES}/{rule.id if rule else 'new'}",
        back=SETTINGS,
        groups=_grouped(service.catalog()),
        notifiers=service.notifiers(),
        origins=service.origins(),
        max_to=MAX_TO,
        **values,
    )


def _values(rule: Rule | None) -> dict[str, Any]:
    if rule is None:
        return {"events": [], "notifier": "", "to": "", "plugins": []}
    return {
        "events": rule.events,
        "notifier": rule.notifier,
        "to": "\n".join(rule.to),
        "plugins": rule.plugins,
    }


def _plugins(form: Any) -> list[str] | None:
    """The plugin buttons that are on: None for All, which also takes those added later."""
    chosen = [str(p) for p in form.getlist("plugins")]
    if ALL in chosen or not chosen:
        return None
    return chosen


@router.get(f"{RULES}/new", response_class=HTMLResponse)
async def new_rule(request: Request, _: Writer) -> Response:
    return await _rule_page(request, None, _values(None))


@router.get(RULES + "/{rule_id}", response_class=HTMLResponse)
async def edit_rule(request: Request, rule_id: str, _: Writer) -> Response:
    rule = _service(request).rule(rule_id)
    if rule is None:
        flash(request, "That rule is no longer there.", "error")
        return RedirectResponse(SETTINGS, 303)
    return await _rule_page(request, rule, _values(rule))


@router.post(RULES + "/{rule_id}")
async def save_rule(request: Request, rule_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    service = _service(request)
    events = [str(e) for e in form.getlist("events")]
    notifier, to = str(form.get("notifier", "")), str(form.get("to", ""))
    plugins = _plugins(form)
    values = {"events": events, "notifier": notifier, "to": to, "plugins": plugins or []}
    old = None if rule_id == "new" else service.rule(rule_id)
    try:
        rule = service.check_rule(events, notifier, to, plugins, old.enabled if old else True)
        if old is None:
            await service.add_rule(rule)
        else:
            await service.change_rule(old.id, rule)
    except ValueError as exc:
        return await _rule_page(request, old, values, str(exc))
    flash(request, "Rule saved.", "success")
    return RedirectResponse(SETTINGS, 303)


@router.post(RULES + "/{rule_id}/enabled")
async def enable_rule(request: Request, rule_id: str, _: Writer) -> Response:
    """The Enabled box in the list of rules, which sends it at once."""
    await verify_csrf(request)
    form = await request.form()
    enabled = form.get("enabled") == "on"
    try:
        await _service(request).set_enabled(rule_id, enabled)
    except ValueError as exc:
        flash(request, str(exc), "error")
    else:
        flash(request, "Rule turned on." if enabled else "Rule turned off.", "success")
    return RedirectResponse(SETTINGS, 303)


@router.post(RULES + "/{rule_id}/delete")
async def delete_rule(request: Request, rule_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    await _service(request).delete_rule(rule_id)
    flash(request, "Rule deleted.", "success")
    return RedirectResponse(SETTINGS, 303)


# ------------------------------------------------------------------ the user's own
async def _where(request: Request, principal: Principal) -> dict[str, Any]:
    """The user's address for email: the one in their profile, and whether it may get them."""
    email = await _service(request).email_of(principal.key) or principal.email
    org = request.app.state.runtime.organization
    return {
        "email": email,
        "email_ok": bool(email)
        and bool(EMAIL_PATTERN.fullmatch(email))
        and org.email_allowed(email),
        "allowed_text": org.allowed_text(),
        "AddressKind": AddressKind,
    }


async def _mine(request: Request, principal: Principal, error: str = "", **values: Any) -> Response:
    service = _service(request)
    labels = {e.spec.type: e.spec.label for e in service.catalog()}
    return await _page(
        request,
        "account/notifications.html",
        error,
        notifiers=[n for n in service.notifiers() if n.spec.personal],
        all_notifiers=service.notifiers(),
        rules=(await service.subscription(principal.key)).rules,
        labels=labels,
        plugin_names=service.plugin_names,
        **values,
    )


@router.get(MINE, response_class=HTMLResponse)
async def my_notifications(request: Request, principal: Reader) -> Response:
    return await _mine(request, principal)


async def _my_rule_page(
    request: Request,
    principal: Principal,
    rule: PersonalRule | None,
    values: dict[str, Any],
    error: str = "",
) -> Response:
    service = _service(request)
    return await _page(
        request,
        "settings/notification_rule.html",
        error,
        rule=rule,
        personal=True,
        action=f"{MY_RULES}/{rule.id if rule else 'new'}",
        back=MINE,
        groups=_grouped(service.offered(principal)),
        notifiers=[n for n in service.notifiers() if n.spec.personal],
        origins=service.origins(),
        **await _where(request, principal),
        **values,
    )


def _my_values(rule: PersonalRule | None) -> dict[str, Any]:
    if rule is None:
        return {"events": [], "notifier": "", "address": "", "plugins": [], "only_mine": False}
    return {
        "events": rule.events,
        "notifier": rule.notifier,
        "address": rule.address,
        "plugins": rule.plugins,
        "only_mine": rule.only_mine,
    }


@router.get(f"{MY_RULES}/new", response_class=HTMLResponse)
async def new_my_rule(request: Request, principal: Reader) -> Response:
    return await _my_rule_page(request, principal, None, _my_values(None))


@router.get(MY_RULES + "/{rule_id}", response_class=HTMLResponse)
async def edit_my_rule(request: Request, rule_id: str, principal: Reader) -> Response:
    service = _service(request)
    rule = service.my_rule(await service.subscription(principal.key), rule_id)
    if rule is None:
        flash(request, "That rule is no longer there.", "error")
        return RedirectResponse(MINE, 303)
    return await _my_rule_page(request, principal, rule, _my_values(rule))


def _my_form(form: Any) -> dict[str, Any]:
    plugins = _plugins(form)
    return {
        "events": [str(e) for e in form.getlist("events")],
        "notifier": str(form.get("notifier", "")),
        "address": str(form.get("address", "")),
        "plugins": plugins or [],
        "only_mine": form.get("from") == "me",
    }


@router.post(MY_RULES + "/{rule_id}/test")
async def test_my_rule(request: Request, rule_id: str, principal: Reader) -> Response:
    """The test button by the address on a rule's page: sends there, and shows the page again
    as it was, not saved."""
    await verify_csrf(request)
    service = _service(request)
    values = _my_form(await request.form())
    old = None
    if rule_id != "new":
        old = service.my_rule(await service.subscription(principal.key), rule_id)
    info = service.notifier(values["notifier"])
    address = values["address"].strip()
    if info is not None and info.spec.address is AddressKind.EMAIL and not address:
        address = await service.email_of(principal.key) or principal.email
    if info is None or not info.spec.personal or not address:
        return await _my_rule_page(
            request, principal, old, values, "Enter the address to send a test to."
        )
    try:
        await service.test(values["notifier"], address, principal.given_name)
    except (ValueError, ConnectionError) as exc:
        return await _my_rule_page(request, principal, old, values, str(exc))
    flash(request, f"Test sent to {address}. Check that it arrived.", "success")
    return await _my_rule_page(request, principal, old, values)


@router.post(MY_RULES + "/{rule_id}")
async def save_my_rule(request: Request, rule_id: str, principal: Reader) -> Response:
    await verify_csrf(request)
    service = _service(request)
    values = _my_form(await request.form())
    old = None
    if rule_id != "new":
        old = service.my_rule(await service.subscription(principal.key), rule_id)
    profile = await service.email_of(principal.key) or principal.email
    try:
        rule = service.check_my_rule(
            principal,
            values["events"],
            values["notifier"],
            values["address"],
            _plugins(await request.form()),
            values["only_mine"],
            old.enabled if old else True,
            profile,
        )
        await service.save_my_rule(principal, old.id if old else None, rule)
    except ValueError as exc:
        return await _my_rule_page(request, principal, old, values, str(exc))
    flash(request, "Rule saved.", "success")
    return RedirectResponse(MINE, 303)


@router.post(MY_RULES + "/{rule_id}/enabled")
async def enable_my_rule(request: Request, rule_id: str, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    enabled = form.get("enabled") == "on"
    try:
        await _service(request).set_my_enabled(principal, rule_id, enabled)
    except ValueError as exc:
        flash(request, str(exc), "error")
    else:
        flash(request, "Rule turned on." if enabled else "Rule turned off.", "success")
    return RedirectResponse(MINE, 303)


@router.post(MY_RULES + "/{rule_id}/delete")
async def delete_my_rule(request: Request, rule_id: str, principal: Reader) -> Response:
    await verify_csrf(request)
    await _service(request).delete_my_rule(principal, rule_id)
    flash(request, "Rule deleted.", "success")
    return RedirectResponse(MINE, 303)
