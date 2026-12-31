"""Texts that made a pattern try far too many ways to match."""

from __future__ import annotations

import re
import shutil
import subprocess
import time

import pytest

from majakka.core.plugins import pem
from majakka.plugins.nginx_ui import certs
from majakka.web import WEB_DIR

BLOCK = "-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n"


def test_certificates_without_an_end() -> None:
    start = time.perf_counter()
    with pytest.raises(ValueError):
        certs.read_upload([(b"-----BEGIN  -----" * certs.MAX_FILE)[: certs.MAX_FILE]])
    with pytest.raises(ValueError):
        pem("-----BEGIN CERTIFICATE-----" * 8000)
    assert time.perf_counter() - start < 2  # it was more than ten seconds


def test_trusted_certificates_are_found_as_before() -> None:
    assert pem(f"remark\n{BLOCK}{BLOCK}") == BLOCK * 2
    assert pem(BLOCK.replace("\n", " ")) == BLOCK  # pasted on one line
    assert pem(f"-----BEGIN CERTIFICATE-----\nQU\n{BLOCK}") == BLOCK  # one that was cut off


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_pasted_svgs() -> None:
    text = (WEB_DIR / "static" / "icons.js").read_text(encoding="utf-8")
    found = re.search(r"const isSvg = .*;", text)
    assert found
    script = f"""{found[0]}
    const marked = " <?xml version='1.0'?>\\n<!-- a - b -- c -->\\n<!----><svg x='1'>";
    const yes = ["<svg>", marked, "<SVG >"];
    const no = ["", "<svgx>", "<!-- <svg> -->", "<p><svg>", "<!--" + "--><!--".repeat(5000)];
    if (!yes.every(isSvg) || no.some(isSvg)) process.exit(1);"""
    subprocess.run(["node", "-e", script], check=True, timeout=20)
