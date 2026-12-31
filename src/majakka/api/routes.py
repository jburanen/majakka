from __future__ import annotations

from dataclasses import asdict
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from majakka import __version__
from majakka.api.deps import current_actor, get_runtime
from majakka.core.access import AccessStatus, HostAccess, Uptime
from majakka.core.auth.models import Principal, Role
from majakka.core.bootstrap import BootstrapRequest
from majakka.core.db import ActivityRecord, AuditRecord, ExceptionRecord, JobRecord
from majakka.core.host_keys import (
    HostKeyError,
    compare,
    endpoint,
    parse_key,
)
from majakka.core.inventory import (
    HostConflictError,
    HostError,
    HostNotFoundError,
    HostSpec,
    TagChange,
)
from majakka.core.jobs import JobKind
from majakka.core.logbook import ActivityLog, AuditLog, ExceptionLog
from majakka.core.models import Host
from majakka.core.ping import PingStatus
from majakka.core.plugins.base import PLUGIN_API_VERSION
from majakka.core.plugins.linked import Impact
from majakka.core.plugins.os_types import OSTypeSpec
from majakka.core.runtime import Runtime
from majakka.core.workflows import (
    Workflow,
    WorkflowError,
    WorkflowNotFoundError,
    WorkflowSpec,
)
from majakka.web.security import authorize_api, require_admin_api

# Unauthenticated: container health checks only.
public_router = APIRouter(prefix="/api")
# Everything else: GET needs read-only, other methods need operator, and those with
# ADMIN need administrator.
router = APIRouter(prefix="/api", dependencies=[Depends(authorize_api)])
RuntimeDep = Annotated[Runtime, Depends(get_runtime)]
ActorDep = Annotated[str, Depends(current_actor)]
PrincipalDep = Annotated[Principal, Depends(authorize_api)]
ADMIN = [Depends(require_admin_api)]


@public_router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@router.get("/auth/me")
async def me(principal: PrincipalDep) -> dict[str, str]:
    return {
        "username": principal.username,
        "display_name": principal.display_name,
        "role": principal.role.label,
        "provider": principal.provider_name or principal.provider,
    }


@router.get("/plugins")
async def list_plugins(rt: RuntimeDep) -> dict[str, Any]:
    return {
        "api_version": PLUGIN_API_VERSION,
        "loaded": [
            {
                **p.instance.manifest.model_dump(exclude={"config_schema"}),
                "tier": p.tier,
                "source": p.source,
                "capabilities": sorted(p.capabilities),
                "health": await p.instance.health(),
                "tag": rt.host_use.tag(p.id) or None,
                "refresh_schedule": rt.plugin_refresh.schedule(p.id) or None,
                "current_settings": rt.plugin_options.values(p.id),
            }
            for p in rt.plugins.plugins.values()
        ],
        "disabled": [
            {
                "id": i,
                "long_name": f.manifest.long_name,
                "version": f.manifest.version,
                "tier": f.tier,
                "source": f.source,
                "capabilities": sorted(f.manifest.capabilities),
                "author": f.manifest.author,
                "homepage": f.manifest.homepage,
                "source_url": f.manifest.source_url,
            }
            for i, f in rt.plugins.found.items()
            if i in rt.plugins.unwanted()
        ],
        "errors": [e.__dict__ for e in rt.plugins.errors],
    }


class TagRequest(BaseModel):
    tag: str | None  # null: claim no hosts


@router.put("/plugins/{plugin_id}/tag", dependencies=ADMIN)
async def set_plugin_tag(plugin_id: str, body: TagRequest, rt: RuntimeDep) -> dict[str, Any]:
    """The tag that claims hosts: those with it are used by the plugin."""
    if plugin_id not in rt.plugins.host_users():
        raise HTTPException(404, "plugin not found, or it does not use hosts")
    try:
        await rt.host_use.save_tag(plugin_id, body.tag or "")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"tag": rt.host_use.tag(plugin_id) or None}


class RefreshRequest(BaseModel):
    schedule: str | None  # crontab; null: along with the refresh of the hosts


@router.put("/plugins/{plugin_id}/refresh", dependencies=ADMIN)
async def set_plugin_refresh(
    plugin_id: str, body: RefreshRequest, rt: RuntimeDep
) -> dict[str, Any]:
    """When the plugin reads its data about the hosts again."""
    if plugin_id not in rt.plugin_refresh.users():
        raise HTTPException(404, "plugin not found, or it has nothing to refresh")
    try:
        await rt.plugin_refresh.save(plugin_id, body.schedule or "")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"schedule": rt.plugin_refresh.schedule(plugin_id) or None}


class IconRequest(BaseModel):
    icon: str | None  # such as mdi-router; null: the icon of the plugin itself


@router.put("/plugins/{plugin_id}/icon", dependencies=ADMIN)
async def set_plugin_icon(plugin_id: str, body: IconRequest, rt: RuntimeDep) -> dict[str, Any]:
    """The icon of a plugin, for all users."""
    if plugin_id not in rt.plugins.found:
        raise HTTPException(404, "plugin not found")
    try:
        await rt.plugin_icons.save(plugin_id, body.icon or "")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"icon": rt.plugin_icons.name(plugin_id) or None}


class PluginSettingsRequest(BaseModel):
    settings: dict[str, str | int | bool]  # those that are left out get their default


@router.put("/plugins/{plugin_id}/settings", dependencies=ADMIN)
async def set_plugin_settings(
    plugin_id: str, body: PluginSettingsRequest, rt: RuntimeDep
) -> dict[str, Any]:
    """The settings that the plugin itself has, see ``settings`` in its manifest."""
    loaded = rt.plugins.plugins.get(plugin_id)
    if loaded is None or not loaded.instance.manifest.settings:
        raise HTTPException(404, "plugin not found, or it has no settings of its own")
    try:
        await rt.plugin_options.save(plugin_id, body.settings)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"settings": rt.plugin_options.values(plugin_id)}


class EnabledRequest(BaseModel):
    enabled: bool


@router.put("/plugins/{plugin_id}/enabled", dependencies=ADMIN)
async def set_plugin_enabled(
    plugin_id: str, body: EnabledRequest, rt: RuntimeDep
) -> dict[str, bool]:
    """Enable or disable a plugin. Takes effect at once, and is kept after a restart."""
    if plugin_id not in rt.plugins.found:
        raise HTTPException(404, "plugin not found")
    try:
        await rt.plugin_switch.set(plugin_id, body.enabled)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"enabled": plugin_id in rt.plugins.plugins}


class SidebarRequest(BaseModel):
    shown: bool


@router.put("/plugins/{plugin_id}/sidebar", dependencies=ADMIN)
async def set_plugin_in_sidebar(
    plugin_id: str, body: SidebarRequest, rt: RuntimeDep
) -> dict[str, bool]:
    """Show the page of a plugin in the sidebar, or not. For all users."""
    if plugin_id not in rt.plugins.found:
        raise HTTPException(404, "plugin not found")
    try:
        await rt.plugin_switch.show(plugin_id, body.shown)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"shown": rt.plugin_switch.in_sidebar(plugin_id)}


class HostInfo(Host):
    ping_status: PingStatus | None = None  # null: not pinged
    access_status: AccessStatus  # last known: whether Majakka's own login works
    sudo_status: AccessStatus  # last known: the same for sudo, or administrator rights on Windows
    uptime: Uptime | None = None  # as last read, null: not read yet
    os: str | None = None  # name and version as last read, such as "Ubuntu 24.04"
    os_upgrade: str | None = None  # says which newer major version there is, null: none known
    os_support_ends: date | None = None  # its free security updates; null: not known
    needs_credentials: bool
    used_by: list[str]  # plugin ids: chosen on the host, or claimed by tag


def _info(rt: Runtime, host: Host) -> HostInfo:
    return HostInfo(
        **host.model_dump(),
        ping_status=rt.pings.status(host),
        access_status=rt.access.status(host),
        sudo_status=rt.access.sudo_status(host),
        uptime=rt.access.uptime(host),
        os=rt.access.os(host) or None,
        os_upgrade=rt.os_releases.upgrade(rt.access.os(host)) or None,
        os_support_ends=rt.os_releases.ends(rt.access.os(host), rt.access.os_edition(host)),
        needs_credentials=rt.inventory.needs_credentials(host),
        used_by=rt.host_use.plugins_for(host),
    )


@router.get("/hosts")
async def list_hosts(rt: RuntimeDep) -> list[HostInfo]:
    return [_info(rt, t) for t in rt.inventory.all()]


@router.get("/os-types")
async def os_types(rt: RuntimeDep) -> list[OSTypeSpec]:
    """The OS types a host can have, and the settings each one takes."""
    return list(rt.inventory.os_types.all().values())


@router.post("/hosts/refresh")
async def refresh_hosts(rt: RuntimeDep) -> dict[str, int]:
    await rt.inventory.refresh()
    count = len(rt.inventory.all())
    await rt.activity.record("inventory.refresh", detail={"hosts": count})
    return {"count": count}


@router.post("/hosts/test-access")
async def test_access(rt: RuntimeDep) -> dict[str, HostAccess]:
    """Sign in to every host that has a login, read its uptime and OS, and try sudo. Returns
    what this test found by host id. The hosts themselves show the last known state."""
    return await rt.access.test_all()


@router.post("/hosts/{host_id}/test-access")
async def test_host_access(host_id: str, rt: RuntimeDep) -> HostAccess:
    """The same for one host."""
    host = rt.inventory.get(host_id)
    if host is None:
        raise HTTPException(404, "host not found")
    if not rt.access.can_test(host):
        raise HTTPException(409, "there is no service account for this host")
    return await rt.access.test(host)


def _host_failure(exc: HostError) -> HTTPException:
    status = {HostNotFoundError: 404, HostConflictError: 409}.get(type(exc), 422)
    return HTTPException(status, str(exc))


@router.post("/hosts", status_code=201)
async def create_host(spec: HostSpec, rt: RuntimeDep, principal: PrincipalDep) -> HostInfo:
    """Define a host. Without an ``id``, one is made from the name. Only administrators can choose
    a Docker secret as a credential."""
    try:
        return _info(rt, await rt.inventory.create(spec, any_secret=principal.can_administer()))
    except HostError as exc:
        raise _host_failure(exc) from exc


@router.post("/hosts/tags")
async def change_tags(change: TagChange, rt: RuntimeDep) -> list[HostInfo]:
    """Add tags to several hosts, or remove them. If one of the hosts cannot be changed, none is.
    Returns the hosts whose tags changed."""
    try:
        return [_info(rt, h) for h in await rt.inventory.change_tags(change)]
    except HostError as exc:
        raise _host_failure(exc) from exc


@router.get("/hosts/{host_id}")
async def get_host(host_id: str, rt: RuntimeDep) -> HostInfo:
    host = rt.inventory.get(host_id)
    if host is None:
        raise HTTPException(404, "host not found")
    return _info(rt, host)


@router.get("/hosts/{host_id}/impact")
async def host_impact(host_id: str, rt: RuntimeDep) -> Impact:
    """What else stops when the host restarts, as far as plugins know."""
    host = rt.inventory.get(host_id)
    if host is None:
        raise HTTPException(404, "host not found")
    return await rt.impact.of(host)


@router.put("/hosts/{host_id}")
async def update_host(
    host_id: str, spec: HostSpec, rt: RuntimeDep, principal: PrincipalDep
) -> HostInfo:
    """Replace a host's settings. Secrets that are left out keep their value, unless the address,
    the port or the checks of the host change: then they have to be sent again. The
    id cannot change, and hosts supplied by a plugin are read-only."""
    try:
        saved = await rt.inventory.update(host_id, spec, any_secret=principal.can_administer())
        return _info(rt, saved)
    except HostError as exc:
        raise _host_failure(exc) from exc


@router.post("/hosts/{host_id}/bootstrap")
async def bootstrap_host(host_id: str, body: BootstrapRequest, rt: RuntimeDep) -> HostInfo:
    """Create a service account on the host with an administrator's login, which is
    used once and not stored. The host then uses the new account."""
    if rt.inventory.get(host_id) is None:
        raise HTTPException(404, "host not found")
    try:
        return _info(rt, await rt.bootstrap.run(host_id, body))
    except HostError as exc:
        raise _host_failure(exc) from exc


@router.delete("/hosts/{host_id}", status_code=204)
async def delete_host(host_id: str, rt: RuntimeDep) -> None:
    try:
        await rt.inventory.delete(host_id)
    except HostError as exc:
        raise _host_failure(exc) from exc


# ------------------------------------------------------------------ Windows domain accounts
class DomainAccountInfo(BaseModel):
    name: str
    domain: str
    hosts: list[str]  # ids


class PasswordChange(BaseModel):
    account: str  # DOMAIN\\user, as in the list
    password: str = Field(repr=False)


@router.get("/domain-accounts")
async def domain_accounts(rt: RuntimeDep) -> list[DomainAccountInfo]:
    """The Windows domain accounts that Majakka signs in with."""
    return [
        DomainAccountInfo(name=a.name, domain=a.domain, hosts=[h.id for h in a.hosts])
        for a in rt.domains.all()
    ]


@router.post("/domain-accounts/password")
async def change_domain_password(body: PasswordChange, rt: RuntimeDep) -> DomainAccountInfo:
    """Save the new password of an account for all hosts that use it, after trying it on one of
    them. This does not change it in the domain. Returns the hosts that have it now."""
    try:
        done = await rt.domains.change_password(body.account, body.password)
    except HostError as exc:
        raise _host_failure(exc) from exc
    domain = next((a.domain for a in rt.domains.all() if a.name == done.account), "")
    return DomainAccountInfo(name=done.account, domain=domain, hosts=[h.id for h in done.hosts])


# ------------------------------------------------------------------ SSH host keys
class TrustRequest(BaseModel):
    keys: list[str]  # "<type> <base64>", as returned by the scan


class ImportRequest(BaseModel):
    known_hosts: Annotated[str, Field(max_length=1_000_000)]


def _ssh_host(rt: Runtime, host_id: str) -> Host:
    host = rt.inventory.get(host_id)
    if host is None or host.connection.transport != "ssh":
        raise HTTPException(404, "host not found, or it does not use SSH")
    return host


@router.get("/host-keys")
async def list_host_keys(rt: RuntimeDep) -> list[dict[str, Any]]:
    fields = ("id", "host", "port", "algorithm", "fingerprint", "public_key", "added_at")
    return [{f: getattr(k, f) for f in fields} for k in await rt.host_keys.all()]


@router.post("/host-keys/import")
async def import_host_keys(req: ImportRequest, rt: RuntimeDep) -> dict[str, Any]:
    """Store keys in ``known_hosts`` format. They replace stored keys of the same type."""
    return asdict(await rt.host_keys.import_text(req.known_hosts, rt.inventory.all()))


@router.delete("/host-keys/{key_id}", status_code=204)
async def delete_host_key(key_id: int, rt: RuntimeDep) -> None:
    try:
        await rt.host_keys.delete(key_id)
    except HostKeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/hosts/{host_id}/host-keys/scan")
async def scan_host_keys(host_id: str, rt: RuntimeDep) -> list[dict[str, str]]:
    """The keys the host presents now, and whether they are trusted. Stores nothing."""
    host = _ssh_host(rt, host_id)
    try:
        offered = await rt.host_keys.scan(host)
    except HostKeyError as exc:
        raise HTTPException(502, str(exc)) from exc
    states = compare(offered, (await rt.host_keys.known(host))[0])
    return [{**asdict(k), "state": states[k.fingerprint].value} for k in offered]


@router.put("/hosts/{host_id}/host-keys", status_code=204)
async def trust_host_keys(host_id: str, req: TrustRequest, rt: RuntimeDep) -> None:
    """Trust exactly these keys for the host's address, in place of earlier ones."""
    host = _ssh_host(rt, host_id)
    try:
        await rt.host_keys.trust(*endpoint(host), [parse_key(k) for k in req.keys])
    except HostKeyError as exc:
        raise HTTPException(422, str(exc)) from exc


class JobRequest(BaseModel):
    kind: JobKind
    hosts: list[str]
    params: dict[str, Any] = {}


@router.post("/jobs", status_code=202)
async def create_job(req: JobRequest, rt: RuntimeDep, actor: ActorDep) -> dict[str, str]:
    job_id = await rt.jobs.submit(req.kind, req.hosts, req.params, actor)
    return {"job_id": job_id}


@router.get("/jobs")
async def list_jobs(
    rt: RuntimeDep, limit: Annotated[int, Query(ge=1)] = 50
) -> list[dict[str, Any]]:
    async with rt.db.session() as s:
        rows = (
            await s.execute(
                select(JobRecord).order_by(JobRecord.created_at.desc()).limit(min(limit, 500))
            )
        ).scalars()
        return [_job_dict(r) for r in rows]


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, rt: RuntimeDep) -> dict[str, Any]:
    async with rt.db.session() as s:
        rec = await s.get(JobRecord, job_id)
    if rec is None:
        raise HTTPException(404, "job not found")
    return _job_dict(rec)


# ------------------------------------------------------------------ workflows
@router.get("/actions")
async def list_actions(rt: RuntimeDep) -> list[dict[str, Any]]:
    """The actions that plugins offer as steps of a workflow."""
    return [
        {"plugin": a.plugin_id, "label": a.label, **a.spec.model_dump(exclude={"workflow"})}
        for a in rt.workflows.actions()
    ]


class WorkflowRun(BaseModel):
    """Values for the variables that the workflow asks for. Without one, its default counts."""

    model_config = ConfigDict(extra="forbid")

    variables: dict[str, str | int | bool | list[str] | None] = Field(default_factory=dict)


def _workflow_failure(exc: WorkflowError) -> HTTPException:
    return HTTPException(404 if isinstance(exc, WorkflowNotFoundError) else 422, str(exc))


@router.get("/workflows")
async def list_workflows(rt: RuntimeDep) -> list[Workflow]:
    return await rt.workflows.all()


@router.post("/workflows", status_code=201)
async def create_workflow(spec: WorkflowSpec, rt: RuntimeDep) -> Workflow:
    try:
        return await rt.workflows.create(spec)
    except WorkflowError as exc:
        raise _workflow_failure(exc) from exc


@router.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: str, rt: RuntimeDep) -> Workflow:
    try:
        return await rt.workflows.get(workflow_id)
    except WorkflowError as exc:
        raise _workflow_failure(exc) from exc


@router.put("/workflows/{workflow_id}")
async def update_workflow(workflow_id: str, spec: WorkflowSpec, rt: RuntimeDep) -> Workflow:
    try:
        return await rt.workflows.update(workflow_id, spec)
    except WorkflowError as exc:
        raise _workflow_failure(exc) from exc


@router.delete("/workflows/{workflow_id}", status_code=204)
async def delete_workflow(workflow_id: str, rt: RuntimeDep) -> None:
    try:
        await rt.workflows.delete(workflow_id)
    except WorkflowError as exc:
        raise _workflow_failure(exc) from exc


@router.post("/workflows/{workflow_id}/run", status_code=202)
async def run_workflow(
    workflow_id: str, rt: RuntimeDep, actor: ActorDep, body: WorkflowRun | None = None
) -> dict[str, str]:
    """Run the steps in order, as a job. After a step that fails, the rest is skipped, unless the
    step says to go on."""
    try:
        workflow = await rt.workflows.get(workflow_id)
        given = body.variables if body else {}
        return {"job_id": await rt.jobs.run_workflow(workflow, actor, given)}
    except WorkflowError as exc:
        raise _workflow_failure(exc) from exc


# ------------------------------------------------------------------ logs
async def _log_page(
    book: AuditLog | ActivityLog | ExceptionLog, entries: list[dict[str, Any]]
) -> dict[str, Any]:
    stats = await book.stats()
    return {
        "size_bytes": stats.size,
        "size_exact": stats.size_exact,
        "total_entries": stats.entries,
        "retention_days": await book.retention_days(),
        "entries": entries,
    }


def _entry(r: AuditRecord | ActivityRecord | ExceptionRecord) -> dict[str, Any]:
    fields = ("id", "at", "actor", "action", "subject", "outcome", "client", "detail")
    return {f: getattr(r, f) for f in fields}


@router.get("/activity")
async def list_activity(
    rt: RuntimeDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    before: int | None = None,
    area: str = "",
    q: str = "",
    host: str = "",
) -> dict[str, Any]:
    """What was done to hosts. Newest first; pass the last ``id`` as ``before`` for the
    next page. ``host`` is a host's id. Client addresses need operator."""
    rows = await rt.activity.entries(
        limit=limit,
        before=before,
        area=area,
        search=q,
        where=ActivityRecord.host_id == host if host else None,
    )
    entries = [{**_entry(r), "host_id": r.host_id, "job_id": r.job_id} for r in rows]
    if not principal.can_write():
        for e in entries:
            del e["client"]
    return await _log_page(rt.activity, entries)


@router.get("/exceptions")
async def list_exceptions(
    rt: RuntimeDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    before: int | None = None,
    area: str = "",
    q: str = "",
    host: str = "",
) -> dict[str, Any]:
    """Issues on hosts that someone accepted, or no longer accepts. Newest first; pass the last
    ``id`` as ``before`` for the next page. ``host`` is a host's id. Client addresses need
    operator."""
    rows = await rt.exceptions.entries(
        limit=limit,
        before=before,
        area=area,
        search=q,
        where=ExceptionRecord.host_id == host if host else None,
    )
    entries = [{**_entry(r), "host_id": r.host_id} for r in rows]
    if not principal.can_write():
        for e in entries:
            del e["client"]
    return await _log_page(rt.exceptions, entries)


@router.get("/audit")
async def list_audit(
    rt: RuntimeDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    before: int | None = None,
    area: str = "",
    q: str = "",
) -> dict[str, Any]:
    """Changes to Majakka, and sign-ins. Newest first; pass the last ``id`` as ``before``
    for the next page.

    Needs administrator: entries show usernames, addresses and failed sign-ins.
    """
    if not principal.can_administer():
        raise HTTPException(403, f"{Role.ADMINISTRATOR.label} access required")
    rows = await rt.audit.entries(limit=limit, before=before, area=area, search=q)
    return await _log_page(rt.audit, [_entry(r) for r in rows])


def _job_dict(r: JobRecord) -> dict[str, Any]:
    return {
        "id": r.id,
        "kind": r.kind,
        "status": r.status,
        "requested_by": r.requested_by,
        "params": r.params,
        "results": r.results,
        "error": r.error,
        "created_at": r.created_at,
        "started_at": r.started_at,
        "finished_at": r.finished_at,
    }
