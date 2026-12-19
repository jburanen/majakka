from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from majakka import __version__
from majakka.api.deps import current_actor, get_runtime
from majakka.core.auth.models import Principal, Role
from majakka.core.bootstrap import BootstrapRequest
from majakka.core.db import JobRecord
from majakka.core.host_keys import (
    HostKeyError,
    compare,
    endpoint,
    parse_key,
)
from majakka.core.inventory import (
    TargetConflictError,
    TargetError,
    TargetNotFoundError,
    TargetSpec,
)
from majakka.core.jobs import JobKind
from majakka.core.models import Target
from majakka.core.ping import PingStatus
from majakka.core.plugins.base import PLUGIN_API_VERSION
from majakka.core.plugins.kinds import TargetKindSpec
from majakka.core.runtime import Runtime
from majakka.web.security import authorize_api

# Unauthenticated: container health checks only.
public_router = APIRouter(prefix="/api")
# Everything else: GET needs read-only, other methods need read-write.
router = APIRouter(prefix="/api", dependencies=[Depends(authorize_api)])
RuntimeDep = Annotated[Runtime, Depends(get_runtime)]
ActorDep = Annotated[str, Depends(current_actor)]
PrincipalDep = Annotated[Principal, Depends(authorize_api)]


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
                "source": p.source,
                "capabilities": sorted(p.capabilities),
                "health": await p.instance.health(),
                "target_tags": rt.target_use.tags(p.id),
            }
            for p in rt.plugins.plugins.values()
        ],
        "errors": [e.__dict__ for e in rt.plugins.errors],
    }


class TagsRequest(BaseModel):
    tags: list[str]


@router.put("/plugins/{plugin_id}/target-tags")
async def set_target_tags(plugin_id: str, body: TagsRequest, rt: RuntimeDep) -> dict[str, Any]:
    """Targets with one of these tags are used by the plugin."""
    if plugin_id not in rt.plugins.target_users():
        raise HTTPException(404, "plugin not found, or it does not use targets")
    try:
        await rt.target_use.save_tags(plugin_id, body.tags)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"tags": rt.target_use.tags(plugin_id)}


class TargetInfo(Target):
    ping_status: PingStatus | None = None  # null: not pinged
    needs_credentials: bool
    used_by: list[str]  # plugin ids: chosen on the target, or because of a tag


def _info(rt: Runtime, target: Target) -> TargetInfo:
    return TargetInfo(
        **target.model_dump(),
        ping_status=rt.pings.status(target),
        needs_credentials=rt.inventory.needs_credentials(target),
        used_by=rt.target_use.plugins_for(target),
    )


@router.get("/targets")
async def list_targets(rt: RuntimeDep) -> list[TargetInfo]:
    return [_info(rt, t) for t in rt.inventory.all()]


@router.get("/target-kinds")
async def target_kinds(rt: RuntimeDep) -> list[TargetKindSpec]:
    """The kinds a target can have, and the settings each one takes."""
    return list(rt.inventory.kinds.all().values())


@router.post("/targets/refresh")
async def refresh_targets(rt: RuntimeDep) -> dict[str, int]:
    await rt.inventory.refresh()
    count = len(rt.inventory.all())
    await rt.audit.record("inventory.refreshed", targets=count)
    return {"count": count}


def _target_failure(exc: TargetError) -> HTTPException:
    status = {TargetNotFoundError: 404, TargetConflictError: 409}.get(type(exc), 422)
    return HTTPException(status, str(exc))


@router.post("/targets", status_code=201)
async def create_target(spec: TargetSpec, rt: RuntimeDep) -> TargetInfo:
    """Define a target. Without an ``id``, one is made from the name."""
    try:
        return _info(rt, await rt.inventory.create(spec))
    except TargetError as exc:
        raise _target_failure(exc) from exc


@router.get("/targets/{target_id}")
async def get_target(target_id: str, rt: RuntimeDep) -> TargetInfo:
    target = rt.inventory.get(target_id)
    if target is None:
        raise HTTPException(404, "target not found")
    return _info(rt, target)


@router.put("/targets/{target_id}")
async def update_target(target_id: str, spec: TargetSpec, rt: RuntimeDep) -> TargetInfo:
    """Replace a target's settings. Secrets that are left out keep their value. The
    id cannot change, and targets supplied by a plugin are read-only."""
    try:
        return _info(rt, await rt.inventory.update(target_id, spec))
    except TargetError as exc:
        raise _target_failure(exc) from exc


@router.post("/targets/{target_id}/bootstrap")
async def bootstrap_target(target_id: str, body: BootstrapRequest, rt: RuntimeDep) -> TargetInfo:
    """Create a service account on the target with an administrator's login, which is
    used once and not stored. The target then uses the new account."""
    if rt.inventory.get(target_id) is None:
        raise HTTPException(404, "target not found")
    try:
        return _info(rt, await rt.bootstrap.run(target_id, body))
    except TargetError as exc:
        raise _target_failure(exc) from exc


@router.delete("/targets/{target_id}", status_code=204)
async def delete_target(target_id: str, rt: RuntimeDep) -> None:
    try:
        await rt.inventory.delete(target_id)
    except TargetError as exc:
        raise _target_failure(exc) from exc


# ------------------------------------------------------------------ SSH host keys
class TrustRequest(BaseModel):
    keys: list[str]  # "<type> <base64>", as returned by the scan


class ImportRequest(BaseModel):
    known_hosts: Annotated[str, Field(max_length=1_000_000)]


def _ssh_target(rt: Runtime, target_id: str) -> Target:
    target = rt.inventory.get(target_id)
    if target is None or target.connection.transport != "ssh":
        raise HTTPException(404, "target not found, or it does not use SSH")
    return target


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


@router.post("/targets/{target_id}/host-keys/scan")
async def scan_host_keys(target_id: str, rt: RuntimeDep) -> list[dict[str, str]]:
    """The keys the target presents now, and whether they are trusted. Stores nothing."""
    target = _ssh_target(rt, target_id)
    try:
        offered = await rt.host_keys.scan(target)
    except HostKeyError as exc:
        raise HTTPException(502, str(exc)) from exc
    states = compare(offered, (await rt.host_keys.known(target))[0])
    return [{**asdict(k), "state": states[k.fingerprint].value} for k in offered]


@router.put("/targets/{target_id}/host-keys", status_code=204)
async def trust_host_keys(target_id: str, req: TrustRequest, rt: RuntimeDep) -> None:
    """Trust exactly these keys for the target's address, in place of earlier ones."""
    target = _ssh_target(rt, target_id)
    try:
        await rt.host_keys.trust(*endpoint(target), [parse_key(k) for k in req.keys])
    except HostKeyError as exc:
        raise HTTPException(422, str(exc)) from exc


class JobRequest(BaseModel):
    kind: JobKind
    targets: list[str]
    params: dict[str, Any] = {}


@router.post("/jobs", status_code=202)
async def create_job(req: JobRequest, rt: RuntimeDep, actor: ActorDep) -> dict[str, str]:
    job_id = await rt.jobs.submit(req.kind, req.targets, req.params, actor)
    return {"job_id": job_id}


@router.get("/jobs")
async def list_jobs(rt: RuntimeDep, limit: int = 50) -> list[dict[str, Any]]:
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


@router.get("/audit")
async def list_audit(
    rt: RuntimeDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    before: int | None = None,
    category: str = "",
    q: str = "",
) -> dict[str, Any]:
    """Newest first; pass the last ``id`` as ``before`` for the next page.

    Needs read-write: entries show usernames, addresses and failed sign-ins.
    """
    if principal.role_for() < Role.READ_WRITE:
        raise HTTPException(403, f"{Role.READ_WRITE.label} access required")
    stats = await rt.audit.stats()
    rows = await rt.audit.entries(limit=limit, before=before, category=category, search=q)
    return {
        "size_bytes": stats.size,
        "size_exact": stats.size_exact,
        "total_entries": stats.entries,
        "retention_days": await rt.audit.retention_days(),
        "entries": [
            {
                "id": r.id,
                "at": r.at,
                "actor": r.actor,
                "action": r.action,
                "subject": r.subject,
                "outcome": r.outcome,
                "client": r.client,
                "detail": r.detail,
            }
            for r in rows
        ],
    }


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
