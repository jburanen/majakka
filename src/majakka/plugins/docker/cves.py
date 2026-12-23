"""The CVEs in the images of containers, as Trivy finds them.

Trivy runs as a container on the host itself, with the Docker socket, so that it sees the images
there, also those that were built there and are in no registry. It looks at the packages of the
operating system in the image and at the libraries of programs in it (Python, Node.js, Go, Java
and more): the dependencies. Nothing is installed: Docker pulls the image of Trivy once, and
Trivy keeps its database of vulnerabilities in a volume of its own.
"""

from __future__ import annotations

import json
import shlex
from datetime import datetime
from enum import IntEnum
from typing import Any

from pydantic import BaseModel

TRIVY = "aquasec/trivy:0.58.1"
VOLUME = "majakka-trivy"  # where Trivy keeps its database on the host, between scans
SCHEDULE = "0 1 * * 0"  # at first: Sundays at 01:00
SCAN_TIMEOUT = 1800  # seconds for one image; the first scan also downloads the database
MAX_TITLE = 160


class Severity(IntEnum):
    """As Trivy says, from the vendor of the package, or else the NVD."""

    UNKNOWN = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4

    @property
    def word(self) -> str:
        return self.name.capitalize()


class Vulnerability(BaseModel):
    id: str  # CVE-2024-1234, or another id such as GHSA-... where there is no CVE
    package: str
    installed: str
    fixed: str = ""  # the versions that fix it, if any
    severity: Severity = Severity.UNKNOWN
    score: float | None = None  # CVSS
    title: str = ""
    kind: str = ""  # what has the package: "debian", "python-pkg", "gobinary", ...


class ImageScan(BaseModel):
    image: str  # as containers name it
    at: datetime
    found: list[Vulnerability] = []
    error: str = ""

    @property
    def worst(self) -> Severity | None:
        """None if nothing was found."""
        return max((v.severity for v in self.found), default=None)

    def ids(self) -> set[str]:
        return {v.id for v in self.found}


class HostScan(BaseModel):
    # When the last scan of all of the host's images ended. None if only some, of a project,
    # were scanned: the schedule of the host still counts from the last scan of all.
    at: datetime | None = None
    images: dict[str, ImageScan] = {}


def scan_command(image: str) -> str:
    return (
        "docker run --rm -v /var/run/docker.sock:/var/run/docker.sock:ro "
        f"-v {VOLUME}:/root/.cache/ {TRIVY} image --quiet --format json --scanners vuln "
        f"--timeout {SCAN_TIMEOUT // 60}m {shlex.quote(image)}"
    )


def _score(found: dict[str, Any]) -> float | None:
    """The CVSS score: of the NVD if it has one, or else of the vendor that set the severity."""
    cvss = found.get("CVSS") or {}
    if not isinstance(cvss, dict):
        return None
    order = ["nvd", str(found.get("SeveritySource", "")), *cvss]
    for source in order:
        about = cvss.get(source)
        if isinstance(about, dict):
            for key in ("V3Score", "V40Score", "V2Score"):
                value = about.get(key)
                if isinstance(value, int | float) and value > 0:
                    return float(value)
    return None


def parse_scan(image: str, output: str, at: datetime) -> ImageScan:
    """Trivy's JSON. Raises ValueError if it is not that."""
    try:
        report = json.loads(output)
    except json.JSONDecodeError as exc:
        raise ValueError("Trivy gave no report") from exc
    if not isinstance(report, dict):
        raise ValueError("Trivy gave no report")
    found: dict[tuple[str, str, str], Vulnerability] = {}
    for result in report.get("Results") or []:
        kind = str(result.get("Type", ""))
        for v in result.get("Vulnerabilities") or []:
            try:
                severity = Severity[str(v.get("Severity", "UNKNOWN")).upper()]
            except KeyError:
                severity = Severity.UNKNOWN
            item = Vulnerability(
                id=str(v.get("VulnerabilityID", "")),
                package=str(v.get("PkgName", "")),
                installed=str(v.get("InstalledVersion", "")),
                fixed=str(v.get("FixedVersion", "") or ""),
                severity=severity,
                score=_score(v),
                title=str(v.get("Title", "") or "")[:MAX_TITLE],
                kind=kind,
            )
            # The same package can be found twice, as in two layers: once is enough.
            found.setdefault((item.id, item.package, item.installed), item)
    return ImageScan(image=image, at=at, found=list(found.values()))


def failed(image: str, output: str, at: datetime) -> ImageScan:
    lines = [line for line in output.strip().splitlines() if line.strip()]
    why = lines[-1][:300] if lines else "no answer"
    return ImageScan(image=image, at=at, error=why)
