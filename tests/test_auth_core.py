from __future__ import annotations

import time
from pathlib import Path

import pytest

from majakka.core.auth.models import Principal, Role, RoleMapping
from majakka.core.auth.passwords import hash_password, validate_password, verify_password
from majakka.core.auth.providers.oidc import OidcConfig, identity_from_claims
from majakka.core.auth.providers.saml import SPEC as SAML_SPEC
from majakka.core.auth.providers.saml import (
    SamlConfig,
    UsedAssertions,
    identity_from_assertion,
    is_answer,
)
from majakka.core.auth.service import LoginThrottle
from majakka.core.secrets import SecretStore, SecretVault, load_master_key

# ------------------------------------------------------------------ roles


def test_higher_role_wins() -> None:
    m = RoleMapping(read_only_groups=["Staff"], administrator_groups=["Lab Admins"])
    assert m.resolve(["staff", "lab admins"]) is Role.ADMINISTRATOR
    assert m.resolve(["STAFF"]) is Role.READ_ONLY
    assert m.resolve(["guests"]) is Role.NONE
    assert m.resolve([]) is Role.NONE


def test_operator_is_between_the_others() -> None:
    m = RoleMapping(
        read_only_groups=["staff"], operator_groups=["ops"], administrator_groups=["admins"]
    )
    assert m.resolve(["staff", "ops"]) is Role.OPERATOR
    assert m.resolve(["ops", "admins"]) is Role.ADMINISTRATOR


def test_mapping_saved_as_read_write_is_for_administrators() -> None:
    m = RoleMapping.model_validate({"read_only_groups": [], "read_write_groups": ["admins"]})
    assert m.resolve(["admins"]) is Role.ADMINISTRATOR
    assert "read_write_groups" not in m.model_dump()
    assert Role(20) is Role.ADMINISTRATOR  # what the database has for read-write


def test_group_dn_or_cn_matches() -> None:
    m = RoleMapping(administrator_groups=["CN=Lab Admins,OU=Groups,DC=example,DC=lan"])
    assert m.resolve(["cn=lab admins,ou=groups,dc=example,dc=lan"]) is Role.ADMINISTRATOR


def test_principal_permissions() -> None:
    ro = Principal(username="a", role=Role.READ_ONLY, provider="local")
    rw = Principal(username="b", role=Role.ADMINISTRATOR, provider="local")
    assert ro.can_read() and not ro.can_write()
    assert rw.can_read() and rw.can_write("apt") and rw.can_administer()
    op = Principal(username="c", role=Role.OPERATOR, provider="local")
    assert op.can_read() and op.can_write("apt") and not op.can_administer()


# ------------------------------------------------------------------ passwords


def test_password_hashing() -> None:
    h = hash_password("a-long-password-123")
    assert verify_password(h, "a-long-password-123")
    assert not verify_password(h, "wrong")
    assert not verify_password(None, "anything")
    assert validate_password("short") is not None
    assert validate_password("long enough password") is None


def test_throttle_locks_after_failures() -> None:
    t = LoginThrottle(max_failures=3, window=60, lockout=60)
    for _ in range(3):
        assert not t.locked("bob", "198.51.100.7")
        t.failure("bob", "198.51.100.7")
    assert t.locked("bob", "198.51.100.7")
    assert t.locked("bob", "198.51.100.8")  # per-username lock
    assert not t.locked("carol", "198.51.100.8")


def test_throttle_forgets_old_names() -> None:
    t = LoginThrottle(max_failures=1, window=0.05, lockout=0.05)
    for n in range(50):
        t.failure(f"made-up-{n}", "198.51.100.7")
    time.sleep(0.15)
    t.failure("bob", "198.51.100.8")
    assert set(t._failures) | set(t._locked_until) == {"u:bob", "c:198.51.100.8"}


def test_saml_response_must_answer_this_browser() -> None:
    cfg = SamlConfig()
    assert is_answer(cfg, "_r1", "_r1")
    assert not is_answer(cfg, None, "_r1")  # no request cookie
    assert not is_answer(cfg, "_r1", None)  # the response names no request
    assert not is_answer(cfg, None, None)
    unasked = SamlConfig(allow_unsolicited=True)
    assert is_answer(unasked, None, None)
    assert not is_answer(unasked, "_r1", "_r2")


def test_saml_assertion_counts_once() -> None:
    used = UsedAssertions()
    until = time.time() + 60
    assert used.use(1, "_a1", until)
    assert not used.use(1, "_a1", until)
    assert used.use(2, "_a1", until)  # another login method
    assert not used.use(1, None, until)


# ------------------------------------------------------------------ vault


def test_vault_roundtrip_and_store_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAJAKKA_SECRET_KEY", raising=False)
    key = load_master_key(tmp_path / "secrets", tmp_path)  # generated into data dir
    assert (tmp_path / ".secret_key").is_file()
    assert load_master_key(tmp_path / "secrets", tmp_path) == key  # stable

    vault = SecretVault(tmp_path / "vault", key)
    vault.put("auth.provider.1.bind_password", "hunter2-but-longer")
    raw = (tmp_path / "vault" / "auth.provider.1.bind_password.enc").read_bytes()
    assert b"hunter2" not in raw  # encrypted at rest

    store = SecretStore(tmp_path / "secrets", vault)
    assert store.get("auth.provider.1.bind_password").reveal() == "hunter2-but-longer"
    other = SecretVault(tmp_path / "vault", b"another-master-key-" + b"y" * 32)
    with pytest.raises(ValueError, match="cannot be decrypted"):
        other.get("auth.provider.1.bind_password")
    with pytest.raises(ValueError):
        vault.put("../escape", "x")


# ------------------------------------------------------------------ OIDC / SAML mapping


def test_oidc_claims() -> None:
    cfg = OidcConfig(
        discovery_url="https://idp.example.lan/.well-known/openid-configuration",
        client_id="majakka",
        groups_claim="realm_access.roles",
        scopes="profile",
    )
    assert cfg.scopes.startswith("openid")
    ident = identity_from_claims(
        cfg,
        {
            "sub": "123",
            "preferred_username": "alice",
            "name": "Alice",
            "realm_access": {"roles": ["lab-admins"]},
        },
    )
    assert ident is not None
    assert ident.username == "alice" and ident.groups == ["lab-admins"]
    single = identity_from_claims(
        cfg.model_copy(update={"groups_claim": "groups"}), {"sub": "9", "groups": "ops"}
    )
    assert single is not None and single.username == "9" and single.groups == ["ops"]


def test_saml_assertion_mapping() -> None:
    cfg = SamlConfig()
    ident = identity_from_assertion(
        cfg,
        "alice@example.lan",
        {"http://schemas.xmlsoap.org/claims/Group": ["Lab Admins", "Staff"]},
    )
    assert ident is not None
    assert ident.username == "alice@example.lan"
    assert ident.groups == ["Lab Admins", "Staff"]
    assert identity_from_assertion(cfg, None, {}) is None


def test_session_expiry_field() -> None:
    p = Principal(username="a", role=Role.READ_ONLY, provider="local", auth_time=time.time() - 10)
    assert p.auth_time < time.time()


@pytest.mark.parametrize(
    ("preset_id", "groups_attr"),
    [
        ("authentik", "http://schemas.xmlsoap.org/claims/Group"),
        ("entra_id", "http://schemas.microsoft.com/ws/2008/06/identity/claims/groups"),
    ],
)
def test_saml_presets(preset_id: str, groups_attr: str) -> None:
    preset = SAML_SPEC.preset(preset_id)
    assert preset.id == preset_id
    cfg = SamlConfig.model_validate(preset.values)
    assert cfg.groups_attribute == groups_attr
    assert cfg.username_attribute  # both presets read the username from an attribute
    ident = identity_from_assertion(
        cfg, "ignored", {cfg.username_attribute: ["alice"], groups_attr: ["lab-admins"]}
    )
    assert ident is not None
    assert (ident.username, ident.groups) == ("alice", ["lab-admins"])
