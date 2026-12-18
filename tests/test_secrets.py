from pathlib import Path

import pytest

from majakka.core.secrets import SecretNotFoundError, SecretStore


def test_file_secret_and_redaction(tmp_path: Path) -> None:
    (tmp_path / "token").write_text("s3cret\n")
    v = SecretStore(tmp_path).get("token")
    assert v.reveal() == "s3cret"
    assert "s3cret" not in repr(v) and "s3cret" not in str(v)


def test_env_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAJAKKA_SECRET_API_TOKEN", "abc")
    assert SecretStore(tmp_path).get("api-token").reveal() == "abc"


def test_missing_and_traversal(tmp_path: Path) -> None:
    store = SecretStore(tmp_path)
    with pytest.raises(SecretNotFoundError):
        store.get("nope")
    with pytest.raises(ValueError):
        store.get("../etc/passwd")
