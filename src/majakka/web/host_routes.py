"""The drawers to add, change and delete hosts. The list itself is in ops_routes."""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.datastructures import FormData

from majakka.core.access import AccessState
from majakka.core.auth.models import Principal, Role
from majakka.core.bootstrap import DEFAULT_ACCOUNT, MAX_NAME, BootstrapRequest
from majakka.core.host_keys import KeySource
from majakka.core.inventory import REFERENCE, HostError, HostSpec, TagChange
from majakka.core.models import DAYS, Host, MaintenanceScope
from majakka.core.os_types import is_login, same_login
from majakka.core.plugins import DATA_POINTS
from majakka.core.plugins.fields import FieldType
from majakka.core.plugins.os_types import LINUX, OSTypeSpec
from majakka.core.runtime import Runtime
from majakka.core.transport.winrm import uses_https
from majakka.web.drawers import fragment, go, over, wanted
from majakka.web.host_key_routes import confirm_host_key
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Writer = Annotated[Principal, Depends(require_page(Role.OPERATOR))]
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _own_host(request: Request, host_id: str) -> Host:
    inventory = _rt(request).inventory
    host = inventory.get(host_id)
    if host is None or not inventory.is_own(host_id):
        raise HTTPException(404, "host not found")
    return host


def _labels(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _settings(form: FormData, os_type: OSTypeSpec) -> dict[str, Any]:
    """The fields of the chosen OS type. The form has those of every type."""
    out: dict[str, Any] = {}
    for f in os_type.fields:
        name = f"{os_type.id}.{f.name}"
        out[f.name] = name in form if f.type is FieldType.BOOL else str(form.get(name, ""))
    return out


def _messages(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        field = next((p for p in reversed(e["loc"]) if isinstance(p, str)), "host")
        text = e["msg"].removeprefix("Value error, ")
        out.append(f"{field.capitalize()}: {text}")
    return out


# What the form starts with, when a host gets a window.
NO_WINDOW: dict[str, Any] = {
    "on": False,
    "days": list(range(7)),
    "start": "02:00",
    "end": "04:00",
    "applies_to": MaintenanceScope.REBOOTS.value,
}


def _window(form: FormData) -> dict[str, Any]:
    """The maintenance window as entered, also if it is off: it is shown again after an error."""
    return {
        "on": form.get("window") == "yes",
        "days": [int(d) for d in map(str, form.getlist("window_days")) if d.isdecimal()],
        "start": str(form.get("window_start", "")),
        "end": str(form.get("window_end", "")),
        "applies_to": str(form.get("window_applies_to", "")),
    }


async def _form(
    request: Request,
    values: dict[str, Any],
    host: Host | None,
    errors: list[str] | None = None,
) -> Response:
    """``values``: name, address, os_type, ping ("yes", "no" or ""), tags, plugins,
    settings, later (create an account after saving)."""
    rt = _rt(request)
    use = rt.host_use
    users = {
        i: (m.long_name, use.tag(i), use.own_types(i)) for i, m in rt.plugins.host_users().items()
    }
    for gone in host.plugins if host else []:
        users.setdefault(gone, (f"{gone} (not enabled)", "", []))
    return await fragment(
        request,
        "host.html",
        status_code=400 if errors else 200,
        v=values,
        host=host,
        os_types=rt.inventory.os_types.all(),
        users=users,
        can_bootstrap=host is not None and rt.bootstrap.supports(host),
        shared=rt.domains.of(host) if host else None,
        accounts=rt.domains.all(),
        is_login=is_login,
        same_login=same_login,
        needs_credentials=host is None or rt.inventory.needs_credentials(host),
        host_keys=(await rt.host_keys.known(host))[0] if host else [],
        meanings=DATA_POINTS,
        days=DAYS,
        time_zone=rt.system.time_zone,
        reports=rt.host_data.reports(host) if host else [],
        linked=await rt.impact.items(host) if host else [],
        plugin_names={i: f.manifest.long_name for i, f in rt.plugins.found.items()},
        errors=errors or [],
    )


def _place(host: Host) -> tuple[str, int | None]:
    return host.connection.address.lower(), host.connection.port


async def _save(request: Request, who: Principal, host: Host | None) -> Response:
    await verify_csrf(request)
    form = await request.form()
    rt = _rt(request)
    values: dict[str, Any] = {
        k: str(form.get(k, "")).strip()
        for k in ("name", "address", "os_type", "ping", "tags", "location")
    }
    window = values["window"] = _window(form)
    values["plugins"] = [str(p) for p in form.getlist("plugins")]
    os_type = rt.inventory.os_types.get(values["os_type"])
    values["settings"] = _settings(form, os_type) if os_type else {}
    later = os_type is not None and form.get(f"{os_type.id}.credentials") == "later"
    values["later"] = later
    # A domain account that another host uses, in place of a username and password.
    same_as = str(form.get(f"{values['os_type']}.same_as", ""))
    windows = os_type is not None and os_type.service_account == "windows"
    values["same_as"] = same_as if windows and not later else ""
    settings = values["settings"]
    known: list[str] = []  # a Docker secret that comes with the account of another host
    try:
        if values["same_as"]:
            login = rt.domains.login_of(same_as)
            if login is None:
                raise HostError("Account: choose one from the list, or enter another one.")
            settings = {**settings, "username": login.username, "password": login.setting}
            if login.setting.startswith(REFERENCE):
                known = [login.setting.removeprefix(REFERENCE)]
        spec = HostSpec.model_validate(
            {
                **{k: v for k, v in values.items() if k not in ("later", "same_as", "window")},
                "settings": settings,
                "maintenance": {k: v for k, v in window.items() if k != "on"}
                if window["on"]
                else None,
                "credentials_later": later,
                "ping": {"yes": True, "no": False}.get(values["ping"]),
                "tags": _labels(values["tags"]),
            }
        )
        if host is None:
            saved = await rt.inventory.create(
                spec, any_secret=who.can_administer(), references=known
            )
        else:
            saved = await rt.inventory.update(
                host.id, spec, any_secret=who.can_administer(), references=known
            )
    except ValidationError as exc:
        return await _form(request, values, host, _messages(exc))
    except HostError as exc:
        return await _form(request, values, host, exc.messages)
    flash(request, f"Saved {saved.name}.", "success")
    if host is not None and _place(host) != _place(saved):
        # Optional ones: the form asked for the others.
        gone = host.secret_refs.keys() - saved.secret_refs.keys()
        labels = [f.label for f in os_type.fields if f.name in gone] if os_type else []
        if labels:
            flash(
                request,
                f"{saved.name} has another address or port, so these were forgotten: "
                f"{', '.join(labels)}. Enter them again if it needs them.",
                "warn",
            )
    if values["same_as"]:
        found = (await rt.access.test(saved)).login
        if found.state is not AccessState.WORKING:
            flash(
                request,
                f"Majakka cannot sign in on {saved.name} yet: {found.message} If the account has "
                "no access there, edit the host and set up its service account.",
                "warn",
            )
    if rt.inventory.needs_credentials(saved):
        if await rt.bootstrap.needs_host_key(saved):
            return await confirm_host_key(request, saved)
        return await go(request, f"/hosts/{saved.id}/bootstrap")
    if saved.connection.transport == "ssh" and saved.connection.verify_host_key:
        _, source = await rt.host_keys.known(saved)
        if source is KeySource.NONE:
            # Majakka cannot connect before its key is accepted: go there next.
            return await confirm_host_key(request, saved)
    return await go(request, "/hosts")


@router.get("/hosts/new", response_class=HTMLResponse)
async def new_host(
    request: Request,
    _: Writer,
    name: str = "",
    address: str = "",
    os_type: str = LINUX.id,
    tags: str = "",
) -> Response:
    """A link can fill in the form, such as that of a plugin that found a system that is not a host
    yet. Nothing is saved before the user does."""
    if not wanted(request):
        return over("/hosts", request)
    known = os_type in _rt(request).inventory.os_types.all()
    values = {
        "name": name[:128],
        "address": address[:253],
        "os_type": os_type if known else LINUX.id,
        "ping": "yes",
        "tags": tags[:1000],
        "location": "",
        "window": NO_WINDOW,
    }
    return await _form(request, {**values, "plugins": [], "settings": {}, "later": False}, None)


@router.post("/hosts/new")
async def create_host(request: Request, who: Writer) -> Response:
    return await _save(request, who, None)


@router.post("/hosts/tags")
async def change_tags(request: Request, _: Writer) -> Response:
    """Of the hosts that are ticked in the table."""
    await verify_csrf(request)
    form = await request.form()
    ids = [str(h) for h in form.getlist("host")]
    tags = _labels(str(form.get("tags", "")))
    removing = form.get("do") == "remove"
    try:
        change = TagChange.model_validate({"hosts": ids, "remove" if removing else "add": tags})
        changed = len(await _rt(request).inventory.change_tags(change))
    except ValidationError as exc:
        for message in _messages(exc):
            flash(request, message, "error")
    except HostError as exc:
        flash(request, str(exc), "error")
    else:
        names = ", ".join(tags)
        hosts = f"{changed} host{'' if changed == 1 else 's'}"
        if not changed and removing:
            flash(request, f"None of the selected hosts has {names}.")
        elif not changed:
            flash(request, f"The selected hosts all have {names} already.")
        elif removing:
            flash(request, f"Removed {names} from {hosts}.", "success")
        else:
            flash(request, f"Added {names} to {hosts}.", "success")
    return RedirectResponse("/hosts", 303)


@router.get("/hosts/named/{name:path}")
async def host_by_name(request: Request, name: str, _: Reader) -> RedirectResponse:
    """To the details of a host, for plugins: ctx.host_of() gives them only its name."""
    host = next((h for h in _rt(request).inventory.all() if h.name == name), None)
    if host is None and wanted(request):
        raise HTTPException(404, "host not found")
    where = f"/hosts/{quote(host.id, safe='')}/details" if host else "/hosts"
    return RedirectResponse(where, 303)


@router.get("/hosts/{host_id}/edit", response_class=HTMLResponse)
async def edit_host(request: Request, host_id: str, _: Writer) -> Response:
    host = _own_host(request, host_id)
    if not wanted(request):
        return over("/hosts", request)
    values = {
        "name": host.name,
        "address": host.connection.address,
        "os_type": host.os_type,
        "ping": "yes" if host.ping else "no",
        "tags": ", ".join(host.tags),
        "location": host.location,
        "window": {"on": True, **host.maintenance.model_dump(mode="json")}
        if host.maintenance
        else NO_WINDOW,
        "plugins": host.plugins,
        "settings": host.settings,
        "later": _rt(request).inventory.needs_credentials(host),
    }
    return await _form(request, values, host)


@router.post("/hosts/{host_id}/edit")
async def update_host(request: Request, host_id: str, who: Writer) -> Response:
    return await _save(request, who, _own_host(request, host_id))


# ------------------------------------------------------------------ service account
async def _bootstrap_page(
    request: Request,
    host: Host,
    values: dict[str, Any],
    errors: list[str] | None = None,
    problem: str | None = None,
) -> Response:
    kind = _rt(request).bootstrap.kind(host) or ""
    return await fragment(
        request,
        "host_account.html",
        status_code=400 if errors else 200,
        host=host,
        v=values,
        linux=kind == "linux",
        longest=MAX_NAME[kind],
        accounts=_rt(request).bootstrap.domain_accounts(host),
        needs_host_key=await _rt(request).bootstrap.needs_host_key(host),
        errors=errors or [],
        winrm={"https": uses_https(host), "problem": problem}
        if host.connection.transport == "winrm"
        else None,
    )


def _bootstrap_host(request: Request, host_id: str) -> Host:
    host = _own_host(request, host_id)
    if not _rt(request).bootstrap.supports(host):
        raise HTTPException(404, "not possible for this type of host")
    return host


@router.get("/hosts/{host_id}/bootstrap", response_class=HTMLResponse)
async def bootstrap_form(request: Request, host_id: str, _: Writer) -> Response:
    host = _bootstrap_host(request, host_id)
    if not wanted(request):
        return over("/hosts", request)
    linux = _rt(request).bootstrap.kind(host) == "linux"
    values: dict[str, Any] = {"account": DEFAULT_ACCOUNT, "administrator": linux, "kind": "local"}
    known = _rt(request).bootstrap.domain_accounts(host)
    if known and known[0].matches:
        values |= {"kind": "domain", "same_as": known[0].host_id}
    return await _bootstrap_page(request, host, values)


@router.post("/hosts/{host_id}/bootstrap")
async def bootstrap(request: Request, host_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    host = _bootstrap_host(request, host_id)
    form = await request.form()
    # Shown again after an error. The password and key are not.
    values: dict[str, Any] = {
        "account": str(form.get("account", "")).strip(),
        "administrator": "administrator" in form,
        "install_sudo": "install_sudo" in form,
        "take_over": "take_over" in form,
        "admin_username": str(form.get("admin_username", "")).strip(),
        "kind": "domain" if form.get("kind") == "domain" else "local",
        "domain_username": str(form.get("domain_username", "")).strip(),
        "same_as": str(form.get("same_as", "")),
    }
    typed = ("admin_password", "admin_ssh_key", "domain_password")
    secrets = {k: str(form.get(k, "")) for k in typed}
    try:
        wanted = BootstrapRequest.model_validate({**values, **secrets})
        saved = await _rt(request).bootstrap.run(host_id, wanted)
    except ValidationError as exc:
        return await _bootstrap_page(request, host, values, _messages(exc))
    except HostError as exc:
        return await _bootstrap_page(
            request, host, values, exc.messages, getattr(exc, "winrm", None)
        )
    linux = _rt(request).bootstrap.kind(host) == "linux"
    without = " without sudo" if linux and not wanted.administrator else ""
    flash(
        request,
        f"Majakka signs in on {host.name} with {saved.settings.get('username')} now."
        if wanted.kind == "domain"
        else f"Majakka created the account {wanted.account} on {host.name}{without} "
        "and signs in with it now.",
        "success",
    )
    return await go(request, "/hosts")


@router.post("/hosts/{host_id}/delete")
async def delete_host(request: Request, host_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    host = _own_host(request, host_id)
    try:
        await _rt(request).inventory.delete(host_id)
        flash(request, f"Deleted {host.name}.", "success")
    except HostError as exc:
        flash(request, str(exc), "error")
    return await go(request, "/hosts")
