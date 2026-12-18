from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from majakka import __version__
from majakka.api.deps import current_actor, get_runtime
from majakka.core.auth.models import Principal
from majakka.core.db import JobRecord
from majakka.core.jobs import JobKind
from majakka.core.models import Target
from majakka.core.plugins.base import PLUGIN_API_VERSION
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
            }
            for p in rt.plugins.plugins.values()
        ],
        "errors": [e.__dict__ for e in rt.plugins.errors],
    }


@router.get("/targets")
async def list_targets(rt: RuntimeDep) -> list[Target]:
    return rt.inventory.all()


@router.post("/targets/refresh")
async def refresh_targets(rt: RuntimeDep) -> dict[str, int]:
    await rt.inventory.refresh()
    return {"count": len(rt.inventory.all())}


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
