"""Unit tests for owner_id module: owner_key, owner_id without key, is_owner_id, is_address."""

import pytest
from wizard_api import owner_id


@pytest.fixture(autouse=True)
def clear_env(monkeypatch):
    for name in ("WIZARD_PSEUDONYM_KEY", "NEXT_SERVER_ACTIONS_ENCRYPTION_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_owner_key_returns_none_when_neither_env_var_is_set():
    assert owner_id.owner_key() is None


def test_owner_key_ignores_empty_or_whitespace_only_values(monkeypatch):
    monkeypatch.setenv("WIZARD_PSEUDONYM_KEY", "   ")
    monkeypatch.setenv("NEXT_SERVER_ACTIONS_ENCRYPTION_KEY", "")
    assert owner_id.owner_key() is None


def test_owner_key_strips_surrounding_whitespace(monkeypatch):
    monkeypatch.setenv("WIZARD_PSEUDONYM_KEY", "  mykey  ")
    assert owner_id.owner_key() == "mykey"


def test_owner_key_prefers_wizard_pseudonym_key_over_encryption_key(monkeypatch):
    monkeypatch.setenv("WIZARD_PSEUDONYM_KEY", "first")
    monkeypatch.setenv("NEXT_SERVER_ACTIONS_ENCRYPTION_KEY", "second")
    assert owner_id.owner_key() == "first"


def test_owner_key_falls_back_to_encryption_key_when_first_is_unset(monkeypatch):
    monkeypatch.setenv("NEXT_SERVER_ACTIONS_ENCRYPTION_KEY", "fallback")
    assert owner_id.owner_key() == "fallback"


def test_owner_key_falls_back_to_encryption_key_when_first_is_blank(monkeypatch):
    monkeypatch.setenv("WIZARD_PSEUDONYM_KEY", "  ")
    monkeypatch.setenv("NEXT_SERVER_ACTIONS_ENCRYPTION_KEY", "fallback")
    assert owner_id.owner_key() == "fallback"


# printf 'gaik-wizard-owner-id-v1:user@example.com' | shasum -a 256, first 32 chars
UNSALTED_OWNER_ID = "o_7a5012aea9ff54b967e3881b85faf32e"


def test_owner_id_without_key_uses_plain_sha256():
    assert owner_id.owner_id("User@Example.com", None) == UNSALTED_OWNER_ID


def test_owner_id_with_empty_string_key_uses_plain_sha256():
    assert owner_id.owner_id("User@Example.com", "") == UNSALTED_OWNER_ID


def test_owner_id_without_key_differs_from_keyed_id():
    address = "Alice.Example@Example.test"
    keyed = owner_id.owner_id(address, "key-one")
    unkeyed = owner_id.owner_id(address, None)
    assert unkeyed != keyed


def test_owner_id_without_key_normalises_case_and_whitespace():
    a = owner_id.owner_id("  Alice.Example@Example.test  ", None)
    b = owner_id.owner_id("alice.example@example.test", None)
    assert a == b


def test_is_owner_id_accepts_real_owner_id_output():
    oid = owner_id.owner_id("test@example.com", "k")
    assert owner_id.is_owner_id(oid) is True


def test_is_owner_id_rejects_uppercase_hex():
    assert owner_id.is_owner_id("o_" + "A" * 32) is False


def test_is_owner_id_rejects_31_hex_chars():
    assert owner_id.is_owner_id("o_" + "a" * 31) is False


def test_is_owner_id_rejects_33_hex_chars():
    assert owner_id.is_owner_id("o_" + "a" * 33) is False


def test_is_owner_id_rejects_missing_prefix():
    assert owner_id.is_owner_id("a" * 32) is False


def test_is_owner_id_rejects_trailing_newline():
    assert owner_id.is_owner_id("o_" + "a" * 32 + "\n") is False


def test_is_owner_id_rejects_email_address():
    assert owner_id.is_owner_id("user@example.com") is False


def test_is_address_is_false_for_string_without_at_sign():
    assert owner_id.is_address("no-at-sign-here") is False
