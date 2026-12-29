"""What the results of finished jobs say about hosts: what was updated, and what failed.

Every way to run something keeps its results in its own form, see jobs.py: updates through a patch
provider, workflows, and actions that plugins started. Here they are the same.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from majakka.core.db import JobRecord
from majakka.core.jobs import JOB_KINDS, JobKind, job_title
from majakka.core.plugins.actions import ActionSpec

MAX_REASON = 300  # characters: the page of the job has all of it


class Patched(NamedTuple):
    host_id: str
    plugin_id: str
    what: str  # the name of the action


class Failure(NamedTuple):
    host_id: str | None  # None: it ran on no host, or on none yet
    plugin_id: str | None  # None: not known, or Majakka itself
    what: str
    reason: str


def _steps(job: JobRecord) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Each step as it was asked for, and what came of it."""
    asked = job.params.get("steps") or []
    yield from zip(asked, (job.results or {}).get("steps") or [], strict=False)


def patched(job: JobRecord, action: Callable[[str, str], ActionSpec | None]) -> Iterator[Patched]:
    """The hosts that the job installed updates on. ``action``: the spec of a plugin's action, by
    the ids of both. A simulation does not count, nor does a host where it failed."""
    if job.kind == JobKind.PATCH_APPLY:
        if job.params.get("dry_run") is not True:
            for host_id, r in (job.results or {}).items():
                if r.get("ok") and r.get("plugin"):
                    yield Patched(host_id, r["plugin"], JOB_KINDS[JobKind.PATCH_APPLY])
        return
    for step, result in _steps(job):
        if "plugin" not in step:  # a condition or a backup
            continue
        spec = action(step["plugin"], step["action"])
        # Those of the result have the variables of a workflow filled in.
        inputs = result.get("inputs") or step.get("inputs") or {}
        if spec and spec.patches and not spec.only_reads(inputs):
            for host_id, r in (result.get("hosts") or {}).items():
                if r.get("ok"):
                    yield Patched(host_id, step["plugin"], spec.name)


def failures(job: JobRecord) -> list[Failure]:
    """What failed in the job, by host. One without a host if that is all that is known."""
    found = []
    if job.kind in JOB_KINDS:
        for host_id, r in (job.results or {}).items():
            if not r.get("ok"):
                reason = r.get("error") or (r.get("result") or {}).get("error") or ""
                found.append(Failure(host_id, r.get("plugin"), job_title(job), _short(reason)))
    for step, result in _steps(job):
        outcomes: dict[str | None, dict[str, Any]] = dict(result.get("hosts") or {})
        if "outcome" in result:
            outcomes[None] = result["outcome"]
        for host, r in outcomes.items():
            if not r.get("ok"):
                name = result.get("name") or step.get("action") or ""
                found.append(
                    Failure(host, step.get("plugin"), name, _short(r.get("message") or ""))
                )
    return found or [Failure(None, None, job_title(job), _short(job.error or ""))]


def _short(reason: str) -> str:
    text = " ".join(reason.split())
    return text if len(text) <= MAX_REASON else f"{text[: MAX_REASON - 1]}…"
