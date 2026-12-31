"""SAML end to end: a signed assertion is accepted, a tampered one is not.

Needs python3-saml and the native xmlsec library, so it runs in the Docker
image (``scripts/deploy-dev.sh build``, and CI) and is skipped elsewhere. With
``MAJAKKA_TEST_SAML`` set it is never skipped.
"""

from __future__ import annotations

import base64
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

if not os.environ.get("MAJAKKA_TEST_SAML"):
    pytest.importorskip("onelogin.saml2.auth")

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from onelogin.saml2.auth import OneLogin_Saml2_Auth
from onelogin.saml2.utils import OneLogin_Saml2_Utils

from majakka.core.auth.models import RoleMapping
from majakka.core.auth.providers import ProviderType
from majakka.core.auth.providers.saml import (
    SamlConfig,
    build_settings,
    identity_from_assertion,
    request_data,
    sp_urls,
)

BASE_URL = "https://majakka.example.lan"
IDP_ENTITY = "https://idp.example.lan/saml"
GROUPS = "http://schemas.xmlsoap.org/claims/Group"


def _keypair() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "idp.example.lan")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return key_pem, cert.public_bytes(serialization.Encoding.PEM).decode()


def _response(
    key_pem: str, cert_pem: str, group: str = "Lab Admins", asked: str = "", id_: str = "_a1"
) -> str:
    irt = f' InResponseTo="{asked}"' if asked else ""
    urls = sp_urls(BASE_URL, 1)
    now = datetime.now(UTC)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    issue, later = now.strftime(fmt), (now + timedelta(minutes=5)).strftime(fmt)
    assertion = f"""<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{id_}" Version="2.0" IssueInstant="{issue}">
<saml:Issuer>{IDP_ENTITY}</saml:Issuer>
<saml:Subject><saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified">alice@example.lan</saml:NameID>
<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer"><saml:SubjectConfirmationData NotOnOrAfter="{later}" Recipient="{urls["acs"]}"{irt}/></saml:SubjectConfirmation></saml:Subject>
<saml:Conditions NotBefore="{issue}" NotOnOrAfter="{later}"><saml:AudienceRestriction><saml:Audience>{urls["entity_id"]}</saml:Audience></saml:AudienceRestriction></saml:Conditions>
<saml:AuthnStatement AuthnInstant="{issue}" SessionIndex="_s1"><saml:AuthnContext><saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:Password</saml:AuthnContextClassRef></saml:AuthnContext></saml:AuthnStatement>
<saml:AttributeStatement><saml:Attribute Name="{GROUPS}"><saml:AttributeValue>{group}</saml:AttributeValue></saml:Attribute></saml:AttributeStatement>
</saml:Assertion>"""
    signed = OneLogin_Saml2_Utils.add_sign(assertion, key_pem, cert_pem).decode()
    signed = signed.replace('<?xml version="1.0"?>', "").strip()
    return f"""<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" ID="_r1" Version="2.0" IssueInstant="{issue}" Destination="{urls["acs"]}"{irt}>
<saml:Issuer xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">{IDP_ENTITY}</saml:Issuer>
<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>
{signed}
</samlp:Response>"""


def _process(xml: str, cert_pem: str) -> OneLogin_Saml2_Auth:
    cfg = SamlConfig(
        idp_entity_id=IDP_ENTITY, idp_sso_url="https://idp.example.lan/sso", idp_x509_cert=cert_pem
    )
    settings = build_settings(cfg, "", BASE_URL, 1)
    post = {"SAMLResponse": base64.b64encode(xml.encode()).decode()}
    auth = OneLogin_Saml2_Auth(request_data(BASE_URL, "/auth/saml/1/acs", {}, post), settings)
    auth.process_response(request_id=None)
    return auth


def test_signed_assertion_accepted() -> None:
    key, cert = _keypair()
    auth = _process(_response(key, cert), cert)
    assert auth.get_errors() == [], auth.get_last_error_reason()
    assert auth.is_authenticated()
    ident = identity_from_assertion(SamlConfig(), auth.get_nameid(), auth.get_attributes())
    assert ident is not None
    assert ident.username == "alice@example.lan" and ident.groups == ["Lab Admins"]


def test_tampered_assertion_rejected() -> None:
    key, cert = _keypair()
    xml = _response(key, cert).replace(">Lab Admins<", ">Domain Admins<")
    auth = _process(xml, cert)
    assert not auth.is_authenticated()
    assert auth.get_errors()


def test_wrong_idp_certificate_rejected() -> None:
    key, cert = _keypair()
    _, other_cert = _keypair()
    auth = _process(_response(key, cert), other_cert)
    assert not auth.is_authenticated()


def _login_method(client: TestClient, cert: str, **config: Any) -> None:
    auth = client.app.state.runtime.auth  # type: ignore[attr-defined]
    auth.public_url = BASE_URL
    rec = client.portal.call(  # type: ignore[union-attr]
        lambda: auth.save_provider(
            None,
            type_=ProviderType.SAML,
            name="IdP",
            preset=None,
            enabled=True,
            config={
                "idp_entity_id": IDP_ENTITY,
                "idp_sso_url": "https://idp.example.lan/sso",
                "idp_x509_cert": cert,
                **config,
            },
            new_secrets={},
            mapping=RoleMapping(administrator_groups=["Lab Admins"]),
        )
    )
    assert rec.id == 1  # as _response() has it
    client.base_url = BASE_URL  # type: ignore[assignment]


def _start(client: TestClient) -> str:
    """Go to the identity provider: the id of the request."""
    r = client.get("/auth/saml/1/login", follow_redirects=False)
    query = parse_qs(urlsplit(r.headers["location"]).query)
    return (
        str(OneLogin_Saml2_Utils.decode_base64_and_inflate(query["SAMLRequest"][0]))
        .split('ID="')[1]
        .split('"')[0]
    )


def _signs_in(client: TestClient, xml: str) -> bool:
    post = {"SAMLResponse": base64.b64encode(xml.encode()).decode()}
    client.post("/auth/saml/1/acs", data=post, follow_redirects=False)
    return client.get("/api/auth/me").status_code == 200


def test_only_the_browser_that_asked_signs_in_and_once(setup_client: TestClient) -> None:
    c = setup_client
    key, cert = _keypair()
    _login_method(c, cert)
    asked = _start(c)
    xml = _response(key, cert, asked=asked, id_="_b1")
    own = dict(c.cookies)
    c.cookies.clear()
    assert not _signs_in(c, xml)  # another browser
    for name, value in own.items():
        c.cookies.set(name, value, path="/")
    assert not _signs_in(c, _response(key, cert, id_="_b2"))  # it names no request
    c.cookies.clear()
    for name, value in own.items():
        c.cookies.set(name, value, path="/")
    assert _signs_in(c, xml)
    c.cookies.clear()
    for name, value in own.items():
        c.cookies.set(name, value, path="/")
    assert not _signs_in(c, xml)  # the same one again


def test_unasked_sign_in_only_if_allowed(setup_client: TestClient) -> None:
    c = setup_client
    key, cert = _keypair()
    _login_method(c, cert, allow_unsolicited=True)
    xml = _response(key, cert, id_="_c1")
    assert _signs_in(c, xml)
    c.cookies.clear()
    assert not _signs_in(c, xml)


def test_sp_metadata_is_valid() -> None:
    _, cert = _keypair()
    cfg = SamlConfig(
        idp_entity_id=IDP_ENTITY, idp_sso_url="https://idp.example.lan/sso", idp_x509_cert=cert
    )
    from onelogin.saml2.settings import OneLogin_Saml2_Settings

    s = OneLogin_Saml2_Settings(build_settings(cfg, "", BASE_URL, 1), sp_validation_only=True)
    metadata = s.get_sp_metadata()
    assert s.validate_metadata(metadata) == []
    text = metadata.decode() if isinstance(metadata, bytes) else metadata
    assert sp_urls(BASE_URL, 1)["acs"] in text
