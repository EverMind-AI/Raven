"""Unit tests for ``raven.config.update_providers`` — the provider write path."""

from __future__ import annotations

import dataclasses
import functools
import json
import stat
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from raven.config.update_providers import (
    _oauth_token_path,
    add_provider_endpoint,
    add_provider_model,
    copilot_token_dir,
    get_provider_config,
    lend_provider_credentials,
    list_provider_endpoints,
    list_providers,
    provider_field_specs,
    remove_provider_endpoint,
    remove_provider_model,
    reset_provider,
    set_provider_fields,
)
from raven.config.update_providers import test_provider as probe_provider
from raven.providers.registry import PROVIDERS as _PROVIDERS
from tests._tls import OpenAIModels, connect_proxy, https_endpoint, keep_loopback_off_proxies, private_ca

# The real probe, kept from module import time: the `_no_provider_probe`
# autouse fixture replaces the module attribute in every test, and the two
# tls_verify tests below want the real network path with no `transport` -- the
# only shape under which the client's `verify` knob applies.
_REAL_PROBE = probe_provider.__globals__["_probe_models_endpoint"]


def _restore_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    import raven.config.update_providers as u

    monkeypatch.setattr(u, "_probe_models_endpoint", _REAL_PROBE)


@pytest.fixture
def cfg_path(tmp_path: Path) -> Path:
    """Sandboxed config path; the real ``~/.raven/config.json`` is never touched."""
    return tmp_path / "config.json"


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# set_provider_fields
# ---------------------------------------------------------------------------


def test_set_api_key_for_simple_provider(cfg_path: Path) -> None:
    set_provider_fields("openrouter", {"api_key": "sk-or-v1-abc"}, config_path=cfg_path)

    section = _read(cfg_path)["providers"]["openrouter"]
    assert section["apiKey"] == "sk-or-v1-abc"


def test_setting_a_literal_key_supersedes_an_env_reference(cfg_path: Path) -> None:
    """``apiKey`` and ``apiKeyEnv`` are mutually exclusive; the write just made wins.

    Without this, `provider set --api-key` on an ``apiKeyEnv`` section would
    hit the both-set validator and fail -- or write a section the next load
    rejects, taking the whole config file down with it.
    """
    from raven.config.schema import Config

    set_provider_fields("openrouter", {"api_key_env": "OPENROUTER_KEY"}, config_path=cfg_path)
    assert _read(cfg_path)["providers"]["openrouter"]["apiKeyEnv"] == "OPENROUTER_KEY"

    set_provider_fields("openrouter", {"api_key": "sk-literal"}, config_path=cfg_path)
    section = _read(cfg_path)["providers"]["openrouter"]
    assert section["apiKey"] == "sk-literal"
    assert not section.get("apiKeyEnv")
    Config.model_validate(_read(cfg_path))


def test_setting_an_env_reference_supersedes_a_literal_key(cfg_path: Path) -> None:
    set_provider_fields("openrouter", {"api_key": "sk-literal"}, config_path=cfg_path)
    set_provider_fields("openrouter", {"api_key_env": "OPENROUTER_KEY"}, config_path=cfg_path)

    section = _read(cfg_path)["providers"]["openrouter"]
    assert section["apiKeyEnv"] == "OPENROUTER_KEY"
    assert not section.get("apiKey")


def test_setting_both_key_sources_at_once_is_refused_and_erases_neither(cfg_path: Path) -> None:
    """One call naming both sources is a mistake, not a precedence to guess at.

    Clearing one and then the other -- the two supersede rules applied in turn
    -- deleted the credential the section already held and reported success.
    """
    set_provider_fields("openrouter", {"api_key": "sk-kept"}, config_path=cfg_path)

    with pytest.raises(ValueError, match="not both"):
        set_provider_fields("openrouter", {"api_key": "sk-new", "api_key_env": "NEW_ENV"}, config_path=cfg_path)

    section = _read(cfg_path)["providers"]["openrouter"]
    assert section["apiKey"] == "sk-kept"
    assert not section.get("apiKeyEnv")


def test_a_section_that_does_not_use_the_env_field_does_not_write_it(cfg_path: Path) -> None:
    """A null ``apiKeyEnv`` on every section is noise in a file users read."""
    set_provider_fields("openrouter", {"api_key": "sk-literal"}, config_path=cfg_path)

    assert "apiKeyEnv" not in _read(cfg_path)["providers"]["openrouter"]


def test_set_api_base_for_local_provider(cfg_path: Path) -> None:
    set_provider_fields(
        "ollama_chat",
        {"api_base": "http://localhost:11434"},
        config_path=cfg_path,
    )

    section = _read(cfg_path)["providers"]["ollama_chat"]
    assert section["apiBase"] == "http://localhost:11434"


def test_setting_a_provider_by_its_former_name_consolidates_on_the_current_one(cfg_path: Path) -> None:
    """A saved config keeps working, and does not end up with two sections.

    Reading folds the spellings together, so leaving the old key behind would
    make the retired section's fields reappear on the next read.
    """
    set_provider_fields("ollama", {"api_base": "http://localhost:11434"}, config_path=cfg_path)

    providers = _read(cfg_path)["providers"]
    assert "ollama" not in providers
    assert providers["ollama_chat"]["apiBase"] == "http://localhost:11434"
    assert get_provider_config("ollama", config_path=cfg_path)["api_base"] == "http://localhost:11434"


def test_set_complex_provider_azure(cfg_path: Path) -> None:
    set_provider_fields(
        "azure_openai",
        {"api_key": "X", "api_base": "https://x.openai.azure.com"},
        config_path=cfg_path,
    )

    section = _read(cfg_path)["providers"]["azure_openai"]
    assert section["apiKey"] == "X"
    assert section["apiBase"] == "https://x.openai.azure.com"


def test_set_gemini_extra_fields(cfg_path: Path) -> None:
    set_provider_fields(
        "gemini",
        {"api_key": "g-key", "api_key_list": "k1,k2,k3"},
        config_path=cfg_path,
    )

    section = _read(cfg_path)["providers"]["gemini"]
    assert section["apiKey"] == "g-key"
    assert section["apiKeyList"] == ["k1", "k2", "k3"]


def test_the_address_a_vendor_only_shows_is_stored_as_no_address(cfg_path: Path) -> None:
    """Gemini's settings field shows Google's bare host where the section names
    no address, and that host is display data rather than an address of the
    section's own. Stored, it became the per-call base, which Gemini's driver
    takes as the versioned root -- every chat went to a path Google answers 404.
    So writing it writes no address, clearing one the section held, while any
    other address, on the same host or not, is kept as typed."""
    set_provider_fields("gemini", {"api_key": "g-key", "api_base": "https://proxy.test/v1"}, config_path=cfg_path)

    set_provider_fields("gemini", {"api_base": "https://generativelanguage.googleapis.com/"}, config_path=cfg_path)
    assert not _read(cfg_path)["providers"]["gemini"].get("apiBase")

    set_provider_fields(
        "gemini", {"api_base": "https://generativelanguage.googleapis.com/v1beta"}, config_path=cfg_path
    )
    assert _read(cfg_path)["providers"]["gemini"]["apiBase"] == "https://generativelanguage.googleapis.com/v1beta"


@pytest.mark.parametrize("value", [123, ["x"], {"a": 1}, True, 1.5])
def test_an_address_that_is_not_a_string_is_refused_by_the_schema(cfg_path: Path, value: Any) -> None:
    """``model.set_fields`` takes any JSON value, so an address can arrive as a
    number or a list. The check for the address a vendor only shows ran before
    the schema and called ``strip()`` on it, raising ``AttributeError`` -- which
    the RPC answers as an internal error -- where the schema refuses it with the
    ``ValidationError`` that reads as a bad field."""
    from pydantic import ValidationError

    set_provider_fields("gemini", {"api_key": "g-key"}, config_path=cfg_path)
    with pytest.raises(ValidationError):
        set_provider_fields("gemini", {"api_base": value}, config_path=cfg_path)


def test_set_api_key_for_oauth_provider_raises(cfg_path: Path) -> None:
    with pytest.raises(RuntimeError, match="OAuth"):
        set_provider_fields(
            "github_copilot",
            {"api_key": "ghu_abc"},
            config_path=cfg_path,
        )


def test_set_extra_headers_for_oauth_provider_is_allowed(cfg_path: Path) -> None:
    """The OAuth guard forbids credential fields, not everything the display
    faces redact: extra_headers is secret to show but no credential, and
    `provider login` would never write it -- refusing it here sent the user
    to a command that changes nothing."""
    set_provider_fields("github_copilot", {"extra_headers": {"X-Trace": "on"}}, config_path=cfg_path)

    section = _read(cfg_path)["providers"]["github_copilot"]
    assert section["extraHeaders"] == {"X-Trace": "on"}


def test_set_unknown_provider_raises_with_helpful_message(cfg_path: Path) -> None:
    with pytest.raises(KeyError, match="Unknown provider 'foo'"):
        set_provider_fields("foo", {"api_key": "X"}, config_path=cfg_path)


def test_set_unknown_field_raises_with_helpful_message(cfg_path: Path) -> None:
    with pytest.raises(KeyError, match="Unknown field"):
        set_provider_fields(
            "openrouter",
            {"not_a_field": "X"},
            config_path=cfg_path,
        )


def test_set_empty_fields_returns_empty_dict(cfg_path: Path) -> None:
    assert set_provider_fields("openrouter", {}, config_path=cfg_path) == {}
    assert not cfg_path.exists()


def test_set_returns_previous_values(cfg_path: Path) -> None:
    set_provider_fields("openrouter", {"api_key": "old"}, config_path=cfg_path)
    prev = set_provider_fields("openrouter", {"api_key": "new"}, config_path=cfg_path)
    assert prev == {"api_key": "old"}


def test_set_camelcase_round_trip(cfg_path: Path) -> None:
    set_provider_fields("openrouter", {"api_key": "K", "api_base": "https://x"}, config_path=cfg_path)
    section = _read(cfg_path)["providers"]["openrouter"]
    assert "apiKey" in section and "apiBase" in section
    assert "api_key" not in section and "api_base" not in section


# ---------------------------------------------------------------------------
# get_provider_config
# ---------------------------------------------------------------------------


def test_get_redacts_api_key(cfg_path: Path) -> None:
    set_provider_fields("openrouter", {"api_key": "secret"}, config_path=cfg_path)
    cfg = get_provider_config("openrouter", config_path=cfg_path)
    assert cfg["api_key"] == "****set****"
    assert "secret" not in repr(cfg)


def test_get_with_redact_false_returns_plaintext(cfg_path: Path) -> None:
    set_provider_fields("openrouter", {"api_key": "secret"}, config_path=cfg_path)
    cfg = get_provider_config("openrouter", redact_secrets=False, config_path=cfg_path)
    assert cfg["api_key"] == "secret"


def test_get_unknown_provider_raises(cfg_path: Path) -> None:
    with pytest.raises(KeyError):
        get_provider_config("not-real", config_path=cfg_path)


def test_get_empty_api_key_renders_as_empty(cfg_path: Path) -> None:
    cfg = get_provider_config("openrouter", config_path=cfg_path)
    assert cfg["api_key"] == "(empty)"


def test_gemini_api_key_list_redacted_in_get(cfg_path: Path) -> None:
    set_provider_fields(
        "gemini",
        {"api_key_list": "k1,k2"},
        config_path=cfg_path,
    )
    cfg = get_provider_config("gemini", config_path=cfg_path)
    assert cfg["api_key_list"] == ["****set****", "****set****"]
    assert "k1" not in repr(cfg) and "k2" not in repr(cfg)


def test_gemini_api_key_list_plaintext_with_redact_false(cfg_path: Path) -> None:
    set_provider_fields(
        "gemini",
        {"api_key_list": "k1,k2"},
        config_path=cfg_path,
    )
    cfg = get_provider_config("gemini", redact_secrets=False, config_path=cfg_path)
    assert cfg["api_key_list"] == ["k1", "k2"]


def test_get_redacts_api_key_nested_inside_endpoints(cfg_path: Path) -> None:
    add_provider_endpoint("openrouter", label="a", api_key="sk-SUPER-SECRET-A", config_path=cfg_path)
    add_provider_endpoint("openrouter", label="b", api_key="sk-SUPER-SECRET-B", config_path=cfg_path)

    cfg = get_provider_config("openrouter", config_path=cfg_path)

    assert [ep.api_key for ep in cfg["endpoints"]] == ["****set****", "****set****"]
    assert "sk-SUPER-SECRET-A" not in repr(cfg)
    assert "sk-SUPER-SECRET-B" not in repr(cfg)
    # Non-secret fields on the same endpoint pass through untouched.
    assert [ep.label for ep in cfg["endpoints"]] == ["a", "b"]


def test_get_redacts_flat_extra_header_values_too(cfg_path: Path) -> None:
    """The section-level ``extra_headers`` (an AiHubMix APP-Code lives there)
    must follow the same per-value rule as the per-endpoint dict -- one table,
    one rule."""
    set_provider_fields(
        "aihubmix", {"api_key": "k", "extra_headers": {"APP-Code": "SECRET-VALUE"}}, config_path=cfg_path
    )

    cfg = get_provider_config("aihubmix", config_path=cfg_path)

    assert cfg["extra_headers"] == {"APP-Code": "****set****"}
    assert "SECRET-VALUE" not in repr(cfg)
    plain = get_provider_config("aihubmix", redact_secrets=False, config_path=cfg_path)
    assert plain["extra_headers"] == {"APP-Code": "SECRET-VALUE"}


def test_get_redacts_extra_header_values_keeping_keys_visible(cfg_path: Path) -> None:
    add_provider_endpoint(
        "openrouter",
        label="a",
        api_key="k1",
        extra_headers={"X-Region": "eu-secret"},
        config_path=cfg_path,
    )

    cfg = get_provider_config("openrouter", config_path=cfg_path)

    assert cfg["endpoints"][0].extra_headers == {"X-Region": "****set****"}
    assert "eu-secret" not in repr(cfg)


def test_get_endpoints_plaintext_with_redact_false(cfg_path: Path) -> None:
    add_provider_endpoint("openrouter", label="a", api_key="sk-SUPER-SECRET-A", config_path=cfg_path)

    cfg = get_provider_config("openrouter", redact_secrets=False, config_path=cfg_path)

    assert cfg["endpoints"][0].api_key == "sk-SUPER-SECRET-A"


def test_get_endpoints_empty_key_renders_as_empty(cfg_path: Path) -> None:
    # hosted_vllm rather than openrouter: a key-based provider now refuses to
    # persist a keyless endpoint (see the write-time tests in the endpoints
    # section below) -- a local deployment is the shape that legitimately has
    # none, and the redaction rule under test does not depend on which.
    add_provider_endpoint("hosted_vllm", label="a", api_base="http://localhost:8000/v1", config_path=cfg_path)

    cfg = get_provider_config("hosted_vllm", config_path=cfg_path)

    assert cfg["endpoints"][0].api_key == "(empty)"


# ---------------------------------------------------------------------------
# reset_provider
# ---------------------------------------------------------------------------


def test_reset_clears_all_fields(cfg_path: Path) -> None:
    set_provider_fields(
        "openrouter",
        {"api_key": "X", "api_base": "https://example.com"},
        config_path=cfg_path,
    )
    reset_provider("openrouter", config_path=cfg_path)

    section = _read(cfg_path)["providers"]["openrouter"]
    assert section["apiKey"] == ""
    assert section.get("apiBase") in (None, "")


def test_reset_clears_oauth_token_file(
    cfg_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "chatgpt"))
    token_file = tmp_path / "chatgpt" / "auth.json"
    token_file.parent.mkdir()
    token_file.write_text('{"access_token":"X","refresh_token":"R"}')

    reset_provider("openai_codex", config_path=cfg_path)

    assert not token_file.exists()


@pytest.mark.parametrize(
    "leftovers",
    [
        pytest.param(("auth.json", "auth.json.tmp"), id="beside-the-credential"),
        pytest.param(("auth.json.tmp",), id="on-its-own"),
    ],
)
def test_reset_clears_a_leftover_replacement_copy(
    cfg_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    leftovers: tuple[str, ...],
) -> None:
    """A replace that failed on a held copy leaves the credential beside
    ``auth.json``; reset has to remove that copy too."""
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "chatgpt"))
    token_dir = tmp_path / "chatgpt"
    token_dir.mkdir()
    for name in leftovers:
        (token_dir / name).write_text('{"access_token":"X","refresh_token":"R"}')

    reset_provider("openai_codex", config_path=cfg_path)

    assert list(token_dir.iterdir()) == []


def test_reset_clears_the_actual_replacement_copy_for_a_custom_auth_file(
    cfg_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "chatgpt"))
    monkeypatch.setenv("CHATGPT_AUTH_FILE", "account.json")
    token_dir = tmp_path / "chatgpt"
    token_dir.mkdir()
    for name in ("account.json", "account.json.tmp"):
        (token_dir / name).write_text('{"access_token":"X","refresh_token":"R"}')

    reset_provider("openai_codex", config_path=cfg_path)

    assert list(token_dir.iterdir()) == []


def test_reset_leaves_unrelated_copilot_files_alone(cfg_path: Path, oauth_home: Path) -> None:
    """Only the files raven knows a provider writes are removed. A stray
    ``access-token.tmp`` is not one of them."""
    token_dir = copilot_token_dir()
    token_dir.mkdir(parents=True, exist_ok=True)
    (token_dir / "access-token").write_text("ghu_abc")
    (token_dir / "api-key.json").write_text('{"token":"k","expires_at":9999999999}')
    unrelated = token_dir / "access-token.tmp"
    unrelated.write_text("not a credential")
    also_unrelated = token_dir / "api-key.json.tmp"
    also_unrelated.write_text("also not a credential")

    reset_provider("github_copilot", config_path=cfg_path)

    assert not (token_dir / "access-token").exists()
    assert not (token_dir / "api-key.json").exists()
    assert unrelated.read_text() == "not a credential"
    assert also_unrelated.read_text() == "also not a credential"


def test_reset_attempts_each_credential_file_and_reports_failures(
    cfg_path: Path,
    oauth_home: Path,
) -> None:
    """A failure on the first file must not leave the API key behind, and an
    incomplete sign-out must reach the caller instead of returning success."""
    token_dir = copilot_token_dir()
    token_dir.mkdir(parents=True, exist_ok=True)
    blocked = token_dir / "access-token"
    blocked.mkdir()
    (blocked / "keep").write_text("x")
    api_key = token_dir / "api-key.json"
    api_key.write_text('{"token":"k","expires_at":9999999999}')

    with pytest.raises(RuntimeError, match="access-token"):
        reset_provider("github_copilot", config_path=cfg_path)

    assert blocked.is_dir()
    assert not api_key.exists(), "the API key outlived a failure on the first credential file"


def test_reset_reports_a_minimax_lock_timeout_as_incomplete_cleanup(
    cfg_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lock timeout is not an OSError or RuntimeError; it must still reach the
    failure summary instead of escaping past the caller's RuntimeError handler."""
    from contextlib import contextmanager

    import portalocker

    from raven.providers import minimax_oauth

    monkeypatch.setenv("MINIMAX_OAUTH_TOKEN_DIR", str(tmp_path))
    minimax_oauth.save_token(
        "global",
        minimax_oauth.MiniMaxOAuthToken(
            "access",
            "refresh",
            4_000_000_000_000,
            "https://api.minimax.io/anthropic/v1",
        ),
    )
    token_file = tmp_path / "minimax_global.json"

    @contextmanager
    def locked(_region: str):
        raise portalocker.exceptions.LockException("timed out waiting for lock")
        yield

    monkeypatch.setattr(minimax_oauth, "_token_lock", locked)

    with pytest.raises(RuntimeError) as caught:
        reset_provider("minimax_global", config_path=cfg_path)

    assert "could not clear OAuth credentials" in str(caught.value)
    assert str(token_file) in str(caught.value)
    assert token_file.exists()


def test_reset_clears_a_read_only_minimax_token(
    cfg_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raven.providers import minimax_oauth

    monkeypatch.setenv("MINIMAX_OAUTH_TOKEN_DIR", str(tmp_path))
    minimax_oauth.save_token(
        "global",
        minimax_oauth.MiniMaxOAuthToken(
            "access",
            "refresh",
            4_000_000_000_000,
            "https://api.minimax.io/anthropic/v1",
        ),
    )
    token_file = tmp_path / "minimax_global.json"
    token_file.chmod(stat.S_IREAD)

    real_unlink = Path.unlink

    def refused_while_read_only(self: Path, *args, **kwargs) -> None:
        if self == token_file and self.exists() and not self.stat().st_mode & stat.S_IWRITE:
            error = PermissionError(13, "Access is denied", str(self))
            error.winerror = 5
            raise error
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refused_while_read_only)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    reset_provider("minimax_global", config_path=cfg_path)

    assert not token_file.exists()


@pytest.mark.parametrize(
    "leftovers",
    [
        pytest.param(("auth.json",), id="credential"),
        pytest.param(("auth.json.tmp",), id="replacement-copy"),
        pytest.param(("auth.json", "auth.json.tmp"), id="both"),
    ],
)
def test_reset_clears_read_only_credential_files(
    cfg_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    leftovers: tuple[str, ...],
) -> None:
    """Windows refuses to unlink a read-only credential or replacement copy;
    reset clears the attribute and retries the same way a sign-in does."""
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "chatgpt"))
    token_dir = tmp_path / "chatgpt"
    token_dir.mkdir()
    for name in leftovers:
        path = token_dir / name
        path.write_text('{"access_token":"X","refresh_token":"R"}')
        path.chmod(stat.S_IREAD)

    real_unlink = Path.unlink

    def refused_while_read_only(self: Path, *args, **kwargs) -> None:
        if self.parent == token_dir and self.exists() and not self.stat().st_mode & stat.S_IWRITE:
            error = PermissionError(13, "Access is denied", str(self))
            error.winerror = 5
            raise error
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refused_while_read_only)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    reset_provider("openai_codex", config_path=cfg_path)

    assert list(token_dir.iterdir()) == []


def test_reset_reports_a_credential_file_it_cannot_unlink(
    cfg_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "chatgpt"))
    token_dir = tmp_path / "chatgpt"
    token_dir.mkdir()
    auth = token_dir / "auth.json"
    auth.write_text('{"access_token":"X","refresh_token":"R"}')

    real_unlink = Path.unlink

    def refused(self: Path, *args, **kwargs) -> None:
        if self == auth:
            error = PermissionError(13, "Access is denied", str(self))
            error.winerror = 32
            raise error
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refused)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    with pytest.raises(RuntimeError) as caught:
        reset_provider("openai_codex", config_path=cfg_path)

    assert "could not clear OAuth credentials" in str(caught.value)
    assert str(auth) in str(caught.value)
    assert "Access is denied" in str(caught.value)
    assert "sign in" not in str(caught.value)
    assert auth.exists()


def test_reset_oauth_idempotent_when_no_token_file(
    cfg_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "chatgpt"))
    reset_provider("openai_codex", config_path=cfg_path)


@pytest.fixture
def oauth_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point every OAuth credential lookup inside tmp_path.

    Each family reads its directory from an environment variable when one is set,
    which jumps out of the patched home -- and the suite-wide fixture sets all of
    them. Dropping them here is what puts the patched home back in charge.
    """
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("GITHUB_COPILOT_TOKEN_DIR", raising=False)
    monkeypatch.delenv("CHATGPT_TOKEN_DIR", raising=False)
    monkeypatch.delenv("MINIMAX_OAUTH_TOKEN_DIR", raising=False)
    return tmp_path


def _configured(cfg_path: Path, slug: str) -> bool:
    return bool({p["name"]: p for p in list_providers(config_path=cfg_path)}[slug]["configured"])


def _write_credential(path: Path, slug: str) -> None:
    """Write whatever shape this family's reader accepts at ``path``.

    MiniMax parses and validates its token file (the resource URL has to be one
    the region actually serves), so a placeholder JSON would read as no token at
    all and the test would pass for the wrong reason.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if slug.startswith("minimax_"):
        from raven.providers.minimax_oauth import oauth_config

        config = oauth_config("global" if slug == "minimax_global" else "cn")
        payload = {
            "access": "X",
            "refresh": "R",
            "expires": 9_999_999_999_000,
            "resource_url": config.default_resource_url,
        }
        path.write_text(json.dumps(payload), encoding="utf-8")

        return

    if slug == "openai_codex":
        # LiteLLM's driver names these fields, not the kit that used to.
        path.write_text('{"access_token":"X","refresh_token":"R"}', encoding="utf-8")

        return

    path.write_text('{"access":"X","refresh":"R","expires":9999999999000}', encoding="utf-8")


@pytest.mark.parametrize(
    "slug",
    ["openai_codex", "github_copilot", "minimax_global", "minimax_cn"],
)
def test_oauth_credential_is_read_from_ravens_own_directory(
    cfg_path: Path,
    oauth_home: Path,
    slug: str,
) -> None:
    """Whatever writes the credential, one directory answers for all four."""
    assert _configured(cfg_path, slug) is False

    _write_credential(_oauth_token_path(slug), slug)

    assert _configured(cfg_path, slug) is True


@pytest.mark.parametrize(
    "slug",
    ["openai_codex", "github_copilot", "minimax_global", "minimax_cn"],
)
def test_a_file_that_is_not_a_credential_is_not_reported_as_one(
    cfg_path: Path,
    oauth_home: Path,
    slug: str,
) -> None:
    """A truncated write or a hand-edit passes ``exists()`` and then fails on the
    first request, having told the picker and the startup gate it was ready."""
    path = _oauth_token_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("   ", encoding="utf-8")

    assert _configured(cfg_path, slug) is False

    _write_credential(path, slug)

    assert _configured(cfg_path, slug) is True


def test_a_non_utf8_copilot_token_is_not_a_credential(
    cfg_path: Path,
    oauth_home: Path,
) -> None:
    """Bytes ``json.detect_encoding`` still calls UTF-8, and that UTF-8 cannot
    decode, are not a device token. ``UnicodeDecodeError`` is a ``ValueError``,
    not an ``OSError``. The credential check reports the provider as signed out;
    letting the error out crashes every gate that asks."""
    from raven.config.update_providers import oauth_credentials_present

    path = _oauth_token_path("github_copilot")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x80\x81\xff")

    assert oauth_credentials_present("github_copilot") is False
    assert _configured(cfg_path, "github_copilot") is False


def test_a_utf16_copilot_token_is_a_credential(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LiteLLM decodes the device token with ``json.detect_encoding``, so a
    UTF-16 access token is a session. Reporting it absent sends ``provider test``
    to login for a file that the same login reads and accepts."""
    from litellm.llms.github_copilot.authenticator import Authenticator

    from raven.config.update_providers import oauth_credentials_present

    path = _oauth_token_path("github_copilot")
    path.parent.mkdir(parents=True, exist_ok=True)
    # The suite fixture drops the variable, and LiteLLM only sees a directory
    # named by it. Point both readers at the file this test just chose.
    monkeypatch.setenv("GITHUB_COPILOT_TOKEN_DIR", str(path.parent))
    path.write_bytes("gho_dummytoken\n".encode("utf-16"))

    assert oauth_credentials_present("github_copilot") is True
    assert _configured(cfg_path, "github_copilot") is True
    authenticator = Authenticator()
    assert authenticator._stored_access_token() == "gho_dummytoken"
    # The public reader returns that token and does not start device login.
    assert authenticator.get_access_token() == "gho_dummytoken"


def test_reset_clears_copilots_api_key_too(cfg_path: Path, oauth_home: Path) -> None:
    """The API key outlives the access token it came from, and LiteLLM keeps
    using it -- a disconnect that leaves it behind does not disconnect."""
    token_dir = copilot_token_dir()
    token_dir.mkdir(parents=True, exist_ok=True)
    (token_dir / "access-token").write_text("ghu_abc")
    (token_dir / "api-key.json").write_text('{"token":"k","expires_at":9999999999}')

    reset_provider("github_copilot", config_path=cfg_path)

    assert list(token_dir.glob("*")) == []


def test_codex_detection_asks_the_module_that_speaks_for_the_driver(oauth_home: Path) -> None:
    """Two derivations of one path is the bug this directory exists to prevent."""
    from raven.providers.chatgpt_token import auth_file

    assert _oauth_token_path("openai_codex") == auth_file()


# ---------------------------------------------------------------------------
# list_providers
# ---------------------------------------------------------------------------


def test_list_reports_every_provider_with_correct_status(cfg_path: Path) -> None:
    set_provider_fields("openrouter", {"api_key": "X"}, config_path=cfg_path)

    rows = list_providers(config_path=cfg_path)
    by_name = {p["name"]: p for p in rows}

    assert "openrouter" in by_name
    assert by_name["openrouter"]["configured"] is True
    assert by_name["openrouter"]["api_key_redacted"] == "****set****"

    assert by_name["anthropic"]["configured"] is False
    assert by_name["github_copilot"]["is_oauth"] is True
    assert by_name["ollama_chat"]["is_local"] is True
    assert by_name["ollama_chat"]["api_key_redacted"] == "(not needed for local)"

    assert len(rows) >= 18


def test_list_reports_endpoints_only_provider_key_state_consistently(cfg_path: Path) -> None:
    """No flat ``api_key`` set, only ``endpoints`` -- the key column must not say
    ``(empty)`` while the same row's ``configured`` says the credential is present.

    ``has_key`` is the narrower promise and stays false here: it is what lets
    the picker submit an empty key field, and the save keeps a key only from the
    sources `_stored_key` reads -- it answers ``""`` for a section whose keys
    live on ``endpoints``. Reporting the reader's precedence instead said
    ``true`` for exactly the shape the handler then refuses on
    ``field=api_key``, so the picker let through a submission that could not
    succeed. The endpoint keys are reported by ``api_key_redacted``.
    """
    add_provider_endpoint("openrouter", label="a", api_key="k1", config_path=cfg_path)
    add_provider_endpoint("openrouter", label="b", api_key="k2", config_path=cfg_path)

    row = {p["name"]: p for p in list_providers(config_path=cfg_path)}["openrouter"]

    assert row["configured"] is True
    assert row["api_key_redacted"] == "****set**** (2 endpoints)"
    assert row["has_key"] is False


def test_list_does_not_call_an_all_empty_key_list_set(cfg_path: Path) -> None:
    """``api_key_list`` holding only empty strings is no key at all.

    A non-empty list is not the same as a key: ``[""]`` -- what a hand-edit or
    an older writer can leave behind -- is truthy, so ``bool(api_key_list)``
    reported ``has_key`` while ``credential_status`` and ``_present`` in
    ``providers.auth`` (``any(bool(v))``) both called the section unconfigured.
    The picker was then allowed to submit an empty key, and the server refused
    it with "Gemini requires an API key" -- a dead end for the user.
    """
    set_provider_fields("gemini", {"api_key_list": "k1"}, config_path=cfg_path)
    # Blanked out by hand after the write: the writer drops empty entries on
    # the way in, so this shape only exists in a config already on disk.
    data = json.loads(cfg_path.read_text())
    data["providers"]["gemini"]["apiKeyList"] = [""]
    cfg_path.write_text(json.dumps(data))

    row = {p["name"]: p for p in list_providers(config_path=cfg_path)}["gemini"]

    assert row["configured"] is False
    assert row["has_key"] is False
    assert row["api_key_redacted"] == "(empty)"

    # And the list still counts when one entry does carry a key, so the rule is
    # "any real entry", not "lists do not count".
    data["providers"]["gemini"]["apiKeyList"] = ["", "k1"]
    cfg_path.write_text(json.dumps(data))

    row = {p["name"]: p for p in list_providers(config_path=cfg_path)}["gemini"]

    assert row["configured"] is True
    assert row["has_key"] is True
    assert row["api_key_redacted"] == "****set****"


def test_list_does_not_call_keyless_endpoints_set(cfg_path: Path) -> None:
    """The mirror direction of the consistency rule: endpoints whose keys are
    all empty hold no credential, so the key column must not say set while
    credential_status says the section is unconfigured.

    Blanked out by hand after the write rather than passed to
    ``add_provider_endpoint`` directly: that function now refuses to persist a
    keyless endpoint for a key-based provider like openrouter, so a section
    shaped like this can only exist from a config written before that rule, or
    hand-edited -- ``list_providers`` still has to describe it accurately.
    """
    add_provider_endpoint("openrouter", label="a", api_key="k1", api_base="https://a.example/v1", config_path=cfg_path)
    data = json.loads(cfg_path.read_text())
    data["providers"]["openrouter"]["endpoints"][0]["apiKey"] = ""
    cfg_path.write_text(json.dumps(data))

    row = {p["name"]: p for p in list_providers(config_path=cfg_path)}["openrouter"]

    assert row["configured"] is False
    assert row["api_key_redacted"] == "(empty) (1 endpoints)"


def test_list_shows_the_endpoint_count_for_a_local_deployment(cfg_path: Path) -> None:
    """Keyless endpoints are a local deployment's normal shape (several vLLM
    instances behind one section); the key column must surface the count
    instead of hiding it behind the local wording."""
    add_provider_endpoint("hosted_vllm", label="a", api_base="http://10.0.0.5:8000/v1", config_path=cfg_path)
    add_provider_endpoint("hosted_vllm", label="b", api_base="http://10.0.0.6:8000/v1", config_path=cfg_path)

    row = {p["name"]: p for p in list_providers(config_path=cfg_path)}["hosted_vllm"]

    assert row["api_key_redacted"] == "(not needed for local) (2 endpoints)"


def test_list_flat_key_residue_does_not_paper_over_keyless_endpoints(cfg_path: Path) -> None:
    """A stale flat ``api_key`` left behind by an ``endpoints`` migration must
    not display as set while ``configured`` -- decided off the endpoints list,
    same as every other gate -- says the section is not usable.
    """
    add_provider_endpoint("openrouter", label="a", api_key="k1", api_base="https://a.example/v1", config_path=cfg_path)
    data = json.loads(cfg_path.read_text())
    data["providers"]["openrouter"]["apiKey"] = "stale-flat-key"
    data["providers"]["openrouter"]["endpoints"][0]["apiKey"] = ""
    cfg_path.write_text(json.dumps(data))

    row = {p["name"]: p for p in list_providers(config_path=cfg_path)}["openrouter"]

    assert row["configured"] is False
    assert row["api_key_redacted"] == "(empty) (1 endpoints)"
    # And the flat residue is not a key either, so the picker may not offer to
    # keep it: the section sends its endpoints' keys and ignores this one.
    assert row["has_key"] is False


def test_endpoint_ops_refuse_an_invalid_section_instead_of_wiping_it(cfg_path: Path) -> None:
    """A section that no longer validates must stop the endpoint commands loudly.

    Swallowing the error made them see an empty list and write it back: a
    hand-edited duplicate label -- which already stops Raven from starting --
    plus one `provider endpoint add` erased every real endpoint in the
    section, on exactly the command a user would reach for to fix things.
    """
    import json

    from pydantic import ValidationError

    add_provider_endpoint("openrouter", label="keep-1", api_key="k1", config_path=cfg_path)
    add_provider_endpoint("openrouter", label="keep-2", api_key="k2", config_path=cfg_path)
    data = json.loads(cfg_path.read_text())
    data["providers"]["openrouter"]["endpoints"].append({"label": "keep-1", "apiKey": "dup"})
    cfg_path.write_text(json.dumps(data))

    with pytest.raises(ValidationError):
        add_provider_endpoint("openrouter", label="new", api_key="k3", config_path=cfg_path)

    survivors = json.loads(cfg_path.read_text())["providers"]["openrouter"]["endpoints"]
    assert [ep["label"] for ep in survivors] == ["keep-1", "keep-2", "keep-1"]


# ---------------------------------------------------------------------------
# provider_field_specs
# ---------------------------------------------------------------------------


def test_field_specs_includes_is_secret_flag() -> None:
    specs = provider_field_specs("openrouter")
    assert specs["api_key"]["is_secret"] is True
    assert specs["api_base"]["is_secret"] is False


def test_gemini_api_key_list_is_secret_via_workaround() -> None:
    specs = provider_field_specs("gemini")
    assert specs["api_key_list"]["is_secret"] is True


# ---------------------------------------------------------------------------
# test_provider — httpx.MockTransport (no real network)
# ---------------------------------------------------------------------------


def _mock_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _seed_key(cfg_path: Path, name: str = "openrouter", key: str = "sk-test") -> None:
    set_provider_fields(name, {"api_key": key}, config_path=cfg_path)


def test_test_provider_200_returns_ok_with_models_count(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer sk-test"
        assert request.url.path.endswith("/v1/models")
        return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}, {"id": "m3"}]})

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is True
    assert result["status"] == "valid"
    assert result["models_count"] == 3
    assert result["http_status"] == 200


def test_test_provider_sends_the_key_a_flat_api_key_env_names(cfg_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The probe tests the credential a request would carry, not the empty field.

    ``raven provider set`` points the user at this command right after an
    ``apiKeyEnv`` write, so reading the flat field reported ``not_configured``
    on the very setup the command had just accepted.
    """
    monkeypatch.setenv("RAVEN_TEST_PROBE_KEY", "sk-from-env")
    set_provider_fields("openrouter", {"api_key_env": "RAVEN_TEST_PROBE_KEY"}, config_path=cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer sk-from-env"
        return httpx.Response(200, json={"data": [{"id": "m1"}]})

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))

    assert result["ok"] is True
    assert result["status"] == "valid"


def test_test_provider_names_an_unset_api_key_env(cfg_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unset variable is its own verdict, not ``not_configured``.

    The section is configured -- it names the source -- and the remedy is to
    export the variable, which ``not_configured`` ("api_key is empty") does not
    say.
    """
    monkeypatch.delenv("RAVEN_TEST_PROBE_UNSET_KEY", raising=False)
    set_provider_fields("openrouter", {"api_key_env": "RAVEN_TEST_PROBE_UNSET_KEY"}, config_path=cfg_path)

    result = probe_provider(
        "openrouter", config_path=cfg_path, transport=_mock_transport(lambda _r: httpx.Response(200))
    )

    assert result["ok"] is False
    assert result["status"] == "missing_env"
    assert "RAVEN_TEST_PROBE_UNSET_KEY" in result["error"]


def test_test_provider_names_an_environment_proxy_that_is_not_listening(
    cfg_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    # The autouse fence swaps the probe out; this one reaches only a closed
    # localhost port, so it runs the real one.
    monkeypatch.undo()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{sock.getsockname()[1]}"
    for var in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", dead)
    _seed_key(cfg_path)
    result = probe_provider("openrouter", config_path=cfg_path, timeout_s=5)
    assert result["status"] == "proxy_unreachable"
    assert dead in result["error"]


def test_test_provider_never_returns_the_proxy_credentials(cfg_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The probe's error reaches the browser as a tooltip, so a proxy written as
    user:password@host must come back as host alone, in every field."""
    import json
    import socket

    monkeypatch.undo()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    for var in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", f"http://alice:s3cr@t@127.0.0.1:{port}")
    _seed_key(cfg_path)
    result = probe_provider("openrouter", config_path=cfg_path, timeout_s=5)
    assert result["status"] == "proxy_unreachable"
    assert result["proxy"] == f"http://127.0.0.1:{port}"
    dumped = json.dumps(result)
    assert "s3cr" not in dumped and "alice" not in dumped


def test_a_certificate_that_fails_verification_is_named_for_what_it_is(cfg_path: Path, tmp_path: Path) -> None:
    """A gateway signed by a root this machine does not hold is refused at the handshake.

    The network did not fail and the key was never sent, so the remedy is neither:
    it is the certificate store. The transport is a real one, and so is the handshake.
    """
    ca = private_ca(tmp_path / "pki")
    with https_endpoint(ca.server, OpenAIModels) as origin:
        set_provider_fields("custom", {"api_key": "k", "api_base": f"{origin}/v1"}, config_path=cfg_path)
        result = probe_provider("custom", config_path=cfg_path, timeout_s=5, transport=httpx.HTTPTransport())

    assert result["ok"] is False
    assert result["status"] == "certificate_untrusted"


def test_a_section_that_opted_out_accepts_the_same_certificate(
    cfg_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`tls_verify: false` on the section makes its own probe accept what it signed.

    The same gateway that reads `certificate_untrusted` above reads valid here:
    the field is the section's, so the settings dialog reports the setup the
    model calls could actually live with. The proxy goes, so the handshake is
    this machine's alone.
    """
    keep_loopback_off_proxies(monkeypatch)
    _restore_probe(monkeypatch)
    ca = private_ca(tmp_path / "pki")
    with https_endpoint(ca.server, OpenAIModels) as origin:
        set_provider_fields(
            "custom", {"api_key": "k", "api_base": f"{origin}/v1", "tls_verify": False}, config_path=cfg_path
        )
        result = probe_provider("custom", config_path=cfg_path, timeout_s=5)

    assert result["ok"] is True
    assert result["status"] == "valid"


def test_an_opted_out_section_still_tells_an_unchecked_key_from_a_verified_one(
    cfg_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decoy control rides the same opt-out as the probe it checks.

    This gateway answers any key, so its catalogue says nothing about the one
    configured. A control refused at the handshake would never see that, and
    the key would read as verified.
    """
    keep_loopback_off_proxies(monkeypatch)
    _restore_probe(monkeypatch)
    ca = private_ca(tmp_path / "pki")
    with https_endpoint(ca.server, OpenAIModels) as origin:
        set_provider_fields(
            "custom", {"api_key": "k", "api_base": f"{origin}/v1", "tls_verify": False}, config_path=cfg_path
        )
        result = probe_provider("custom", config_path=cfg_path, timeout_s=5, check_credential=True)

    assert result["status"] == "key_unchecked"


def test_an_undressed_section_still_verifies(cfg_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A section that names no `tls_verify` verifies, as every section always has.

    The field defaults to True, and the probe of a section that never turned the
    knob reads the same `certificate_untrusted` result as before.
    """
    keep_loopback_off_proxies(monkeypatch)
    _restore_probe(monkeypatch)
    ca = private_ca(tmp_path / "pki")
    with https_endpoint(ca.server, OpenAIModels) as origin:
        set_provider_fields(
            "custom", {"api_key": "k", "api_base": f"{origin}/v1", "tls_verify": True}, config_path=cfg_path
        )
        result = probe_provider("custom", config_path=cfg_path, timeout_s=5)

    assert result["ok"] is False
    assert result["status"] == "certificate_untrusted"


def test_a_certificate_refused_through_an_environment_proxy_is_not_an_unreachable_proxy(
    cfg_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proxy answered and opened the tunnel; the certificate behind it is the fault.

    A proxy that inspects TLS is the usual place such a certificate comes from, so
    calling the proxy unreachable sends the reader after the one setting that works.
    """
    monkeypatch.undo()
    for var in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(var, raising=False)
    ca = private_ca(tmp_path / "pki")
    with https_endpoint(ca.server, OpenAIModels) as origin, connect_proxy() as proxy:
        monkeypatch.setenv("HTTPS_PROXY", proxy)
        set_provider_fields("custom", {"api_key": "k", "api_base": f"{origin}/v1"}, config_path=cfg_path)
        result = probe_provider("custom", config_path=cfg_path, timeout_s=5)

    assert result["status"] == "certificate_untrusted"


_PROXY_VARIABLES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")


def test_a_codex_catalogue_behind_an_untrusted_certificate_is_named_for_what_it_is(
    cfg_path: Path, oauth_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex is checked by asking its backend for the account's models, not through the generic probe.

    The reader this matters to sits behind a proxy that inspects TLS, and a
    refusal reported as a network error sends them to check the network.
    """
    for var in _PROXY_VARIABLES:
        monkeypatch.delenv(var, raising=False)
    _codex_credential()
    monkeypatch.setattr("raven.providers.chatgpt_token.access_token_and_account", lambda: ("live", None))
    ca = private_ca(tmp_path / "pki")
    with https_endpoint(ca.server, OpenAIModels) as origin:
        monkeypatch.setattr("raven.providers.codex_catalog.CATALOG_URL", f"{origin}/backend-api/codex/models")
        result = probe_provider("openai_codex", config_path=cfg_path, timeout_s=5)

    assert result["status"] == "certificate_untrusted", result


def test_a_minimax_token_renewal_behind_an_untrusted_certificate_is_named_for_what_it_is(
    cfg_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An expired token is renewed before the check, and the renewal meets the certificate first.

    Reported as a missing token it sends the reader to sign in again, which meets
    the same certificate.
    """
    from raven.providers import minimax_oauth

    for var in _PROXY_VARIABLES:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MINIMAX_OAUTH_TOKEN_DIR", str(tmp_path / "minimax"))
    minimax_oauth.save_token(
        "global",
        minimax_oauth.MiniMaxOAuthToken("old-access", "old-refresh", 0, "https://api.minimax.io/anthropic/v1"),
    )
    monkeypatch.setattr(minimax_oauth, "get_token", functools.partial(minimax_oauth.get_token, sleep_fn=lambda _: None))
    ca = private_ca(tmp_path / "pki")
    with https_endpoint(ca.server, OpenAIModels) as origin:
        renewing_here = dataclasses.replace(minimax_oauth.CONFIGS["global"], auth_base_url=origin)
        monkeypatch.setitem(minimax_oauth.CONFIGS, "global", renewing_here)
        result = probe_provider("minimax_global", config_path=cfg_path, timeout_s=5)

    assert result["status"] == "certificate_untrusted", result


def test_a_proxy_error_that_quotes_the_proxy_is_redacted_too(cfg_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Some proxy failures name the proxy in their own message; that copy of the
    address loses its credentials as well."""
    import json

    monkeypatch.undo()
    raw = "http://alice:s3cret@proxy.invalid:3128"
    for var in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", raw)

    def refuse(self, url, **kwargs):
        raise httpx.ProxyError(f"could not tunnel through {raw}")

    monkeypatch.setattr(httpx.Client, "get", refuse)
    _seed_key(cfg_path)
    result = probe_provider("openrouter", config_path=cfg_path, timeout_s=5)
    assert result["status"] == "proxy_unreachable"
    assert "http://proxy.invalid:3128" in result["error"]
    assert "s3cret" not in json.dumps(result)


def test_a_scheme_less_proxy_quoted_with_the_assumed_scheme_is_redacted(
    cfg_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    monkeypatch.undo()
    for var in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "alice:s3cret@proxy.invalid:3128")

    def refuse(self, url, **kwargs):
        raise httpx.ProxyError("could not tunnel through http://alice:s3cret@proxy.invalid:3128")

    monkeypatch.setattr(httpx.Client, "get", refuse)
    _seed_key(cfg_path)
    result = probe_provider("openrouter", config_path=cfg_path, timeout_s=5)
    assert "http://proxy.invalid:3128" in result["error"]
    assert "s3cret" not in json.dumps(result)


def test_without_userinfo_leaves_a_plain_address_alone() -> None:
    from raven.config.update_providers import _without_userinfo

    assert _without_userinfo("http://127.0.0.1:7897") == "http://127.0.0.1:7897"
    assert _without_userinfo("socks5://u:p@proxy.local:1080/") == "socks5://proxy.local:1080/"
    # httpx takes a proxy with no scheme and reads it as http://; urlsplit files
    # the userinfo of that form under the path, not the netloc.
    assert _without_userinfo("alice:secret@127.0.0.1:9") == "127.0.0.1:9"
    assert _without_userinfo("alice:s@cret@127.0.0.1:9/x") == "127.0.0.1:9/x"


def test_a_scheme_less_proxy_loses_its_credentials_in_every_field(
    cfg_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import socket

    monkeypatch.undo()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    for var in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", f"alice:s3cret@127.0.0.1:{port}")
    _seed_key(cfg_path)
    result = probe_provider("openrouter", config_path=cfg_path, timeout_s=5)
    assert result["status"] == "proxy_unreachable"
    assert result["proxy"] == f"127.0.0.1:{port}"
    dumped = json.dumps(result)
    assert "s3cret" not in dumped and "alice" not in dumped


def _public_catalogue(good_key: str):
    """A vendor whose /models answers anyone, and whose /key checks the key."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/key"):
            ok = request.headers.get("Authorization") == f"Bearer {good_key}"
            return httpx.Response(200 if ok else 401, json={"data": {}})
        return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})

    return _mock_transport(handler)


def test_a_public_catalogue_does_not_verify_a_made_up_key(cfg_path: Path) -> None:
    _seed_key(cfg_path, key="111")
    result = probe_provider(
        "openrouter", config_path=cfg_path, transport=_public_catalogue("sk-real"), check_credential=True
    )
    assert result["status"] == "invalid_key"
    assert result["http_status"] == 401


def test_a_public_catalogue_verifies_a_real_key_at_its_check_path(cfg_path: Path) -> None:
    _seed_key(cfg_path, key="sk-real")
    result = probe_provider(
        "openrouter", config_path=cfg_path, transport=_public_catalogue("sk-real"), check_credential=True
    )
    assert result["status"] == "valid"
    assert result["models_count"] == 2


def test_a_public_catalogue_with_no_check_path_reports_the_key_unchecked(cfg_path: Path) -> None:
    set_provider_fields("custom", {"api_key": "anything", "api_base": "https://proxy.test/v1"}, config_path=cfg_path)
    result = probe_provider("custom", config_path=cfg_path, transport=_public_catalogue("x"), check_credential=True)
    assert result["status"] == "key_unchecked"
    assert result["ok"] is False


def test_a_catalogue_that_refuses_the_decoy_keeps_its_verdict(cfg_path: Path) -> None:
    _seed_key(cfg_path, key="sk-real")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        ok = request.headers.get("Authorization") == "Bearer sk-real"
        return httpx.Response(200 if ok else 401, json={"data": [{"id": "m1"}]})

    result = probe_provider(
        "openrouter", config_path=cfg_path, transport=_mock_transport(handler), check_credential=True
    )
    assert result["status"] == "valid"
    assert not any(path.endswith("/key") for path in seen)


def test_without_check_credential_a_public_catalogue_is_asked_once(cfg_path: Path) -> None:
    _seed_key(cfg_path, key="111")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={"data": []})

    probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert len(seen) == 1


def test_test_provider_200_extracts_model_ids(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "claude-haiku-4-5"},
                    {"id": "claude-sonnet-4-5"},
                    {"id": "openai/gpt-4o"},
                ]
            },
        )

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["model_ids"] == [
        "claude-haiku-4-5",
        "claude-sonnet-4-5",
        "openai/gpt-4o",
    ]


def test_lm_studio_probe_is_keyless_and_uses_its_openai_endpoint(cfg_path: Path) -> None:
    set_provider_fields("lm_studio", {"api_base": "http://localhost:1234/v1"}, config_path=cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://localhost:1234/v1/models"
        assert "Authorization" not in request.headers
        return httpx.Response(200, json={"data": [{"id": "qwen3-8b"}]})

    result = probe_provider("lm_studio", config_path=cfg_path, transport=_mock_transport(handler))

    assert result["ok"] is True
    assert result["model_ids"] == ["qwen3-8b"]


def test_minimax_cn_probe_uses_the_cn_endpoint(cfg_path: Path) -> None:
    set_provider_fields("minimax_cn_api", {"api_key": "K-CN"}, config_path=cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.minimaxi.com/v1/models"
        assert request.headers["Authorization"] == "Bearer K-CN"
        return httpx.Response(200, json={"data": [{"id": "MiniMax-M3"}]})

    result = probe_provider("minimax_cn_api", config_path=cfg_path, transport=_mock_transport(handler))

    assert result["ok"] is True
    assert result["model_ids"] == ["MiniMax-M3"]


def test_nvidia_probe_uses_the_hosted_nim_endpoint(cfg_path: Path) -> None:
    set_provider_fields("nvidia_nim", {"api_key": "nvapi-test"}, config_path=cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://integrate.api.nvidia.com/v1/models"
        assert request.headers["Authorization"] == "Bearer nvapi-test"
        return httpx.Response(200, json={"data": [{"id": "nvidia/nemotron-3-super-120b-a12b"}]})

    result = probe_provider("nvidia_nim", config_path=cfg_path, transport=_mock_transport(handler))

    assert result["ok"] is True
    assert result["model_ids"] == ["nvidia/nemotron-3-super-120b-a12b"]


def test_test_provider_200_empty_data_returns_empty_model_ids(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is True
    assert result["models_count"] == 0
    assert result["model_ids"] == []


def test_test_provider_200_falls_back_to_name_field(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"id": "with-id"}, {"name": "name-only"}, {}]},
        )

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["model_ids"] == ["with-id", "name-only"]


def test_test_provider_failure_paths_have_none_model_ids(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "bad key"})

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is False
    assert result["model_ids"] is None


def test_test_provider_network_error_has_none_model_ids(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["status"] == "network_error"
    assert result["model_ids"] is None


def test_test_provider_401_returns_invalid_key(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "bad key"})

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is False
    assert result["status"] == "invalid_key"


def test_test_provider_non_ascii_key_is_invalid_not_a_crash(cfg_path: Path) -> None:
    _seed_key(cfg_path, key="\U0001f916 Generated with Claude Code")

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a key that cannot be put in a header must not be sent")

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is False
    assert result["status"] == "invalid_key"


def test_test_provider_402_returns_no_credits(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"error": "no credit"})

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["status"] == "no_credits"


def test_test_provider_429_returns_rate_limited(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "slow down"})

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["status"] == "rate_limited"


def test_test_provider_network_error_returns_network_error(cfg_path: Path) -> None:
    _seed_key(cfg_path)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nope", request=request)

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is False
    assert result["status"] == "network_error"
    assert "nope" in (result["error"] or "")


def test_test_provider_not_configured_when_api_key_empty(cfg_path: Path) -> None:
    result = probe_provider("openrouter", config_path=cfg_path)
    assert result["ok"] is False
    assert result["status"] == "not_configured"


def test_test_provider_endpoints_only_section_probes_the_endpoints_key(cfg_path: Path) -> None:
    """No flat ``api_key`` at all -- the credential lives only in ``endpoints``.

    The probe used to read ``cfg.get("api_key")`` directly, which is empty for
    an endpoints-only section, and reported ``not_configured`` on a section the
    runtime could already serve. It must read the same resolved list
    (``provider_endpoints``) that a real request does -- including that
    request's own ``api_base``, not the vendor default.
    """
    add_provider_endpoint(
        "openrouter",
        label="primary",
        api_key="sk-or-endpoint-test",
        api_base="https://example-endpoint.test/v1",
        config_path=cfg_path,
    )

    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"data": [{"id": "m1"}]})

    result = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))

    assert result["ok"] is True
    assert result["status"] == "valid"
    assert seen["auth"] == "Bearer sk-or-endpoint-test"
    assert seen["url"].startswith("https://example-endpoint.test/v1")


def test_test_provider_gemini_api_key_list_section_probes_the_first_key(cfg_path: Path) -> None:
    """Same gap, Gemini's shape: a plural ``api_key_list`` and no flat ``api_key``."""
    set_provider_fields(
        "gemini",
        {"api_key_list": "AIzaTEST1,AIzaTEST2", "api_base": "https://example-gemini.test/v1"},
        config_path=cfg_path,
    )

    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"data": []})

    result = probe_provider("gemini", config_path=cfg_path, transport=_mock_transport(handler))

    assert result["ok"] is True
    assert result["status"] == "valid"
    assert seen["auth"] == "Bearer AIzaTEST1"


def test_test_provider_oauth_sends_the_stored_token(
    cfg_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MiniMax's OAuth families go through the generic probe, with the token the
    login stored as the bearer -- read, never re-acquired, so a report cannot open
    a device flow behind the user."""
    monkeypatch.setattr(
        "raven.providers.minimax_oauth.get_token",
        lambda region: SimpleNamespace(access="oauth-token-xyz", resource_url="https://api.minimax.io/anthropic/v1"),
    )

    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        seen["x_api_key"] = request.headers.get("x-api-key")

        return httpx.Response(200, json={"data": [{"id": "m1"}]})

    result = probe_provider(
        "minimax_global",
        config_path=cfg_path,
        transport=_mock_transport(handler),
    )

    assert result["ok"] is True
    assert seen["auth"] == "Bearer oauth-token-xyz"
    assert seen["x_api_key"] == "oauth-token-xyz"


def test_test_provider_oauth_missing_token_returns_oauth_token_missing(
    cfg_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_token(region: str):
        raise RuntimeError("no token stored")

    monkeypatch.setattr("raven.providers.minimax_oauth.get_token", no_token)

    result = probe_provider("minimax_global", config_path=cfg_path)

    assert result["status"] == "oauth_token_missing"


# ---------------------------------------------------------------------------
# Manual model catalog (add_provider_model / remove_provider_model)
# ---------------------------------------------------------------------------


def test_provider_config_models_round_trips(cfg_path: Path) -> None:
    set_provider_fields("openrouter", {"api_key": "sk-or-v1-x"}, config_path=cfg_path)
    add_provider_model("openrouter", "anthropic/claude-sonnet-4-5", config_path=cfg_path)

    section = _read(cfg_path)["providers"]["openrouter"]
    # Stored under the name that resolves back to openrouter: the bare vendor id
    # resolves to Anthropic, so a gateway's list said the vendor served it.
    assert section["models"] == ["anthropic/claude-sonnet-4-5"]
    assert "anthropic/claude-sonnet-4-5" in get_provider_config("openrouter", config_path=cfg_path).get("models", [])


def test_add_provider_model_is_idempotent(cfg_path: Path) -> None:
    add_provider_model("openai", "gpt-4o", config_path=cfg_path)
    models = add_provider_model("openai", "gpt-4o", config_path=cfg_path)

    assert models == ["gpt-4o"]
    assert _read(cfg_path)["providers"]["openai"]["models"] == ["gpt-4o"]


def test_add_provider_model_appends_in_order(cfg_path: Path) -> None:
    add_provider_model("openai", "gpt-4o", config_path=cfg_path)
    models = add_provider_model("openai", "gpt-4o-mini", config_path=cfg_path)

    assert models == ["gpt-4o", "gpt-4o-mini"]


def test_an_overlay_merges_into_the_row_it_already_had(cfg_path: Path) -> None:
    """A tag added from Settings must not take the description with it.

    The caller states only what it was told -- `_stated_overlay` builds a
    partial dict on purpose -- and `description` has no parameter to be restated
    with at all, so a wholesale write lost anything a person had put there by
    hand the first time they tagged the model.
    """
    add_provider_model(
        "openai",
        "m1",
        overlay={"label": "My Model", "description": "our fine-tune, do not delete"},
        config_path=cfg_path,
    )
    add_provider_model("openai", "m1", overlay={"capabilities": ["reasoning"]}, config_path=cfg_path)

    row = _read(cfg_path)["providers"]["openai"]["modelOverlay"]["m1"]
    assert row["label"] == "My Model"
    assert row["description"] == "our fine-tune, do not delete"
    assert row["capabilities"] == ["reasoning"]


@pytest.mark.parametrize(
    ("existing", "incoming"),
    [("team-model", "hosted-vllm/team-model"), ("hosted-vllm/team-model", "team-model")],
)
@pytest.mark.parametrize(
    "patch",
    [{"capabilities": ["reasoning"]}, {"label": ""}, {"capabilities": []}],
)
def test_overlay_updates_match_model_identity(cfg_path: Path, existing: str, incoming: str, patch: dict) -> None:
    original = {"label": "Team model", "description": "Keep this description", "capabilities": ["function-call"]}
    add_provider_model("hosted_vllm", existing, overlay=original, config_path=cfg_path)
    add_provider_model("hosted_vllm", "other-model", overlay={"label": "Other model"}, config_path=cfg_path)

    models = add_provider_model("hosted_vllm", incoming, overlay=patch, config_path=cfg_path)

    overlays = _read(cfg_path)["providers"]["hosted_vllm"]["modelOverlay"]
    assert models == [existing, "other-model"]
    assert set(overlays) == {incoming, "other-model"}
    for field, value in (original | patch).items():
        assert overlays[incoming][field] == value
    assert overlays["other-model"]["label"] == "Other model"


@pytest.mark.parametrize("clear", [False, True])
def test_overlay_alias_cleanup_preserves_effective_row(cfg_path: Path, clear: bool) -> None:
    cfg_path.write_text(
        json.dumps(
            {
                "providers": {
                    "hosted_vllm": {
                        "models": ["team-model"],
                        "modelOverlay": {
                            "hosted-vllm/team-model": {"label": "Stale name", "description": "Stale description"},
                            "team-model": {"label": "Current name", "description": ""},
                        },
                    }
                }
            }
        )
    )

    patch = {"label": ""} if clear else {"capabilities": ["reasoning"]}
    add_provider_model("hosted_vllm", "hosted-vllm/team-model", overlay=patch, config_path=cfg_path)

    overlays = _read(cfg_path)["providers"]["hosted_vllm"]["modelOverlay"]
    if clear:
        assert overlays == {}
    else:
        assert list(overlays) == ["hosted-vllm/team-model"]
        assert overlays["hosted-vllm/team-model"]["label"] == "Current name"
        assert overlays["hosted-vllm/team-model"]["description"] == ""
        assert overlays["hosted-vllm/team-model"]["capabilities"] == ["reasoning"]


def test_re_adding_corrects_the_field_it_names(cfg_path: Path) -> None:
    """Merging must not turn a correction into an append: re-adding is how a
    person fixes a tag they got wrong, so a restated field replaces."""
    add_provider_model("openai", "m1", overlay={"capabilities": ["reasoning"]}, config_path=cfg_path)
    add_provider_model("openai", "m1", overlay={"capabilities": ["function-call"]}, config_path=cfg_path)

    assert _read(cfg_path)["providers"]["openai"]["modelOverlay"]["m1"]["capabilities"] == ["function-call"]


def test_remove_provider_model(cfg_path: Path) -> None:
    add_provider_model("openai", "gpt-4o", config_path=cfg_path)
    add_provider_model("openai", "gpt-4o-mini", config_path=cfg_path)

    models = remove_provider_model("openai", "gpt-4o", config_path=cfg_path)

    assert models == ["gpt-4o-mini"]
    assert _read(cfg_path)["providers"]["openai"]["models"] == ["gpt-4o-mini"]


def test_remove_absent_model_is_noop(cfg_path: Path) -> None:
    add_provider_model("openai", "gpt-4o", config_path=cfg_path)
    models = remove_provider_model("openai", "not-there", config_path=cfg_path)

    assert models == ["gpt-4o"]


def test_add_provider_model_unknown_provider_raises(cfg_path: Path) -> None:
    with pytest.raises(KeyError):
        add_provider_model("nonexistent_provider", "x", config_path=cfg_path)


# ---------------------------------------------------------------------------
# Endpoints (add_provider_endpoint / remove_provider_endpoint / list_provider_endpoints)
# ---------------------------------------------------------------------------


def test_add_provider_endpoint_appends(cfg_path: Path) -> None:
    endpoints = add_provider_endpoint("openrouter", label="primary", api_key="k1", config_path=cfg_path)

    assert [e.label for e in endpoints] == ["primary"]
    section = _read(cfg_path)["providers"]["openrouter"]
    assert section["endpoints"] == [{"label": "primary", "apiKey": "k1", "apiBase": None, "extraHeaders": None}]


def test_add_provider_endpoint_appends_a_second_label(cfg_path: Path) -> None:
    add_provider_endpoint("openrouter", label="primary", api_key="k1", config_path=cfg_path)
    endpoints = add_provider_endpoint("openrouter", label="backup", api_key="k2", config_path=cfg_path)

    assert [e.label for e in endpoints] == ["primary", "backup"]


def test_add_provider_endpoint_same_label_replaces_wholesale(cfg_path: Path) -> None:
    add_provider_endpoint(
        "openrouter",
        label="primary",
        api_key="k1",
        api_base="https://old.example.com",
        extra_headers={"X-Old": "1"},
        config_path=cfg_path,
    )
    endpoints = add_provider_endpoint("openrouter", label="primary", api_key="k2", config_path=cfg_path)

    # A field omitted on the replacement is gone, not carried over from the old
    # entry: this is a replace, not a merge.
    assert len(endpoints) == 1
    assert endpoints[0].api_key == "k2"
    assert endpoints[0].api_base is None
    assert endpoints[0].extra_headers is None


def test_add_provider_endpoint_with_api_base_and_headers(cfg_path: Path) -> None:
    endpoints = add_provider_endpoint(
        "openrouter",
        label="eu",
        api_key="k1",
        api_base="https://eu.example.com",
        extra_headers={"X-Region": "eu"},
        config_path=cfg_path,
    )

    assert endpoints[0].api_base == "https://eu.example.com"
    assert endpoints[0].extra_headers == {"X-Region": "eu"}


def test_add_provider_endpoint_unknown_provider_raises(cfg_path: Path) -> None:
    with pytest.raises(KeyError):
        add_provider_endpoint("nonexistent_provider", label="x", api_key="k", config_path=cfg_path)


def test_add_provider_endpoint_refuses_an_empty_key_for_a_key_based_provider(cfg_path: Path) -> None:
    """The write-time half of the rule: an endpoint with no key is a request
    that will 401, so a key-based provider refuses to persist one -- the same
    check the picker and the CLI both need, decided once in the ops layer.
    """
    with pytest.raises(RuntimeError, match="api_key"):
        add_provider_endpoint("openrouter", label="a", api_base="https://a.example/v1", config_path=cfg_path)


def test_add_provider_endpoint_allows_an_empty_key_for_a_local_deployment(cfg_path: Path) -> None:
    """Derived from the registry's credential shape (``auth_shape``), not
    a hardcoded vendor list: a local deployment has no key to give."""
    endpoints = add_provider_endpoint(
        "hosted_vllm", label="a", api_base="http://10.0.0.5:8000/v1", config_path=cfg_path
    )

    assert endpoints[0].api_key == ""
    assert endpoints[0].api_base == "http://10.0.0.5:8000/v1"


@pytest.mark.parametrize("provider", ["azure_openai", "github_copilot"])
def test_add_provider_endpoint_rejects_providers_that_cannot_rotate(provider: str, cfg_path: Path) -> None:
    """Azure connects through a dedicated client, github_copilot through OAuth --
    neither takes an ``endpoints`` list. ``make_provider`` already refused this
    at build time; the write path must refuse it before ever touching disk,
    not accept a section that starts up broken."""
    with pytest.raises(RuntimeError, match="does not support multiple endpoints"):
        add_provider_endpoint(provider, label="x", api_key="k", config_path=cfg_path)

    assert not cfg_path.exists()


def test_add_provider_endpoint_still_accepts_a_plain_api_key_provider(cfg_path: Path) -> None:
    """openrouter is a plain API-key vendor reached through litellm -- the one
    shape ``endpoints`` is meaningful for -- and must be unaffected by the
    guard above."""
    endpoints = add_provider_endpoint("openrouter", label="primary", api_key="k1", config_path=cfg_path)
    assert [e.label for e in endpoints] == ["primary"]


def test_remove_provider_endpoint(cfg_path: Path) -> None:
    add_provider_endpoint("openrouter", label="primary", api_key="k1", config_path=cfg_path)
    add_provider_endpoint("openrouter", label="backup", api_key="k2", config_path=cfg_path)

    endpoints = remove_provider_endpoint("openrouter", "primary", config_path=cfg_path)

    assert [e.label for e in endpoints] == ["backup"]
    section = _read(cfg_path)["providers"]["openrouter"]
    assert [e["label"] for e in section["endpoints"]] == ["backup"]


def test_remove_absent_endpoint_is_noop(cfg_path: Path) -> None:
    add_provider_endpoint("openrouter", label="primary", api_key="k1", config_path=cfg_path)

    endpoints = remove_provider_endpoint("openrouter", "not-there", config_path=cfg_path)

    assert [e.label for e in endpoints] == ["primary"]


def test_remove_provider_endpoint_unknown_provider_raises(cfg_path: Path) -> None:
    with pytest.raises(KeyError):
        remove_provider_endpoint("nonexistent_provider", "x", config_path=cfg_path)


def test_list_provider_endpoints_redacts_api_key(cfg_path: Path) -> None:
    add_provider_endpoint(
        "openrouter",
        label="primary",
        api_key="k1",
        api_base="https://example.com",
        config_path=cfg_path,
    )

    out = list_provider_endpoints("openrouter", config_path=cfg_path)

    assert out == [
        {"label": "primary", "api_key": "****set****", "api_base": "https://example.com", "extra_headers": None}
    ]


def test_list_provider_endpoints_reports_empty_key(cfg_path: Path) -> None:
    # hosted_vllm: a key-based provider (openrouter) now refuses to persist a
    # keyless endpoint -- see the write-time tests above.
    add_provider_endpoint("hosted_vllm", label="primary", api_base="http://localhost:8000/v1", config_path=cfg_path)

    out = list_provider_endpoints("hosted_vllm", config_path=cfg_path)

    assert out[0]["api_key"] == "(empty)"


def test_list_provider_endpoints_redacts_extra_header_values(cfg_path: Path) -> None:
    add_provider_endpoint(
        "openrouter",
        label="primary",
        api_key="k1",
        extra_headers={"X-Region": "eu-secret"},
        config_path=cfg_path,
    )

    out = list_provider_endpoints("openrouter", config_path=cfg_path)

    assert out[0]["extra_headers"] == {"X-Region": "****set****"}


def test_list_provider_endpoints_shows_the_inherited_flat_address(cfg_path: Path) -> None:
    """An entry written with only ``--label``/``--api-key`` runs against the
    section's flat address (see ``provider_endpoints``); the display face must
    show that resolved address, not an empty field the user reads as "the
    config did not take"."""
    from raven.config.update_providers import set_provider_fields

    set_provider_fields(
        "openrouter", {"api_key": "flat-key", "api_base": "https://shared.example/v1"}, config_path=cfg_path
    )
    add_provider_endpoint("openrouter", label="a", api_key="k1", config_path=cfg_path)

    out = list_provider_endpoints("openrouter", config_path=cfg_path)

    assert out == [
        {"label": "a", "api_key": "****set****", "api_base": "https://shared.example/v1", "extra_headers": None}
    ]


def test_list_provider_endpoints_default_when_none_configured(cfg_path: Path) -> None:
    assert list_provider_endpoints("openrouter", config_path=cfg_path) == []


def test_list_provider_endpoints_unknown_provider_raises(cfg_path: Path) -> None:
    with pytest.raises(KeyError):
        list_provider_endpoints("nonexistent_provider", config_path=cfg_path)


def test_malformed_config_refuses_write_and_preserves_file(cfg_path: Path) -> None:
    # REGRESSION: a present-but-unparseable config must NOT be clobbered.
    from raven.config.loader import ConfigReadError

    original = '{\n  "providers": {"openai": {"apiKey": "sk-o"}},\n  // comment => invalid JSON\n}\n'
    cfg_path.write_text(original, encoding="utf-8")
    with pytest.raises(ConfigReadError):
        set_provider_fields("openai", {"api_key": "sk-x"}, config_path=cfg_path)
    assert cfg_path.read_text(encoding="utf-8") == original  # untouched


def _codex_credential(payload: str = '{"access_token": "live"}') -> None:
    """The probe checks the file before it asks the account: the two failures are
    not fixed by the same thing, so they must not read the same."""
    from raven.config.paths import get_oauth_dir

    codex_dir = get_oauth_dir() / "chatgpt"
    codex_dir.mkdir(parents=True, exist_ok=True)
    (codex_dir / "auth.json").write_text(payload, encoding="utf-8")


def test_probing_codex_asks_the_endpoint_that_backend_serves(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The generic probe requests ``{api_base}/v1/models``, which this backend does
    not serve -- a valid OAuth credential came back refused, reading as a bad key.
    Its catalogue is both the credential check and the list of usable models."""
    _codex_credential()
    monkeypatch.setattr(
        "raven.providers.codex_catalog.account_models",
        lambda timeout=5.0, strict=False: ("gpt-5.6-sol", "gpt-5.4"),
    )

    result = probe_provider("openai_codex", config_path=cfg_path)

    assert result["ok"] is True
    assert result["status"] == "valid"
    assert result["models_count"] == 2
    assert result["model_ids"] == ["gpt-5.6-sol", "gpt-5.4"]


def test_probing_codex_without_a_usable_credential_says_so(
    cfg_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "raven.providers.chatgpt_token.access_token_and_account",
        lambda: ("token", "acct"),
    )
    monkeypatch.setattr("raven.providers.codex_catalog.account_models", lambda timeout=5.0: ())

    result = probe_provider("openai_codex", config_path=cfg_path)

    assert result["ok"] is False
    assert result["status"] == "oauth_token_missing"
    assert "provider login" in result["error"]


def test_probing_codex_reports_an_unreachable_catalogue_as_a_network_problem(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The forgiving reader answers an empty list for every failure, which reads as
    "this account has nothing". Only one of those two is fixed by signing in, and
    the recovery menus branch on this status to decide what to offer."""
    _codex_credential()

    def unreachable(timeout=5.0, strict=False):
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr("raven.providers.codex_catalog.account_models", unreachable)

    result = probe_provider("openai_codex", config_path=cfg_path)

    assert result["status"] == "network_error", result
    assert "provider login" not in result["error"], "sent to sign in over a network fault"


def test_probing_codex_keeps_a_revoked_credential_on_the_path_that_can_fix_it(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A credential the account no longer honours reaches the catalogue and comes
    back empty. Reporting that as a network fault put it in the recovery branch
    that offers only Retry -- signing in again, the one thing that fixes it, is
    offered by the other branch."""
    _codex_credential('{"refresh_token": "revoked"}')
    monkeypatch.setattr(
        "raven.providers.codex_catalog.account_models",
        lambda timeout=5.0, strict=False: (),
    )

    result = probe_provider("openai_codex", config_path=cfg_path)

    assert result["status"] == "oauth_token_missing", result
    assert "provider login openai-codex" in result["error"]


def test_probing_copilot_with_no_credential_does_not_start_a_device_flow(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LiteLLM's copilot authenticator logs in when it finds no token -- a device
    code printed underneath ``provider test`` and a wait for someone to paste it.
    Nothing may reach it before the credential on disk has been seen."""

    def never(self):  # pragma: no cover - reached only if the guard is gone
        raise AssertionError("the authenticator was asked for a key with no credential")

    monkeypatch.setattr(
        "litellm.llms.github_copilot.authenticator.Authenticator.get_api_key",
        never,
    )

    result = probe_provider("github_copilot", config_path=cfg_path)

    assert result["ok"] is False
    assert result["status"] == "oauth_token_missing"
    assert "provider login github-copilot" in result["error"]


def test_probing_copilot_reads_its_own_credential_not_another_providers(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both providers store a credential under the same OAuth directory, and the
    one the probe reports on has to be the one it was asked about."""
    from raven.config.paths import get_oauth_dir

    assert oauth_home in get_oauth_dir().parents
    codex_dir = get_oauth_dir() / "chatgpt"
    codex_dir.mkdir(parents=True, exist_ok=True)
    (codex_dir / "auth.json").write_text('{"access_token": "codex-token"}', encoding="utf-8")

    monkeypatch.setattr(
        "litellm.llms.github_copilot.authenticator.Authenticator.get_api_key",
        lambda self: (_ for _ in ()).throw(AssertionError("asked without a copilot credential")),
    )

    result = probe_provider("github_copilot", config_path=cfg_path)

    assert result["status"] == "oauth_token_missing"
    assert "github-copilot" in result["error"]


def _seed_copilot_credential(monkeypatch: pytest.MonkeyPatch, *, api_base: str | None) -> None:
    """A signed-in seat: a device token on disk, plus what the driver reads from
    the API key it exchanges it for."""
    from raven.config.update_providers import copilot_token_dir

    token_dir = copilot_token_dir()
    token_dir.mkdir(parents=True, exist_ok=True)
    (token_dir / "access-token").write_text("gho_device_token", encoding="utf-8")
    monkeypatch.setattr(
        "litellm.llms.github_copilot.authenticator.Authenticator.get_api_key",
        lambda self: "tid=copilot-api-key",
    )
    monkeypatch.setattr(
        "litellm.llms.github_copilot.authenticator.Authenticator.get_api_base",
        lambda self: api_base,
    )


def test_probing_copilot_asks_the_endpoint_the_credential_names(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A signed-in seat has to be able to come back ok.

    The endpoint is not in the registry -- it arrives with the credential -- and
    the backend refuses a request carrying only an ``Authorization`` header, so
    the generic probe could reach neither: it answered "api_base is empty" before
    asking, and asking its way would have read a working seat as a bad key.
    """
    _seed_copilot_credential(monkeypatch, api_base="https://api.githubcopilot.com")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)

        return httpx.Response(200, json={"data": [{"id": "gpt-4o"}, {"id": "claude-sonnet-4.5"}]})

    result = probe_provider("github_copilot", config_path=cfg_path, transport=_mock_transport(handler))

    assert result["ok"] is True, result
    assert result["models_count"] == 2
    assert result["model_ids"] == ["gpt-4o", "claude-sonnet-4.5"]
    assert str(seen[0].url) == "https://api.githubcopilot.com/models", "asked the generic /v1/models shape"
    assert seen[0].headers["authorization"] == "Bearer tid=copilot-api-key"
    # The headers that tell the backend an editor is asking. Without them a valid
    # seat is refused, which the probe would report as a bad credential.
    assert seen[0].headers["copilot-integration-id"] == "vscode-chat"
    assert seen[0].headers["editor-version"].startswith("vscode/")


def test_a_copilot_credential_without_an_endpoint_is_a_credential_problem(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The endpoint lives in the API key file, so its absence is that file being
    unusable -- not a provider missing configuration the user could supply."""
    _seed_copilot_credential(monkeypatch, api_base=None)

    def never(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("a request went out with no endpoint")

    result = probe_provider("github_copilot", config_path=cfg_path, transport=_mock_transport(never))

    assert result["status"] == "oauth_token_missing"
    assert "provider login github-copilot" in result["error"]


@pytest.mark.parametrize(
    "slug",
    [p.name for p in __import__("raven.providers.registry", fromlist=["PROVIDERS"]).PROVIDERS if p.is_oauth],
)
def test_every_oauth_family_has_its_own_credential_check(
    slug: str,
    cfg_path: Path,
    oauth_home: Path,
) -> None:
    """Each family stores its credential its own way, so each needs its own check.
    Defaulting to another family's reads the wrong file and can start that
    provider's device flow behind a probe -- which is what happened when copilot
    shared codex's. A family added without a check of its own lands here."""
    result = probe_provider(slug, config_path=cfg_path, timeout_s=3)

    assert result["status"] == "oauth_token_missing", result
    assert "has no credential check" not in (result["error"] or ""), (
        f"{slug} falls through to another family's credential check"
    )
    assert "provider login" in (result["error"] or "").lower(), result["error"]


def test_probing_codex_offers_a_sign_in_when_the_credential_is_the_problem(
    cfg_path: Path,
    oauth_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A token that cannot be produced any more is fixed by signing in again, and
    the recovery menu offers that on this status. Reported as a network fault it
    landed on the branch that offers only Retry -- which cannot fix it."""
    _codex_credential('{"refresh_token": "revoked"}')

    def cannot_produce_a_token(timeout=5.0, strict=False):
        raise RuntimeError("could not renew the ChatGPT credential")

    monkeypatch.setattr("raven.providers.codex_catalog.account_models", cannot_produce_a_token)

    result = probe_provider("openai_codex", config_path=cfg_path)

    assert result["status"] == "oauth_token_missing", result
    assert "could not renew" in result["error"]


def test_a_model_stored_one_way_is_removed_by_the_other(cfg_path: Path) -> None:
    """Deletion matches the model, not the spelling.

    The two write paths disagreed for most providers, so a list could hold one
    model as both `glm-4.6` and `zai/glm-4.6`. Removing either string left the
    other behind, and the call reported success.
    """
    from raven.config.update_providers import add_provider_model, remove_provider_model

    add_provider_model("zai", "glm-4.6", config_path=cfg_path)
    remaining = remove_provider_model("zai", "zai/glm-4.6", config_path=cfg_path)
    assert remaining == []


def test_the_same_model_in_two_spellings_is_added_once(cfg_path: Path) -> None:
    from raven.config.update_providers import add_provider_model

    add_provider_model("zai", "zai/glm-4.6", config_path=cfg_path)
    assert add_provider_model("zai", "glm-4.6", config_path=cfg_path) == ["zai/glm-4.6"]


def test_the_cli_writes_a_model_id_the_way_every_other_path_does(cfg_path: Path) -> None:
    """`provider set --models` is the third write path and skipped the contract.

    It stored a bare id while the picker and the wizard stored a qualified one.
    Identity still matched so nothing visibly broke -- which is how the two
    spellings coexisted the last time, right up until a delete matched neither.
    """
    from raven.providers.wire import stored_model_id

    set_provider_fields("anthropic", {"models": "claude-opus-4-8,anthropic/claude-sonnet-5"}, config_path=cfg_path)

    stored = _read(cfg_path)["providers"]["anthropic"]["models"]
    assert stored == ["anthropic/claude-opus-4-8", "anthropic/claude-sonnet-5"]
    assert stored[0] == stored_model_id("anthropic", "claude-opus-4-8")


# ---------------------------------------------------------------------------
# Providers that ship no default address: the probe used to call them unconfigured
# ---------------------------------------------------------------------------


def test_a_vendor_litellm_knows_the_address_of_is_actually_probed(cfg_path: Path) -> None:
    """Ten providers carry no ``default_api_base``, and this returned
    ``not_configured`` for every one of them -- telling a correctly configured
    install to set the key it had already set. LiteLLM knows where four of them
    live, because it is the thing that sends their requests.
    """
    _seed_key(cfg_path, "groq", "sk-groq")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(401, json={"error": "bad key"})

    result = probe_provider("groq", config_path=cfg_path, transport=_mock_transport(handler))

    assert seen, "the probe never left the building"
    assert "groq.com" in seen[0], seen
    assert result["status"] == "invalid_key", "a bad key is now distinguishable from an unconfigured one"


def test_a_vendor_with_no_catalogue_endpoint_is_reported_as_unprobed_not_unconfigured(
    cfg_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vendor that keeps its address inside its SDK has no ``/models`` to ping
    and nothing the user could supply. The key is there; this probe simply
    cannot reach the vendor. Saying so is the honest answer, and it is not a
    failure.

    This used to name three vendors, and each turned out to publish a
    catalogue after all -- see ``_CATALOGUE_SHAPES``, which now probes them
    where they actually answer. OpenAI was the last vendor in the registry the
    rule fitted, so its entry is taken out here to keep the rule pinned for the
    next one that has nowhere to be asked."""
    from raven.config import update_providers

    monkeypatch.delitem(update_providers._CATALOGUE_SHAPES, "openai")
    _seed_key(cfg_path, "openai", "sk-openai")

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not be reached
        raise AssertionError(f"nothing should have been sent: {request.url}")

    result = probe_provider("openai", config_path=cfg_path, transport=_mock_transport(handler))

    assert result["status"] == "no_probe_endpoint"
    assert result["ok"] is False
    assert "credential present" in result["error"]


def test_a_provider_that_genuinely_needs_an_address_still_says_so(cfg_path: Path) -> None:
    """A self-hosted deployment and an Azure resource are addresses only the user
    knows, so ``not_configured`` is the truth for those two -- the change must not
    turn a real gap into a shrug."""
    for name in ("hosted_vllm", "azure_openai"):
        _seed_key(cfg_path, name, "sk-x")
        result = probe_provider(name, config_path=cfg_path, transport=_mock_transport(lambda r: httpx.Response(200)))
        assert result["status"] == "not_configured", name


def test_a_404_from_an_address_we_guessed_is_not_reported_as_a_broken_key(cfg_path: Path) -> None:
    """The address LiteLLM sends completions to need not list any models.

    DeepSeek's ``/beta`` was the case that showed it, and this used to drive
    DeepSeek, until its catalogue was filed in ``_CATALOGUE_SHAPES``; Z.ai still
    reaches the probe through a derived address. A 404 never says anything
    about a credential, so surfacing it as a failure would be the original lie
    in a new spelling. A 404 from an address the *user* supplied is different
    -- that is a typo they need to see -- so this only applies where the
    address was derived.
    """
    _seed_key(cfg_path, "zai", "sk-zai")

    derived = probe_provider(
        "zai",
        config_path=cfg_path,
        transport=_mock_transport(lambda r: httpx.Response(404, json={"error": "not found"})),
    )
    assert derived["status"] == "no_probe_endpoint"

    set_provider_fields("zai", {"api_base": "https://typo.example.com/v1"}, config_path=cfg_path)
    typed = probe_provider(
        "zai",
        config_path=cfg_path,
        transport=_mock_transport(lambda r: httpx.Response(404, json={"error": "not found"})),
    )
    assert typed["status"] == "http_404", "a user's own wrong address must still surface"


def test_probing_a_login_prompting_provider_never_asks_litellm_to_resolve_it(cfg_path: Path) -> None:
    """Resolving a Copilot id resolves its credentials on the way.

    With no token file that prints a device code to stdout and blocks; deriving
    the address before the branch that handles Copilot separately hung this one
    probe on that login. Recorded rather than raised, because the
    derivation swallows exceptions to fall through -- a probe that raises is
    caught and proves nothing.
    """
    import litellm

    asked: list[str] = []

    def _record(*args, **kwargs):
        asked.append(str(kwargs.get("model") or (args[0] if args else "?")))
        raise Exception("unmapped")

    original = litellm.get_llm_provider
    litellm.get_llm_provider = _record
    try:
        probe_provider("github_copilot", config_path=cfg_path, transport=_mock_transport(lambda r: httpx.Response(200)))
    finally:
        litellm.get_llm_provider = original

    assert not asked, f"a login-prompting id was handed to LiteLLM: {asked}"


@pytest.mark.parametrize("spec", [s for s in _PROVIDERS if s.is_oauth], ids=lambda s: s.name)
def test_an_oauth_provider_is_never_resolved_through_litellm_for_its_address(spec, cfg_path: Path) -> None:
    """Resolving one of these resolves its credentials on the way, which prints a
    device code and blocks.

    Asserted per OAuth provider rather than for the one that broke: the guard
    used to be asked about the *wire* form of the id, and `wire_model` strips the
    provider name outright for the codex and azure shapes -- so it was handed a
    bare "probe-model" and saw nothing to object to. Today that is masked by
    those providers having an address already; it would come back the moment one
    did not.
    """
    import litellm

    from raven.config.update_providers import _litellm_api_base

    asked: list[str] = []

    def _record(*args, **kwargs):
        asked.append(str(kwargs.get("model") or (args[0] if args else "?")))
        raise Exception("unmapped")

    original = litellm.get_llm_provider
    litellm.get_llm_provider = _record
    try:
        assert _litellm_api_base(spec) == ""
    finally:
        litellm.get_llm_provider = original

    assert not asked, f"{spec.name}: handed to LiteLLM anyway ({asked})"


def test_a_vendor_with_no_address_is_probed_where_it_actually_publishes(cfg_path: Path) -> None:
    """Anthropic and Google keep their catalogue off the OpenAI path.

    Neither ships a ``default_api_base`` and LiteLLM holds their address inside
    its SDK, so the generic probe had nowhere to ask and told a working key it
    could not be checked. The address and the header both come from the table,
    and Google's ``models/`` prefix comes off the ids on the way back.
    """
    _seed_key(cfg_path, "gemini", "AIza-TEST")
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["goog"] = request.headers.get("x-goog-api-key")
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"models": [{"name": "models/gemini-3-pro"}]})

    result = probe_provider("gemini", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is True
    assert "generativelanguage.googleapis.com/v1beta/models" in seen["url"]
    assert seen["goog"] == "AIza-TEST"
    assert seen["auth"] is None
    assert result["model_ids"] == ["gemini-3-pro"]


def test_an_address_of_ones_own_keeps_the_shape_that_address_speaks(cfg_path: Path) -> None:
    """A section pointed at an api_base is pointed at somebody's proxy, and a
    proxy speaks the OpenAI shape. Answering it with Google's header would break
    a probe that works today, so the table only fills the empty case."""
    _seed_key(cfg_path, "anthropic", "sk-ant-x")
    set_provider_fields("anthropic", {"api_base": "https://proxy.test/v1"}, config_path=cfg_path)
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"data": []})

    result = probe_provider("anthropic", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is True
    assert seen["url"] == "https://proxy.test/v1/models"
    assert seen["auth"] == "Bearer sk-ant-x"


@pytest.mark.parametrize(
    ("slug", "key", "api_base", "header", "listed_at"),
    [
        (
            "gemini",
            "AIza-TEST",
            "https://generativelanguage.googleapis.com/v1beta",
            "x-goog-api-key",
            "https://generativelanguage.googleapis.com/v1beta/models",
        ),
        (
            "gemini",
            "AIza-TEST",
            "https://generativelanguage.googleapis.com/",
            "x-goog-api-key",
            "https://generativelanguage.googleapis.com/v1beta/models",
        ),
        ("anthropic", "sk-ant-x", "https://api.anthropic.com/v1", "x-api-key", "https://api.anthropic.com/v1/models"),
    ],
)
def test_the_vendors_own_address_is_probed_the_way_that_vendor_answers(
    cfg_path: Path, slug: str, key: str, api_base: str, header: str, listed_at: str
) -> None:
    """The vendor's own address -- its bare host, or the root its catalogue hangs
    from -- is nobody's proxy, so the rule above does not reach it.

    A section pointed at Google's own host was sent a bearer token, which Google's
    native routes read as an OAuth token and refuse with 401 whatever the key --
    and the settings dialog told the user the provider rejected a key that works.
    The address is written to the file directly: the settings write stores
    Google's bare host as no address at all, and an endpoint or a hand edit is
    how a section still holds it."""
    _seed_key(cfg_path, slug, key)
    data = _read(cfg_path)
    data["providers"][slug]["apiBase"] = api_base
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get(header)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"data": [], "models": []})

    result = probe_provider(slug, config_path=cfg_path, transport=_mock_transport(handler))
    assert result["ok"] is True
    assert seen["url"].startswith(listed_at)
    assert seen["key"] == key
    assert seen["auth"] is None


@pytest.mark.parametrize(
    ("slug", "api_base", "asked_at"),
    [
        ("openai", "https://api.openai.com/v1/chat/completions", "https://api.openai.com/v1/chat/completions/models"),
        ("openai", "https://api.openai.com:8443/v1", "https://api.openai.com:8443/v1/models"),
        (
            "anthropic",
            "https://api.anthropic.com/mycorp-gateway/v1",
            "https://api.anthropic.com/mycorp-gateway/v1/models",
        ),
    ],
)
def test_an_address_on_the_vendors_host_that_is_not_its_own_is_asked_where_it_points(
    cfg_path: Path, slug: str, api_base: str, asked_at: str
) -> None:
    """Only the vendor's own address stands for its catalogue. Another port, or a
    path below the root -- an endpoint pasted whole -- is not where the vendor
    answers, and taking it for the vendor answered from the vendor's catalogue,
    so a typo there read as a verified key. Asked where it points, it reads as
    the 404 it is, the way it does on any other host."""
    _seed_key(cfg_path, slug, "k-test")
    set_provider_fields(slug, {"api_base": api_base}, config_path=cfg_path)
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(404, json={"error": {"message": "not found"}})

    result = probe_provider(slug, config_path=cfg_path, transport=_mock_transport(handler))
    assert seen == [(asked_at, "Bearer k-test")]
    assert result["status"] == "http_404"


@pytest.mark.parametrize("slug", ["gemini", "openai", "groq"])
def test_an_address_that_does_not_parse_is_reported_not_raised(
    cfg_path: Path, monkeypatch: pytest.MonkeyPatch, slug: str
) -> None:
    """``urlsplit`` raises on an address that does not parse -- ``http://[``
    opens an IPv6 literal it never closes -- and a probe whose contract is a
    dict, never an exception, let that error out, so the settings dialog saw an
    internal error. Such an address is no vendor's own: it is asked on the
    generic path, and its failure reads as the network error it is, which needs
    the proxy lookup after the failed request to survive it too. The real error
    branch runs here, which an injected transport would skip."""
    monkeypatch.undo()
    asked: list[str] = []

    def refuse(self, url, **kwargs):
        asked.append(url)
        raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(httpx.Client, "get", refuse)
    _seed_key(cfg_path, slug, "k-test")
    set_provider_fields(slug, {"api_base": "http://["}, config_path=cfg_path)

    result = probe_provider(slug, config_path=cfg_path, timeout_s=5)
    assert asked == ["http://[/v1/models"]
    assert result["status"] == "network_error"


@pytest.mark.parametrize(
    ("slug", "stored", "listed_at"),
    [
        ("openai", None, "https://api.openai.com/v1/models"),
        ("deepseek", None, "https://api.deepseek.com/v1/models"),
        ("deepseek", "https://api.deepseek.com/beta", "https://api.deepseek.com/v1/models"),
    ],
)
def test_a_vendor_no_stored_address_reaches_is_asked_where_it_lists_its_models(
    cfg_path: Path, slug: str, stored: str | None, listed_at: str
) -> None:
    """A section holds no address once the settings dialog stops storing the one
    it only shows, and for these two that left the probe nowhere useful to ask.
    LiteLLM keeps OpenAI's address inside its SDK, so nothing was sent and a
    working key read as unprobed; it sends DeepSeek's completions to ``/beta``,
    which lists no models, so the probe was refused there. Both list their
    models at a fixed address that takes the bearer token. A DeepSeek section
    still holding ``/beta`` from before its shown address moved is on the
    vendor's own host, so it is asked there too."""
    _seed_key(cfg_path, slug, "sk-test")
    if stored:
        set_provider_fields(slug, {"api_base": stored}, config_path=cfg_path)
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("authorization")))
        if str(request.url) == listed_at:
            return httpx.Response(200, json={"data": [{"id": "m1"}]})
        return httpx.Response(404, json={"error": "not found"})

    result = probe_provider(slug, config_path=cfg_path, transport=_mock_transport(handler))
    assert seen == [(listed_at, "Bearer sk-test")]
    assert result["status"] == "valid"
    assert result["model_ids"] == ["m1"]


def test_google_naming_the_key_wrong_reads_as_a_refused_key(cfg_path: Path) -> None:
    """Google refuses a key it does not know with 400, not the 401 the status
    table maps: INVALID_ARGUMENT, with an ErrorInfo reason of API_KEY_INVALID.
    The body below is what generativelanguage.googleapis.com returned for a
    made-up key. Read by status alone it was ``http_400``, "couldn't verify",
    for a key the vendor named as wrong; any other 400 still reads as one."""
    _seed_key(cfg_path, "gemini", "AIza-WRONG")
    refused = {
        "error": {
            "code": 400,
            "message": "API key not valid. Please pass a valid API key.",
            "status": "INVALID_ARGUMENT",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "API_KEY_INVALID",
                    "domain": "googleapis.com",
                    "metadata": {"service": "generativelanguage.googleapis.com"},
                },
                {
                    "@type": "type.googleapis.com/google.rpc.LocalizedMessage",
                    "locale": "en-US",
                    "message": "API key not valid. Please pass a valid API key.",
                },
            ],
        }
    }
    malformed = {"error": {"code": 400, "message": "Invalid page size.", "status": "INVALID_ARGUMENT"}}

    result = probe_provider(
        "gemini", config_path=cfg_path, transport=_mock_transport(lambda _r: httpx.Response(400, json=refused))
    )
    assert result["status"] == "invalid_key"
    assert result["http_status"] == 400
    assert result["ok"] is False

    result = probe_provider(
        "gemini", config_path=cfg_path, transport=_mock_transport(lambda _r: httpx.Response(400, json=malformed))
    )
    assert result["status"] == "http_400"


def test_a_full_catalogue_asks_the_sibling_endpoints_a_probe_does_not(cfg_path: Path) -> None:
    """OpenRouter files its embedders and image models away from ``/models``.

    A key that works listed 428 of the 511 models it serves, and none of the
    embedders. The credential check still asks once -- three requests to answer
    the same question would make ``provider test`` three times as slow.
    """
    _seed_key(cfg_path, "openrouter", "sk-or-test")
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path.endswith("/embeddings/models"):
            return httpx.Response(200, json={"data": [{"id": "voyageai/voyage-code-4"}]})
        if request.url.path.endswith("/images/models"):
            return httpx.Response(200, json={"data": [{"id": "microsoft/mai-image-2.6"}]})
        return httpx.Response(200, json={"data": [{"id": "openai/gpt-6"}]})

    probe = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler))
    assert probe["model_ids"] == ["openai/gpt-6"]
    assert len(asked) == 1

    asked.clear()
    full = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler), full_catalogue=True)
    assert len(asked) == 3
    assert full["model_ids"] == ["openai/gpt-6", "voyageai/voyage-code-4", "microsoft/mai-image-2.6"]
    assert full["models_count"] == 3
    # The endpoint a model was listed at is better evidence than its name:
    # nothing in "voyage-code-4" says embedding.
    assert full["implied_capabilities"] == {
        "voyageai/voyage-code-4": "embedding",
        "microsoft/mai-image-2.6": "image-generation",
    }


def test_a_models_payload_carries_each_model_s_own_output_modalities(cfg_path: Path) -> None:
    """The per-model fields are what a kind is decided from.

    Ids alone were all the probe kept, which left an uncatalogued model with
    nothing to classify it by but its name. OpenRouter puts the outputs under
    ``architecture``; a row that declares nothing is not listed at all.
    """
    _seed_key(cfg_path, "openrouter", "sk-or-test")
    payload = {
        "data": [
            {"id": "openai/gpt-image-2.5", "architecture": {"output_modalities": ["image"]}},
            {"id": "openai/gpt-6", "architecture": {"output_modalities": ["text"]}},
            {"id": "openai/embed-4", "architecture": {"output_modalities": ["embeddings"]}},
            {"id": "vendor/legacy", "object": "model"},
        ]
    }

    probe = probe_provider(
        "openrouter", config_path=cfg_path, transport=_mock_transport(lambda _r: httpx.Response(200, json=payload))
    )

    assert probe["model_facts"] == {
        "openai/gpt-image-2.5": {"capabilities": [], "output_modalities": ["image"]},
        "openai/gpt-6": {"capabilities": [], "output_modalities": ["text"]},
        # OpenRouter's spelling for an embedder's output, in the shared vocabulary.
        "openai/embed-4": {"capabilities": [], "output_modalities": ["vector"]},
    }


def test_a_models_payload_carries_a_top_level_field_and_a_gateway_s_endpoint_type(cfg_path: Path) -> None:
    """DeepSeek states the field at the top level; a new-api gateway names the
    endpoint that serves the model instead. Both are per-model vendor facts."""
    _seed_key(cfg_path, "deepseek", "sk-ds")
    payload = {
        "data": [
            {"id": "deepseek-v4", "output_modalities": ["text"]},
            {"id": "gpt-image-2.5", "supported_endpoint_types": ["image-generation"]},
            {"id": "bge-m3", "supported_endpoint_types": ["embeddings"]},
            {"id": "MiniMax-M3"},
        ]
    }

    probe = probe_provider(
        "deepseek", config_path=cfg_path, transport=_mock_transport(lambda _r: httpx.Response(200, json=payload))
    )

    assert probe["model_facts"] == {
        "deepseek-v4": {"capabilities": [], "output_modalities": ["text"]},
        "gpt-image-2.5": {"capabilities": ["image-generation"], "output_modalities": []},
        "bge-m3": {"capabilities": ["embedding"], "output_modalities": []},
    }


def test_a_sibling_that_answers_200_with_the_wrong_shape_costs_only_itself(cfg_path: Path) -> None:
    """The 500 case above is the easy half. A sibling can also answer 200 with a
    body that is not a catalogue at all -- an error object, a bare list, an html
    error page parsed as json -- and that used to raise `TypeError` out of the
    whole probe, taking the main list down with it. `model.fetch_models` calls
    this with no guard, so it took the Settings fetch button down too.
    """
    _seed_key(cfg_path, "openrouter", "sk-or-test")

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path.endswith("/models")
            and "embeddings" not in request.url.path
            and "images" not in request.url.path
        ):
            return httpx.Response(200, json={"data": [{"id": "openai/gpt-6"}]})
        return httpx.Response(200, json={"error": "no such collection"})

    full = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler), full_catalogue=True)
    assert full["ok"] is True
    assert full["model_ids"] == ["openai/gpt-6"]
    assert full["implied_capabilities"] == {}


def test_a_sibling_endpoint_that_fails_costs_its_own_models_and_nothing_else(cfg_path: Path) -> None:
    """The credential is plainly working -- the main list came back.

    So an extra catalogue refusing, or going away entirely, is nothing to add
    rather than a failed probe.
    """
    _seed_key(cfg_path, "openrouter", "sk-or-test")

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path.endswith("/models")
            and "embeddings" not in request.url.path
            and "images" not in request.url.path
        ):
            return httpx.Response(200, json={"data": [{"id": "openai/gpt-6"}]})
        return httpx.Response(500, json={"error": "down"})

    full = probe_provider("openrouter", config_path=cfg_path, transport=_mock_transport(handler), full_catalogue=True)
    assert full["ok"] is True
    assert full["model_ids"] == ["openai/gpt-6"]
    assert full["implied_capabilities"] == {}


# ---------------------------------------------------------------------------
# resolve_provider_credentials
# ---------------------------------------------------------------------------


class TestResolveProviderCredentials:
    """The address and key a request would actually go out on.

    Unredacted, for a caller about to make the call rather than draw a screen,
    and the same selection ``test_provider`` makes -- so a caller reaching a
    provider through here reaches the address the runtime would.
    """

    def test_a_configured_key_resolves_with_the_specs_address(self, cfg_path: Path) -> None:
        from raven.config.update_providers import resolve_provider_credentials, set_provider_fields

        set_provider_fields("siliconflow", {"api_key": "sk-live"}, config_path=cfg_path)

        resolved = resolve_provider_credentials("siliconflow", config_path=cfg_path)

        # No address configured, so the spec's default -- the same fallback the
        # request path takes.
        assert resolved == ("https://api.siliconflow.cn/v1", "sk-live")

    def test_a_direct_vendor_resolves_on_the_address_a_bare_client_posts_to(self, cfg_path: Path) -> None:
        """OpenAI and DeepSeek state no default address in the registry, because
        setup must not ask for one: their requests route through LiteLLM, which
        knows where they live. That is what ``usable_default_api_base`` answers.

        A caller here is asking a different question -- where do I POST -- and
        for that the address is known and canonical. Answering ``None`` told a
        caller holding a real key for the most common embedding provider of all
        that the provider had no usable credential."""
        from raven.config.update_providers import resolve_provider_credentials, set_provider_fields

        set_provider_fields("openai", {"api_key": "sk-live"}, config_path=cfg_path)

        assert resolve_provider_credentials("openai", config_path=cfg_path) == (
            "https://api.openai.com/v1",
            "sk-live",
        )

    def test_a_vendor_raven_carries_no_address_for_still_answers_nothing(self, cfg_path: Path) -> None:
        """The fallback is a short list of canonical addresses, not a guess.
        A vendor raven has no spec and no entry for has to state its own
        address, and a key alone is not enough."""
        from raven.config.update_providers import resolve_provider_credentials, set_provider_fields

        set_provider_fields("deepinfra", {"api_key": "sk-live"}, config_path=cfg_path)

        assert resolve_provider_credentials("deepinfra", config_path=cfg_path) is None

    def test_a_configured_address_wins_over_the_default(self, cfg_path: Path) -> None:
        from raven.config.update_providers import resolve_provider_credentials, set_provider_fields

        set_provider_fields(
            "openai", {"api_key": "sk-live", "api_base": "https://proxy.test/v1/"}, config_path=cfg_path
        )

        resolved = resolve_provider_credentials("openai", config_path=cfg_path)

        # Trailing slash dropped: the caller appends /embeddings, and some
        # gateways answer 404 to a doubled slash.
        assert resolved == ("https://proxy.test/v1", "sk-live")

    def test_an_environment_variable_resolves_as_the_key(self, cfg_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A caller about to make the request reads the value, not the name."""
        from raven.config.update_providers import resolve_provider_credentials, set_provider_fields

        monkeypatch.setenv("RAVEN_TEST_RESOLVE_KEY", "sk-from-env")
        set_provider_fields("openai", {"api_key_env": "RAVEN_TEST_RESOLVE_KEY"}, config_path=cfg_path)

        assert resolve_provider_credentials("openai", config_path=cfg_path) == (
            "https://api.openai.com/v1",
            "sk-from-env",
        )

    def test_an_unset_environment_variable_answers_nothing(
        self, cfg_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Same answer as no key at all: "not set up", not an anonymous request."""
        from raven.config.update_providers import resolve_provider_credentials, set_provider_fields

        monkeypatch.delenv("RAVEN_TEST_RESOLVE_UNSET_KEY", raising=False)
        set_provider_fields("openai", {"api_key_env": "RAVEN_TEST_RESOLVE_UNSET_KEY"}, config_path=cfg_path)

        assert resolve_provider_credentials("openai", config_path=cfg_path) is None

    def test_no_key_is_not_a_credential(self, cfg_path: Path) -> None:
        """Reads as "not set up" rather than as an anonymous request to
        somebody's paid endpoint."""
        from raven.config.update_providers import resolve_provider_credentials

        cfg_path.write_text(json.dumps({"providers": {"openai": {}}}), encoding="utf-8")

        assert resolve_provider_credentials("openai", config_path=cfg_path) is None

    def test_an_oauth_seat_answers_nothing(self, cfg_path: Path) -> None:
        """Its token is fetched and refreshed by the flow that owns it, and
        handing out a stale one would be worse than saying nothing."""
        from raven.config.update_providers import resolve_provider_credentials

        assert resolve_provider_credentials("openai_codex", config_path=cfg_path) is None

    def test_an_unreadable_config_answers_nothing(self, cfg_path: Path) -> None:
        from raven.config.update_providers import resolve_provider_credentials

        cfg_path.write_text("{not json", encoding="utf-8")

        assert resolve_provider_credentials("openai", config_path=cfg_path) is None

    def test_a_section_that_does_not_validate_falls_back_to_defaults(self, cfg_path: Path) -> None:
        """A hand-edited section with a wrong type is not a reason to raise at
        a caller that only wanted an address."""
        from raven.config.update_providers import resolve_provider_credentials

        cfg_path.write_text(json.dumps({"providers": {"openai": {"apiKey": 17}}}), encoding="utf-8")

        assert resolve_provider_credentials("openai", config_path=cfg_path) is None


def test_provider_connection_resolves_a_flat_api_key_env(cfg_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one read point for request material resolves the variable it names.

    ``provider_connection`` feeds the connectivity probe, the media tools and
    the web-vendor borrow; each of them needs the value a request would carry.
    """
    from raven.config.schema import Config
    from raven.config.update_providers import provider_connection, set_provider_fields

    monkeypatch.setenv("RAVEN_TEST_CONNECTION_KEY", "sk-or-from-env")
    set_provider_fields(
        "openrouter",
        {"api_key_env": "RAVEN_TEST_CONNECTION_KEY", "api_base": "https://openrouter.ai/api/v1"},
        config_path=cfg_path,
    )
    section = Config.model_validate(_read(cfg_path)).providers.get("openrouter")

    api_base, api_key, _headers = provider_connection("openrouter", section)

    assert api_base == "https://openrouter.ai/api/v1"
    assert api_key == "sk-or-from-env"


class TestResolveProviderTlsVerify:
    """The TLS verdict read off the same section the credentials come from."""

    def test_an_opted_out_section_resolves_off(self, cfg_path: Path) -> None:
        from raven.config.update_providers import resolve_provider_tls_verify, set_provider_fields

        set_provider_fields(
            "custom", {"api_key": "k", "api_base": "https://gw.test/v1", "tls_verify": False}, config_path=cfg_path
        )

        assert resolve_provider_tls_verify("custom", config_path=cfg_path) is False

    def test_a_section_that_names_nothing_verifies(self, cfg_path: Path) -> None:
        from raven.config.update_providers import resolve_provider_tls_verify, set_provider_fields

        set_provider_fields("custom", {"api_key": "k", "api_base": "https://gw.test/v1"}, config_path=cfg_path)

        assert resolve_provider_tls_verify("custom", config_path=cfg_path) is True

    def test_an_unreadable_config_verifies(self, cfg_path: Path) -> None:
        """The safe answer when there is nothing to read: every section's default."""
        from raven.config.update_providers import resolve_provider_tls_verify

        cfg_path.write_text("{not json", encoding="utf-8")

        assert resolve_provider_tls_verify("custom", config_path=cfg_path) is True

    def test_an_oauth_seat_verifies(self, cfg_path: Path) -> None:
        """An OAuth seat names no address of its own for an opt-out to apply to."""
        from raven.config.update_providers import resolve_provider_tls_verify

        assert resolve_provider_tls_verify("openai_codex", config_path=cfg_path) is True


# lend_provider_credentials: the three documented outcomes
# ---------------------------------------------------------------------------


def _config_with_provider(name: str, api_key: str, api_base: str = ""):
    from raven.config.schema import Config

    cfg = Config()
    section = cfg.providers.get(name)
    section.api_key = api_key
    if api_base:
        section.api_base = api_base
    return cfg


def test_borrow_raises_key_error_for_an_unknown_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    import raven.config

    monkeypatch.setattr(raven.config, "load_config", lambda: _config_with_provider("openai", "sk-lend"))
    with pytest.raises(KeyError):
        lend_provider_credentials("no-such-vendor")


def test_borrow_raises_value_error_when_the_provider_holds_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    import raven.config

    monkeypatch.setattr(raven.config, "load_config", lambda: _config_with_provider("openai", ""))
    with pytest.raises(ValueError):
        lend_provider_credentials("openai")


def test_borrow_copies_the_key_and_the_address(monkeypatch: pytest.MonkeyPatch) -> None:
    import raven.config

    monkeypatch.setattr(
        raven.config, "load_config", lambda: _config_with_provider("openai", "sk-lend", "https://api.example.test/v1")
    )
    borrowed = lend_provider_credentials("openai")
    assert borrowed["api_key"] == "sk-lend"
    assert borrowed["base_url"] == "https://api.example.test/v1"


def test_borrow_lends_the_key_an_environment_variable_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """A section whose flat key is an environment variable lends its value.

    Reading the section's own flat key answered "" for such a section, so a
    provider that is connected was offered as a lender and then had nothing to
    lend.
    """
    import raven.config
    from raven.config.schema import Config

    monkeypatch.setenv("RAVEN_LEND_KEY", "sk-from-env")
    cfg = Config()
    section = cfg.providers.get("openai")
    section.api_key = ""
    section.api_key_env = "RAVEN_LEND_KEY"
    monkeypatch.setattr(raven.config, "load_config", lambda: cfg)

    assert lend_provider_credentials("openai")["api_key"] == "sk-from-env"


def test_borrow_refuses_a_variable_that_is_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """A variable named but unset is nothing to lend, and the refusal names it."""
    import raven.config
    from raven.config.schema import Config

    monkeypatch.delenv("RAVEN_LEND_KEY", raising=False)
    cfg = Config()
    section = cfg.providers.get("openai")
    section.api_key = ""
    section.api_key_env = "RAVEN_LEND_KEY"
    monkeypatch.setattr(raven.config, "load_config", lambda: cfg)

    with pytest.raises(ValueError, match="RAVEN_LEND_KEY"):
        lend_provider_credentials("openai")


def test_borrow_answers_with_the_address_raven_knows_for_the_lender(monkeypatch: pytest.MonkeyPatch) -> None:
    """A lender with no address in its section still has one Raven knows.

    The borrowing section is being pointed at this provider, and what is in its
    `base_url` belongs to whoever it pointed at before. An EverOS role moved
    from an OpenRouter model to a DeepSeek one ended up with DeepSeek's key at
    OpenRouter's address, which the far end refuses -- and answering "" instead
    trades that for no address at all, which the section's reader refuses just
    as flatly. DeepSeek and the other LiteLLM-routed vendors carry no
    `default_api_base`, which is what `_PROVIDER_BASE_URL_FALLBACK` is for.
    """
    import raven.config

    monkeypatch.setattr(raven.config, "load_config", lambda: _config_with_provider("deepseek", "sk-lend"))

    assert lend_provider_credentials("deepseek") == {
        "api_key": "sk-lend",
        "base_url": "https://api.deepseek.com/v1",
    }


def test_borrow_hands_back_an_empty_address_for_a_vendor_no_table_knows(monkeypatch: pytest.MonkeyPatch) -> None:
    """ "" is left where no table can hold an address, not where one is missing.

    What remains after the fallback table covers the keyed OpenAI-protocol
    vendors is two kinds, and neither is an oversight: a vendor on another
    protocol, and a deployment whose address only its operator knows.
    `gpustack` is the second kind. The delete that follows is the lesser of
    two wrongs rather than a good outcome -- the section's readers ask
    `model and api_key`, so nothing reports the gap until the role is called
    -- so a vendor turning up here wants a table entry, not this branch.
    """
    import raven.config

    monkeypatch.setattr(raven.config, "load_config", lambda: _config_with_provider("gpustack", "gs-lend"))

    assert lend_provider_credentials("gpustack") == {"api_key": "gs-lend", "base_url": ""}


class TestTheShapesTheKeyCanBeStoredIn:
    """The precedence exists because a provider serving traffic every day can
    have an empty flat ``api_key``. These three shapes used to be covered
    through the settings RPC, which no longer borrows; the wizard still does,
    so the coverage moved down to the function rather than going away."""

    @staticmethod
    def _cfg(name: str, section: dict) -> object:
        """Built from raw rather than by attribute, so a vendor raven carries no
        spec for parses the same way it does on disk."""
        from raven.config.schema import Config

        return Config.model_validate({"providers": {name: section}})

    def test_an_endpoints_section_is_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``endpoints`` replaces the flat pair outright, so a section written
        that way has an empty ``api_key`` while the provider works. Reading the
        flat field offered it as a lender and then refused to lend."""
        import raven.config

        monkeypatch.setattr(
            raven.config,
            "load_config",
            lambda: self._cfg(
                "openrouter",
                {"endpoints": [{"label": "one", "apiKey": "sk-from-endpoint", "apiBase": "https://ep.example/v1"}]},
            ),
        )
        assert lend_provider_credentials("openrouter") == {
            "api_key": "sk-from-endpoint",
            "base_url": "https://ep.example/v1",
        }

    def test_an_api_key_list_section_is_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The other shape the precedence exists for: a rotation list never
        populates the flat field either."""
        import raven.config

        monkeypatch.setattr(
            raven.config,
            "load_config",
            lambda: self._cfg("gemini", {"apiKeyList": ["k-gem-1", "k-gem-2"], "apiBase": "https://gem.example/v1"}),
        )
        assert lend_provider_credentials("gemini")["api_key"] == "k-gem-1"

    def test_a_provider_stored_under_another_spelling_is_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``ProvidersConfig.get`` is spelling-insensitive and attribute access
        is not. A provider raven carries no spec for is stored under whatever
        key its writer used."""
        import raven.config

        monkeypatch.setattr(
            raven.config,
            "load_config",
            lambda: self._cfg("some-vendor", {"apiKey": "sk-hyphen", "apiBase": "https://hyph.example/v1"}),
        )
        assert lend_provider_credentials("some-vendor")["api_key"] == "sk-hyphen"


class TestWhatABorrowedCredentialMustCarry:
    """A url/key/header group is reachable only whole, and an everos section
    holds a model, an api_key and a base_url. Anything the section cannot hold
    is not lent at all -- lending the representable part hands over a
    credential the far end refuses, which reads as a broken provider."""

    @staticmethod
    def _configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields: dict) -> None:
        from raven.config.loader import set_config_path
        from raven.config.update_providers import set_provider_fields

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        set_config_path(tmp_path / "config.json")
        monkeypatch.setattr("raven.config.paths.get_workspace_path", lambda: tmp_path / "ws")
        set_provider_fields("openai", fields)

    def test_a_header_authenticated_group_is_declined(self, tmp_path, monkeypatch) -> None:
        self._configure(
            tmp_path,
            monkeypatch,
            {
                "endpoints": [
                    {
                        "label": "tenant",
                        "apiKey": "relay-key",
                        "apiBase": "https://relay.internal/v1",
                        "extraHeaders": {"X-Tenant": "acme"},
                    }
                ]
            },
        )

        with pytest.raises(ValueError, match="X-Tenant"):
            lend_provider_credentials("openai")

    def test_flat_headers_reach_an_endpoint_that_names_none(self, tmp_path, monkeypatch) -> None:
        """``provider_endpoints`` lets an entry inherit the section's flat
        headers, so the group needs them even though the entry is silent."""
        self._configure(
            tmp_path,
            monkeypatch,
            {
                "extra_headers": {"X-Tenant": "acme"},
                "endpoints": [{"label": "a", "apiKey": "relay-key", "apiBase": "https://relay.internal/v1"}],
            },
        )

        with pytest.raises(ValueError, match="X-Tenant"):
            lend_provider_credentials("openai")

    def test_a_group_with_no_headers_still_lends_key_and_address(self, tmp_path, monkeypatch) -> None:
        self._configure(tmp_path, monkeypatch, {"api_key": "relay-key", "api_base": "https://relay.internal/v1"})

        assert lend_provider_credentials("openai") == {
            "api_key": "relay-key",
            "base_url": "https://relay.internal/v1",
        }


class TestNamingTheProviderThatServesAnAddress:
    """`provider_serving_at` is how every migration turns a stored address back
    into a vendor. One comparison was not enough for the shapes real configs
    hold, so it has three -- and each level needs a case it alone answers.
    """

    @staticmethod
    def _cfg(tmp_path, providers: dict):
        import json

        from raven import home as raven_home

        path = tmp_path / "config.json"
        path.write_text(json.dumps({"providers": providers}), encoding="utf-8")
        raven_home.set_config_path(path)
        return path

    def test_the_full_address_wins_over_a_shared_host(self, tmp_path, monkeypatch) -> None:
        """Two vendors behind one gateway host: the exact address is the only
        thing that tells them apart, so it must be asked first."""
        from raven import home as raven_home
        from raven.config.update_providers import provider_serving_at

        path = self._cfg(
            tmp_path,
            {
                "openrouter": {"apiKey": "sk-a", "apiBase": "https://proxy.test/openrouter/v1"},
                "deepseek": {"apiKey": "sk-b", "apiBase": "https://proxy.test/deepseek/v1"},
            },
        )
        try:
            assert provider_serving_at("https://proxy.test/deepseek/v1", config_path=path) == "deepseek"
        finally:
            raven_home.set_config_path(None)

    def test_the_host_answers_when_the_path_does_not(self, tmp_path) -> None:
        """DeepInfra's own shape: reranking is served from /v1/inference while
        the configured row says /v1/openai. Same vendor, two paths -- and a
        whole-address comparison calls that nobody."""
        from raven import home as raven_home
        from raven.config.update_providers import provider_serving_at

        path = self._cfg(tmp_path, {"deepinfra": {"apiKey": "sk-di", "apiBase": "https://api.deepinfra.com/v1/openai"}})
        try:
            assert provider_serving_at("https://api.deepinfra.com/v1/inference", config_path=path) == "deepinfra"
        finally:
            raven_home.set_config_path(None)

    def test_the_key_answers_when_the_address_was_moved(self, tmp_path) -> None:
        """An address hand-edited to a proxy still carries the credential the
        vendor issued, and that names the vendor more surely than the host."""
        from raven import home as raven_home
        from raven.config.update_providers import provider_serving_at

        path = self._cfg(
            tmp_path, {"deepseek": {"apiKey": "sk-only-deepseek-has", "apiBase": "https://api.deepseek.com/v1"}}
        )
        try:
            assert (
                provider_serving_at("https://our-gateway.internal/v1", api_key="sk-only-deepseek-has", config_path=path)
                == "deepseek"
            )
        finally:
            raven_home.set_config_path(None)

    def test_an_address_nobody_serves_is_nobody(self, tmp_path) -> None:
        from raven import home as raven_home
        from raven.config.update_providers import provider_serving_at

        path = self._cfg(tmp_path, {"deepseek": {"apiKey": "sk-b", "apiBase": "https://api.deepseek.com/v1"}})
        try:
            assert provider_serving_at("https://nobody.example/v1", config_path=path) is None
        finally:
            raven_home.set_config_path(None)


# ---------------------------------------------------------------------------
# test_provider — the headers a relay needs (issue #823)
# ---------------------------------------------------------------------------


def _tenant_relay(seen: list[str | None]) -> httpx.MockTransport:
    """A relay that answers only a request carrying its tenant header."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("X-Tenant"))
        if request.headers.get("X-Tenant") != "test-tenant":
            return httpx.Response(401, json={"error": "missing tenant header"})
        return httpx.Response(200, json={"data": [{"id": "m1"}]})

    return _mock_transport(handler)


@pytest.mark.parametrize(
    "section",
    [
        pytest.param(
            {"apiKey": "sk-test", "apiBase": "https://relay.test/v1", "extraHeaders": {"X-Tenant": "test-tenant"}},
            id="flat",
        ),
        pytest.param(
            {
                "endpoints": [
                    {
                        "label": "primary",
                        "apiKey": "sk-test",
                        "apiBase": "https://relay.test/v1",
                        "extraHeaders": {"X-Tenant": "test-tenant"},
                    }
                ]
            },
            id="endpoint",
        ),
        pytest.param(
            {
                "apiBase": "https://relay.test/v1",
                "extraHeaders": {"X-Tenant": "test-tenant"},
                "endpoints": [{"label": "primary", "apiKey": "sk-test"}],
            },
            id="inherited",
        ),
    ],
)
def test_the_probe_sends_the_headers_the_endpoint_resolved(cfg_path: Path, section: dict) -> None:
    """A relay that needs a header of its own is not a refused key.

    The request path forwards each endpoint's resolved ``extra_headers``
    (providers/factory.py), so a section configured for such a relay works in
    chat while the probe -- building its headers from the key alone -- was
    refused and reported as ``invalid_key``. The three shapes are one fact read
    three ways: ``provider_endpoints`` resolves flat headers, an endpoint's own,
    and a section's inherited by an endpoint that declares none.
    """
    cfg_path.write_text(json.dumps({"providers": {"custom": section}}), encoding="utf-8")
    seen: list[str | None] = []

    result = probe_provider("custom", config_path=cfg_path, transport=_tenant_relay(seen))

    assert seen == ["test-tenant"]
    assert result["status"] == "valid"
    assert result["ok"] is True


def test_a_section_with_no_headers_sends_the_same_request_it_always_did(cfg_path: Path) -> None:
    """The forwarding adds the configured headers and nothing else: a section
    without any is the request every provider shipped today already sends."""
    set_provider_fields("custom", {"api_key": "sk-test", "api_base": "https://relay.test/v1"}, config_path=cfg_path)
    sent: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(dict(request.headers))
        return httpx.Response(200, json={"data": [{"id": "m1"}]})

    result = probe_provider("custom", config_path=cfg_path, transport=_mock_transport(handler))
    assert result["status"] == "valid"
    assert sent[0].get("authorization") == "Bearer sk-test"
    assert "x-tenant" not in sent[0]


@pytest.mark.parametrize(
    "spelling",
    [pytest.param("Authorization", id="exact"), pytest.param("authorization", id="lower")],
)
def test_a_configured_header_does_not_displace_the_key(cfg_path: Path, spelling: str) -> None:
    """Authorization is the probe's own to send: a section that also names it
    must not be able to answer the credential question with a different key.

    By either spelling, because a header name means the same thing capitalized
    or not and this dict does not: a section spelling it `authorization` kept
    its own entry beside the probe's, and httpx sent both values -- which a
    relay requiring one bearer reads as neither.
    """
    cfg_path.write_text(
        json.dumps(
            {
                "providers": {
                    "custom": {
                        "apiKey": "sk-real",
                        "apiBase": "https://relay.test/v1",
                        "extraHeaders": {spelling: "Bearer sk-other"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    sent: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append([v for k, v in request.headers.multi_items() if k.lower() == "authorization"])
        return httpx.Response(200, json={"data": [{"id": "m1"}]})

    probe_provider("custom", config_path=cfg_path, transport=_mock_transport(handler))
    assert sent == [["Bearer sk-real"]]


def test_a_differently_cased_tenant_header_still_reaches_the_relay(cfg_path: Path) -> None:
    """The forwarding is not the probe's to respell: a configured header the
    probe has no opinion about goes out exactly as written."""
    set_provider_fields(
        "custom",
        {
            "api_key": "sk-test",
            "api_base": "https://relay.test/v1",
            "extra_headers": {"x-tenant": "test-tenant"},
        },
        config_path=cfg_path,
    )
    seen: list[str | None] = []

    result = probe_provider("custom", config_path=cfg_path, transport=_tenant_relay(seen))
    assert result["status"] == "valid"
    assert seen == ["test-tenant"]


# ---------------------------------------------------------------------------
# A credential judged before it is stored
# ---------------------------------------------------------------------------


def test_an_unsaved_key_is_judged_as_the_stored_one_would_be(cfg_path: Path) -> None:
    """``section_override`` lays the form's fields over the section; nothing is written.

    The stored key is the good one and the tried one is not, then the other way
    round: the verdict follows the key being tried, and the section on disk is
    the same bytes afterwards either way.
    """
    _seed_key(cfg_path, key="sk-real")
    before = cfg_path.read_text()

    tried = probe_provider(
        "openrouter",
        config_path=cfg_path,
        transport=_public_catalogue("sk-real"),
        check_credential=True,
        section_override={"api_key": "111"},
    )
    assert tried["status"] == "invalid_key"
    assert tried["http_status"] == 401
    assert cfg_path.read_text() == before

    _seed_key(cfg_path, key="111")
    before = cfg_path.read_text()
    tried = probe_provider(
        "openrouter",
        config_path=cfg_path,
        transport=_public_catalogue("sk-real"),
        check_credential=True,
        section_override={"api_key": "sk-real"},
    )
    assert tried["status"] == "valid"
    assert cfg_path.read_text() == before


def test_the_tried_field_replaces_the_stored_spelling_too() -> None:
    """The section model reads ``apiKey`` over ``api_key`` when both are present.

    So laying the schema spelling over a section that keeps the serialized one
    would have judged the stored key. The stored spelling goes; a ``None`` leaves
    the field alone, the way a form that draws no field for it does.
    """
    from raven.config.schema import ProviderConfig
    from raven.config.update_providers import _with_override

    merged = _with_override(
        {"apiKey": "stored", "apiBase": "https://relay.test/v1"},
        {"api_key": "tried", "api_base": None},
    )

    assert merged == {"apiBase": "https://relay.test/v1", "api_key": "tried"}
    section = ProviderConfig.model_validate(merged)
    assert section.api_key == "tried"
    assert section.api_base == "https://relay.test/v1"


@pytest.mark.parametrize(
    ("status", "http_status", "refused"),
    [
        ("invalid_key", 401, True),
        # Google names a key it does not know in a 400.
        ("invalid_key", 400, True),
        # Forbidden is what vendors say for a region, a plan or a permission as
        # well, and what a proxy says for anything: reported, not refused.
        ("invalid_key", 403, False),
        # A key that could not be sent at all was never shown to the vendor.
        ("invalid_key", None, False),
        ("key_unchecked", None, False),
        ("network_error", None, False),
        ("no_probe_endpoint", None, False),
        ("valid", 200, False),
    ],
)
def test_only_the_vendors_own_refusal_refuses_a_key(status: str, http_status: int | None, refused: bool) -> None:
    from raven.config.update_providers import credential_refused

    assert credential_refused({"status": status, "http_status": http_status}) is refused
