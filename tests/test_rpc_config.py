"""Tests for ``config.get`` / ``config.set`` / ``config.unset`` RPC handlers (specs §3.6).

v0.1 hot-changeable whitelist (per specs §3.6):
    - ``agent.temperature``
    - ``tui.theme``
    - ``tui.show_token_usage``

Writes to non-whitelisted keys → -32010 ``config_field_readonly``.
Writes that fail Pydantic-style validation → -32011 ``config_validation_error``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import raven.home as raven_home_module
from raven.rpc.errors import (
    ConfigFieldReadonlyError,
    ConfigValidationError,
    InternalError,
    ModelNotAvailableError,
)
from raven.rpc.methods.config import (
    CONFIG_WRITABLE_KEYS,
    config_get,
    config_set,
    config_unset,
)


@pytest.fixture
def fake_home(monkeypatch, tmp_path) -> Path:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


# ----------------------------------------------------------------------------
# config.get
# ----------------------------------------------------------------------------


async def test_config_get_no_keys_returns_all_writable(fake_home: Path) -> None:
    result = await config_get({})
    assert "config" in result
    cfg = result["config"]
    # All 4 whitelisted keys present (defaults), no extras.
    assert set(cfg.keys()) == set(CONFIG_WRITABLE_KEYS)


async def test_config_get_specific_keys_returns_subset(fake_home: Path) -> None:
    result = await config_get({"keys": ["tui.theme", "agent.temperature"]})
    assert set(result["config"].keys()) == {"tui.theme", "agent.temperature"}


async def test_config_get_unknown_keys_silently_omitted(fake_home: Path) -> None:
    result = await config_get({"keys": ["nope.invalid", "tui.theme"]})
    # Unknown key silently absent — spec §3.6 says no error.
    assert "nope.invalid" not in result["config"]
    assert "tui.theme" in result["config"]


async def test_config_get_reads_persisted_values(fake_home: Path) -> None:
    (fake_home / ".raven").mkdir()
    (fake_home / ".raven" / "config.json").write_text(json.dumps({"tui": {"theme": "solarized-dark"}}))
    result = await config_get({"keys": ["tui.theme"]})
    assert result["config"]["tui.theme"] == "solarized-dark"


# ----------------------------------------------------------------------------
# config.set
# ----------------------------------------------------------------------------


async def test_config_set_whitelisted_returns_applied(fake_home: Path) -> None:
    result = await config_set({"key": "tui.theme", "value": "dark"})
    assert result["applied"] is True
    assert "previous" in result


async def test_config_set_non_whitelisted_raises_readonly(fake_home: Path) -> None:
    with pytest.raises(ConfigFieldReadonlyError):
        await config_set({"key": "secret.api_key", "value": "x"})


async def test_config_set_invalid_theme_raises_validation(fake_home: Path) -> None:
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "tui.theme", "value": "@@@nope@@@"})


async def test_config_set_invalid_temperature_raises_validation(fake_home: Path) -> None:
    # Temperature must be a number in [0, 2]; passing a string fails.
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "agent.temperature", "value": "hot"})
    # Out-of-range numeric also rejected.
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "agent.temperature", "value": 99})


async def test_config_set_persists_to_config_json(fake_home: Path) -> None:
    await config_set({"key": "tui.theme", "value": "dracula"})
    cfg_path = fake_home / ".raven" / "config.json"
    assert cfg_path.exists()
    payload = json.loads(cfg_path.read_text())
    assert payload["tui"]["theme"] == "dracula"


async def test_config_set_previous_value_returned(fake_home: Path) -> None:
    # First write — previous is None.
    res1 = await config_set({"key": "tui.show_token_usage", "value": True})
    assert res1["applied"] is True
    assert res1["previous"] is None
    # Second write — previous reflects the first write's value.
    res2 = await config_set({"key": "tui.show_token_usage", "value": False})
    assert res2["applied"] is True
    assert res2["previous"] is True


async def test_config_set_creates_config_when_missing(fake_home: Path) -> None:
    """When ~/.raven/config.json doesn't exist yet, set must create it."""
    assert not (fake_home / ".raven" / "config.json").exists()
    await config_set({"key": "tui.theme", "value": "ok"})
    assert (fake_home / ".raven" / "config.json").exists()


async def test_config_set_missing_key_param_raises_validation(fake_home: Path) -> None:
    with pytest.raises(ConfigValidationError):
        await config_set({"value": "x"})
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "tui.theme"})


# ----------------------------------------------------------------------------
# config.set key="model" — the live-loop switch branch
# ----------------------------------------------------------------------------


class _FakeLoop:
    """Stand-in for AgentLoop's half of the switch contract.

    Records the ``set_provider`` calls: assigning ``provider``/``model``
    directly would leave the subagent manager, the context engine and the
    consolidator on the old provider, so the handler must go through the
    method, not the attributes.
    """

    def __init__(self, provider: object, model: str) -> None:
        self.provider = provider
        self.model = model
        self.switches: list[tuple[object, str]] = []
        self.session_bindings: dict[str, object] = {}
        self.provider_pool = None

    def session_model(self, session_key: str) -> str:
        binding = self.session_bindings.get(session_key)
        return binding.model if binding is not None else self.model

    def has_session_binding(self, session_key: str) -> bool:
        return session_key in self.session_bindings

    def set_session_binding(self, session_key: str, binding: object) -> None:
        self.session_bindings[session_key] = binding

    def set_default_binding(self, binding: object) -> None:
        self.provider = binding.provider
        self.model = binding.model
        self.switches.append((binding.provider, binding.model))

    def set_provider(self, provider: object, model: str) -> None:
        self.provider = provider
        self.model = model
        self.switches.append((provider, model))


async def test_config_set_model_reassigns_loop_and_persists(fake_home: Path, monkeypatch) -> None:
    import raven.rpc.methods.config as config_mod

    loop = _FakeLoop("old-prov", "old-model")
    new_provider = SimpleNamespace(name="new-prov")

    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: new_provider)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    result = await config_set(
        {
            "key": "model",
            "value": "anthropic/claude-opus-4-8",
            "provider": "anthropic",
            "scope": "default",
        },
        agent_loop_factory=lambda: loop,
    )

    assert result["applied"] is True
    assert result["value"] == "anthropic/claude-opus-4-8"
    assert result["scope"] == "default"
    assert loop.model == "anthropic/claude-opus-4-8"
    assert loop.provider is new_provider
    # Routed through set_provider, so everything holding the old provider
    # (subagents, context-engine segments, consolidator) gets told too --
    # including the context window, which the loop re-resolves at adoption
    # (pinned in test_agent_loop_model_switch, where the adopt path lives).
    assert loop.switches == [(new_provider, "anthropic/claude-opus-4-8")]

    cfg = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert cfg["agents"]["defaults"]["model"] == "anthropic/claude-opus-4-8"
    assert cfg["agents"]["defaults"]["provider"] == "anthropic"


async def test_config_set_model_without_a_provider_is_refused(fake_home: Path) -> None:
    """The boundary where the rule can actually be enforced. A model id does not
    name whose credential serves it -- `openrouter` serving
    `anthropic/claude-haiku-4-5` and `anthropic` serving `claude-haiku-4-5` are
    both real and bill different accounts -- and a prefix is LiteLLM routing
    syntax, not evidence about a key. This used to derive one."""
    _pin(fake_home, "anthropic", {"anthropic": {"api_key": "sk-ant"}})

    with pytest.raises(ConfigValidationError, match="needs a provider"):
        await config_set(
            {"key": "model", "value": "anthropic/claude-opus-4-8"},
            agent_loop_factory=lambda: None,
        )

    # And nothing was written: a refused switch leaves the config alone.
    cfg = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert cfg["agents"]["defaults"].get("model") != "anthropic/claude-opus-4-8"


async def test_config_set_model_with_a_provider_writes_the_pair(fake_home: Path) -> None:
    _pin(fake_home, "anthropic", {"anthropic": {"api_key": "sk-ant"}})

    result = await config_set(
        {"key": "model", "value": "claude-opus-4-8", "provider": "anthropic"},
        agent_loop_factory=lambda: None,
    )

    assert result["applied"] is True
    cfg = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert cfg["agents"]["defaults"]["provider"] == "anthropic"
    assert cfg["agents"]["defaults"]["model"] == "anthropic/claude-opus-4-8"


def _first_run_factory():
    """The factory as a brand-new install answers it.

    ``build_agent_loop`` builds from the config on disk, so before a model is
    chosen it has no provider to resolve and refuses -- which is the state the
    call being made is about to end.
    """
    raise InternalError(
        "no provider is configured yet -- run `raven onboard` for guided setup",
        data={"reason": "missing_credentials", "provider": "", "remedy": "raven provider set <name> --api-key <key>"},
    )


async def test_config_set_model_completes_a_first_run(fake_home: Path) -> None:
    """The first model choice lands even though no loop can be built yet.

    Onboarding and the settings page both write a key and then ask for a model.
    While the loop is what validates the pair, asking it first made the two
    requirements circular: the model could not be set because no model was set,
    so a new install could not be finished from either surface.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"providers": {"deepseek": {"apiKey": "sk-deep"}}}), encoding="utf-8")

    result = await config_set(
        {"key": "model", "value": "deepseek-chat", "provider": "deepseek"},
        agent_loop_factory=_first_run_factory,
    )

    assert result["applied"] is True
    # The write landed in a process that has no loop, and a turn needs one that
    # is wired at stack build -- so the reply says the process has to come back
    # rather than leaving the caller to find out on its next send.
    assert result["needs_restart"] is True
    written = json.loads((cfg / "config.json").read_text())
    assert written["agents"]["defaults"]["model"] == "deepseek/deepseek-chat"
    assert written["agents"]["defaults"]["provider"] == "deepseek"


async def test_a_first_run_session_pick_says_why_it_was_refused(fake_home: Path) -> None:
    """A refused session write carries the reason, because it RESOLVES.

    A model picked while the composer is still a draft is written under the
    new session when the first message is sent. With no loop there is nothing
    to bind it to, so the answer is `applied: false` -- which a caller
    watching for a raise never hears, and the chip stayed on a model the
    session does not have.

    The refusal carries no `needs_restart`: nothing was persisted, so a
    restart comes back to a gateway with no model either. Persisting the pick
    as the default instead would widen a choice made for one conversation.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"providers": {"deepseek": {"apiKey": "sk-deep"}}}), encoding="utf-8")

    result = await config_set(
        {"key": "model", "value": "deepseek-chat", "provider": "deepseek", "session_id": "s1"},
        agent_loop_factory=_first_run_factory,
    )

    assert result["applied"] is False
    assert result["scope"] == "session"
    # Deliberately absent: that flag says the write landed and a restart will
    # apply it, and nothing landed. Sending it here had the page promise a
    # restart that would come back to a gateway with no model still.
    assert "needs_restart" not in result


async def test_config_set_model_on_a_first_run_still_needs_the_key(fake_home: Path) -> None:
    """The loop not being there is not a reason to take a provider on trust.

    Nothing validates the pair when there is no loop, so the credential gate
    every other surface uses is asked directly -- otherwise the fix above would
    let a keyless provider be written as the default of a fresh install.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"providers": {"deepseek": {}}}), encoding="utf-8")

    with pytest.raises(ModelNotAvailableError) as caught:
        await config_set(
            {"key": "model", "value": "deepseek-chat", "provider": "deepseek"},
            agent_loop_factory=_first_run_factory,
        )

    assert "/model" in caught.value.data["hint"]
    assert caught.value.data["remedy"]
    assert "agents" not in json.loads((cfg / "config.json").read_text())


async def test_config_set_model_on_a_first_run_points_an_address_gap_at_the_address(fake_home: Path) -> None:
    """The refusal names the gap, not only the switch that failed.

    "cannot build provider for model ..." says the switch did not happen; the
    gap itself is what the reader has to fix.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(
        json.dumps({"providers": {"azure_openai": {"apiKey": "az-key"}}}), encoding="utf-8"
    )

    with pytest.raises(ModelNotAvailableError) as caught:
        await config_set(
            {"key": "model", "value": "my-deployment", "provider": "azure_openai"},
            agent_loop_factory=_first_run_factory,
        )

    assert caught.value.detail == "azure_openai needs an address"
    assert "address" in caught.value.data["hint"]
    assert "provider key" not in caught.value.data["hint"]


async def test_config_set_model_on_a_first_run_takes_an_oauth_login(fake_home: Path, monkeypatch) -> None:
    """A provider logged in through OAuth writes no section, and still counts.

    Its credential is a token file, which is what `include_external` asks
    about. Reading the config first and giving up when the section is missing
    would refuse exactly the first runs that never write one.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"providers": {}}), encoding="utf-8")

    from raven.providers import auth as auth_module

    seen: dict[str, object] = {}

    def _status(name, section, *, spec=None, include_external=False):
        seen["name"], seen["external"] = name, include_external
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(auth_module, "credential_status", _status)

    result = await config_set(
        {"key": "model", "value": "gpt-5-codex", "provider": "openai_codex"},
        agent_loop_factory=_first_run_factory,
    )

    assert result["applied"] is True
    assert seen == {"name": "openai_codex", "external": True}
    written = json.loads((cfg / "config.json").read_text())
    assert written["agents"]["defaults"]["provider"] == "openai_codex"


async def test_config_set_model_reraises_an_unrelated_startup_failure(fake_home: Path) -> None:
    """Only the credential refusal means "no loop yet"; anything else is real."""
    _pin(fake_home, "anthropic", {"anthropic": {"apiKey": "sk-ant"}})

    def _broken():
        raise InternalError("engine init crash", data={"reason": "init_crash"})

    with pytest.raises(InternalError):
        await config_set(
            {"key": "model", "value": "claude-opus-4-8", "provider": "anthropic"},
            agent_loop_factory=_broken,
        )


@pytest.mark.parametrize(
    "providers",
    [
        pytest.param(["not", "a", "mapping"], id="not-a-mapping"),
        pytest.param({"deepseek": "a string where a section belongs"}, id="section-the-schema-refuses"),
    ],
)
async def test_config_set_model_on_a_first_run_survives_an_unreadable_providers_block(
    fake_home: Path, providers: object
) -> None:
    """A providers block nothing can read is no credential, and no crash.

    Both shapes reach the gate: one is not a mapping at all, the other is a
    mapping whose section the schema refuses. Neither may be taken for a
    credential, and neither may escape as something other than the refusal
    this call is about.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"providers": providers}), encoding="utf-8")

    with pytest.raises(ModelNotAvailableError):
        await config_set(
            {"key": "model", "value": "deepseek-chat", "provider": "deepseek"},
            agent_loop_factory=_first_run_factory,
        )


async def test_config_set_model_without_a_factory_persists(fake_home: Path) -> None:
    """A stack that hands over no factory validates nothing and says nothing.

    The embedded stacks mount an engine somebody else owns; there is no loop
    to ask and no process of ours to restart, so the reply carries neither a
    refusal nor the restart note.
    """
    _pin(fake_home, "anthropic", {"anthropic": {"apiKey": "sk-ant"}})

    result = await config_set(
        {"key": "model", "value": "claude-opus-4-8", "provider": "anthropic"},
        agent_loop_factory=None,
    )

    assert result["applied"] is True
    assert "needs_restart" not in result


async def test_config_set_model_is_scoped_to_the_session_that_asked(fake_home: Path, monkeypatch) -> None:
    """A session switching its own model must not move anyone else's, and must
    not rewrite the default a new session starts on.
    """
    import raven.rpc.methods.config as config_mod

    (fake_home / ".raven").mkdir()
    (fake_home / ".raven" / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"model": "anthropic/claude-sonnet-4-5"}}})
    )

    new_provider = SimpleNamespace(name="new-prov")
    loop = _FakeLoop("old-prov", "anthropic/claude-sonnet-4-5")

    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: new_provider)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    result = await config_set(
        {
            "key": "model",
            "value": "anthropic/claude-opus-4-8",
            "provider": "anthropic",
            "session_id": "tui:a",
        },
        agent_loop_factory=lambda: loop,
    )

    assert result["scope"] == "session"
    assert result["session_id"] == "tui:a"
    assert loop.session_bindings["tui:a"].model == "anthropic/claude-opus-4-8"
    assert "tui:b" not in loop.session_bindings, "another session must not move"
    assert loop.switches == [], "a session switch is not a default change"

    on_disk = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert on_disk["agents"]["defaults"]["model"] == "anthropic/claude-sonnet-4-5", (
        "a new session must still start on the configured default"
    )


async def test_a_composer_pick_moves_the_session_and_the_default_together(fake_home: Path, monkeypatch) -> None:
    """The web composer's pick means both: this conversation switches now, and
    a conversation created afterwards starts on the same model.

    It is one write, not two, because a client cannot undo half of it -- a
    session binding written and a default refused leaves the chip rolling back
    to a model the session no longer runs.
    """
    import raven.rpc.methods.config as config_mod

    (fake_home / ".raven").mkdir()
    (fake_home / ".raven" / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"model": "anthropic/claude-sonnet-4-5", "provider": "anthropic"}}})
    )

    new_provider = SimpleNamespace(name="new-prov")
    loop = _FakeLoop("old-prov", "anthropic/claude-sonnet-4-5")
    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: new_provider)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    result = await config_set(
        {
            "key": "model",
            "value": "anthropic/claude-opus-4-8",
            "provider": "anthropic",
            "session_id": "web:session",
            "scope": "both",
        },
        agent_loop_factory=lambda: loop,
    )

    assert result["applied"] is True
    assert result["scope"] == "both"
    assert result["session_id"] == "web:session"
    assert result["applies_to_session"] is True
    assert result["previous"] == "anthropic/claude-sonnet-4-5"
    assert loop.session_bindings["web:session"].model == "anthropic/claude-opus-4-8"
    assert "web:other" not in loop.session_bindings, "another session must not move"
    # set_default_binding, not a bare attribute assignment: it also re-points
    # the subagent manager, the context engine and the consolidator.
    assert loop.switches == [(new_provider, "anthropic/claude-opus-4-8")]

    on_disk = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert on_disk["agents"]["defaults"]["model"] == "anthropic/claude-opus-4-8"
    assert on_disk["agents"]["defaults"]["provider"] == "anthropic"


async def test_a_composer_pick_on_a_draft_writes_the_default(fake_home: Path) -> None:
    """A pick made before the first message has no session to bind yet.

    The default it writes is what the conversation minted from the draft reads,
    so the next session starts on the picked model. The reply says the pick was
    staged, because there is still no conversation running it.
    """
    _pin(fake_home, "anthropic", {"anthropic": {"apiKey": "sk-ant"}})

    result = await config_set(
        {"key": "model", "value": "claude-opus-4-8", "provider": "anthropic", "scope": "both"},
        agent_loop_factory=_first_run_factory,
    )

    assert result["applied"] is True
    assert result["scope"] == "both"
    assert result["needs_restart"] is True
    written = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert written["agents"]["defaults"]["model"] == "anthropic/claude-opus-4-8"
    assert written["agents"]["defaults"]["provider"] == "anthropic"


async def test_a_composer_pick_with_no_loop_refuses_instead_of_half_writing(fake_home: Path) -> None:
    """With a session named but no loop, neither half lands.

    The default could be written alone, but then the reply would be a refusal
    for the conversation while a new session quietly started on another model
    -- exactly the partial outcome the single scope exists to prevent.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"providers": {"deepseek": {"apiKey": "sk-deep"}}}), encoding="utf-8")

    result = await config_set(
        {"key": "model", "value": "deepseek-chat", "provider": "deepseek", "session_id": "s1", "scope": "both"},
        agent_loop_factory=_first_run_factory,
    )

    assert result["applied"] is False
    assert result["scope"] == "both"
    assert "needs_restart" not in result
    assert "agents" not in json.loads((cfg / "config.json").read_text())


async def test_config_set_model_is_not_refused_mid_turn(fake_home: Path, monkeypatch) -> None:
    """The running turn holds the binding it started on, so the switch lands on
    the session's next turn rather than being rejected.
    """
    import raven.rpc.methods.config as config_mod

    new_provider = SimpleNamespace(name="new-prov")
    loop = _FakeLoop("old-prov", "old-model")
    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: new_provider)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    result = await config_set(
        {"key": "model", "value": "anthropic/claude-opus-4-8", "provider": "anthropic", "session_id": "tui:busy"},
        agent_loop_factory=lambda: loop,
    )
    assert result["applied"] is True


async def test_config_set_model_missing_credentials_detail_omits_terminal_command(fake_home: Path, monkeypatch) -> None:
    import raven.rpc.methods.config as config_mod
    from raven.providers.auth import credential_status
    from raven.providers.errors import MissingCredentialsError

    status = credential_status("deepseek", {}, include_external=False)
    assert "raven provider set" in status.summary

    def _boom(_cfg):
        raise MissingCredentialsError.from_status(status, remedy="raven provider set deepseek --api-key <key>")

    monkeypatch.setattr(config_mod, "make_provider", _boom)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    loop = _FakeLoop("keep-prov", "anthropic/claude-sonnet-4-5")
    with pytest.raises(ModelNotAvailableError) as caught:
        await config_set(
            {
                "key": "model",
                "value": "deepseek-chat",
                "provider": "deepseek",
                "session_id": "tui:default",
            },
            agent_loop_factory=lambda: loop,
        )

    assert caught.value.detail == "deepseek needs an API key"
    assert "raven provider" not in caught.value.detail
    assert "/model" in caught.value.data["hint"]


async def test_config_set_model_address_only_refusal_points_the_hint_at_the_address(
    fake_home: Path, monkeypatch
) -> None:
    import raven.rpc.methods.config as config_mod
    from raven.providers.auth import credential_status
    from raven.providers.errors import MissingCredentialsError

    status = credential_status("azure_openai", {"api_key": "az-key"}, include_external=False)
    assert status.category == "address"

    def _boom(_cfg):
        raise MissingCredentialsError.from_status(status, remedy="raven provider set azure-openai --api-base <url>")

    monkeypatch.setattr(config_mod, "make_provider", _boom)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    loop = _FakeLoop("keep-prov", "anthropic/claude-sonnet-4-5")
    with pytest.raises(ModelNotAvailableError) as caught:
        await config_set(
            {
                "key": "model",
                "value": "my-deployment",
                "provider": "azure_openai",
                "session_id": "tui:default",
            },
            agent_loop_factory=lambda: loop,
        )

    assert caught.value.detail == "azure_openai needs an address"
    assert "address" in caught.value.data["hint"]
    assert "provider key" not in caught.value.data["hint"]


async def test_config_set_model_unconstructable_preserves_previous(fake_home: Path, monkeypatch) -> None:
    import raven.rpc.methods.config as config_mod

    (fake_home / ".raven").mkdir()
    (fake_home / ".raven" / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"model": "anthropic/claude-sonnet-4-5"}}})
    )

    def _boom(_cfg):
        raise RuntimeError("no api key")

    monkeypatch.setattr(config_mod, "make_provider", _boom)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    loop = _FakeLoop("keep-prov", "anthropic/claude-sonnet-4-5")
    with pytest.raises(ModelNotAvailableError):
        await config_set(
            {
                "key": "model",
                "value": "broken/model",
                "provider": "broken",
                "session_id": "tui:default",
            },
            agent_loop_factory=lambda: loop,
        )

    # Loop untouched and on-disk model preserved.
    assert loop.model == "anthropic/claude-sonnet-4-5"
    assert loop.provider == "keep-prov"
    assert loop.switches == []
    cfg = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert cfg["agents"]["defaults"]["model"] == "anthropic/claude-sonnet-4-5"


# ----------------------------------------------------------------------------
# Dispatcher wiring
# ----------------------------------------------------------------------------


async def test_config_methods_registered_via_helper(fake_home: Path) -> None:
    from raven.rpc.dispatcher import Dispatcher
    from raven.rpc.methods.config import register_config_methods

    d = Dispatcher()
    register_config_methods(d)
    resp = await d.dispatch(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "config.set",
            "params": {"key": "tui.theme", "value": "ok"},
        }
    )
    assert "error" not in resp
    assert resp["result"]["applied"] is True

    resp = await d.dispatch({"jsonrpc": "2.0", "id": 2, "method": "config.get", "params": {"keys": ["tui.theme"]}})
    assert resp["result"]["config"]["tui.theme"] == "ok"

    # readonly → JSON-RPC error -32010
    resp = await d.dispatch(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "config.set",
            "params": {"key": "secret.api_key", "value": "x"},
        }
    )
    assert resp["error"]["code"] == -32010


async def test_config_set_refuses_malformed_config_and_preserves_file(fake_home: Path) -> None:
    # REGRESSION: TUI config.set must not clobber a malformed config down to one
    # key (same data-loss failure mode as the CLI write path).
    cfg = fake_home / ".raven" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    original = '{\n  "tui": {"theme": "dark"},\n  // comment => invalid JSON\n}\n'
    cfg.write_text(original, encoding="utf-8")
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "tui.theme", "value": "dracula"})
    assert cfg.read_text(encoding="utf-8") == original  # NOT clobbered


async def test_config_get_refuses_malformed_config(fake_home: Path) -> None:
    # The read path also surfaces a broken config (not a silent empty dict).
    cfg = fake_home / ".raven" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text('{\n  "tui": {"theme": "dark"},\n  // bad\n}\n', encoding="utf-8")
    with pytest.raises(ConfigValidationError):
        await config_get({"keys": ["tui.theme"]})


def _pin(home: Path, provider: str, providers: dict | None = None) -> None:
    """Write a config with a provider pinned, as the picker leaves it."""
    cfg = home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(
        json.dumps(
            {
                "providers": providers if providers is not None else {"openai": {"api_key": "sk-openai"}},
                "agents": {"defaults": {"model": "gpt-4o", "provider": provider}},
            }
        ),
        encoding="utf-8",
    )

    raven_home_module._current_config_path = None


async def test_a_bare_id_the_pinned_provider_does_not_serve_is_refused(fake_home: Path) -> None:
    """The pin decided routing for a model that names nobody, and it was wrong.

    Selecting anything from the picker pins its provider, so by the time someone
    types `/model <name>` there is almost always one. A bare id matching no
    provider's keywords is what a vendor Raven holds no spec for looks like, and
    keeping the pin sent that provider's key to a different vendor.

    Nothing here can tell whose model it is, so it says so rather than picking.
    """
    _pin(fake_home, "openai")

    with pytest.raises(ConfigValidationError) as excinfo:
        await config_set(
            {"key": "model", "value": "mistral-large-latest"},
            agent_loop_factory=lambda: None,
        )
    assert "mistral-large-latest" in str(excinfo.value)

    cfg = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert cfg["agents"]["defaults"]["model"] == "gpt-4o", "a refused switch must not write"
    assert cfg["agents"]["defaults"]["provider"] == "openai"


async def test_an_explicit_provider_is_never_second_guessed(fake_home: Path) -> None:
    """The picker sends one with every selection; that path must not reach the gate."""
    _pin(fake_home, "openai")

    result = await config_set(
        {"key": "model", "value": "some-deployment", "provider": "azure_openai"},
        agent_loop_factory=lambda: None,
    )
    assert result["applied"] is True
    cfg = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert cfg["agents"]["defaults"]["provider"] == "azure_openai"


async def test_a_session_switch_is_written_to_the_session_record(fake_home: Path, monkeypatch, tmp_path) -> None:
    """The in-memory override dies with the process, so the record is the only
    place the choice survives -- and a write nobody reads is worse than none.
    """
    import raven.rpc.methods.config as config_mod
    from raven.session.manager import SessionManager

    new_provider = SimpleNamespace(name="new-prov")
    loop = _FakeLoop("old-prov", "old-model")
    loop.sessions = SessionManager(tmp_path)

    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: new_provider)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    await config_set(
        {
            "key": "model",
            "value": "anthropic/claude-opus-4-8",
            "provider": "anthropic",
            "session_id": "tui:a",
        },
        agent_loop_factory=lambda: loop,
    )

    stored = loop.sessions.peek("tui:a")
    assert stored is not None
    assert stored.metadata["model"] == "anthropic/claude-opus-4-8"
    assert stored.metadata["provider"] == "anthropic"


async def test_a_session_switch_reports_the_model_it_replaced(fake_home: Path, monkeypatch) -> None:
    """``previous`` is the session's own model, not the global default."""
    import raven.rpc.methods.config as config_mod

    loop = _FakeLoop("old-prov", "boot-model")
    loop.session_bindings["tui:a"] = SimpleNamespace(provider=object(), model="was-on-this")

    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: SimpleNamespace(name="new-prov"))
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    result = await config_set(
        {"key": "model", "value": "anthropic/claude-opus-4-8", "provider": "anthropic", "session_id": "tui:a"},
        agent_loop_factory=lambda: loop,
    )

    assert result["previous"] == "was-on-this"


async def test_an_unknown_scope_is_rejected(fake_home: Path) -> None:
    """A client typo must not silently degrade to a session switch."""
    with pytest.raises(ConfigValidationError):
        await config_set(
            {"key": "model", "value": "anthropic/claude-opus-4-8", "session_id": "tui:a", "scope": "globl"},
            agent_loop_factory=None,
        )


async def test_a_switch_goes_through_the_pool_when_the_loop_has_one(fake_home: Path, monkeypatch) -> None:
    """The pool is what makes a switch reuse a provider instead of rebuilding
    one per switch; without this the production path is never exercised.
    """
    import raven.rpc.methods.config as config_mod

    asked: list[tuple[str, str | None]] = []
    pooled = SimpleNamespace(provider=SimpleNamespace(name="pooled"), model="anthropic/claude-opus-4-8")

    class _Pool:
        def bind(self, model: str, provider_name: str | None = None):
            asked.append((model, provider_name))
            return pooled

    loop = _FakeLoop("old-prov", "old-model")
    loop.provider_pool = _Pool()

    def _must_not_build(_cfg):
        raise AssertionError("a loop with a pool must not build its own provider")

    monkeypatch.setattr(config_mod, "make_provider", _must_not_build)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    await config_set(
        {"key": "model", "value": "anthropic/claude-opus-4-8", "provider": "anthropic", "session_id": "tui:a"},
        agent_loop_factory=lambda: loop,
    )

    assert asked == [("anthropic/claude-opus-4-8", "anthropic")]
    assert loop.session_bindings["tui:a"] is pooled


# ----------------------------------------------------------------------------
# Scope is never widened
# ----------------------------------------------------------------------------


async def test_a_session_scope_without_a_session_id_is_refused_not_widened(fake_home: Path, monkeypatch) -> None:
    """An explicit ``scope="session"`` with no session must not fall through to
    the default branch.

    The TUI sends ``session_id: ctx.sid``, which is null until the first
    ``session.create`` resolves and after a failed one. Widening the scope
    there rewrites ``agents.defaults.model`` on disk and moves every session
    that never chose its own model -- from a request that asked for the
    opposite.
    """
    import raven.rpc.methods.config as config_mod

    (fake_home / ".raven").mkdir()
    (fake_home / ".raven" / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"model": "anthropic/claude-sonnet-4-5"}}})
    )

    loop = _FakeLoop("old-prov", "anthropic/claude-sonnet-4-5")
    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: SimpleNamespace(name="new-prov"))
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    for absent in (None, ""):
        with pytest.raises(ConfigValidationError):
            await config_set(
                {
                    "key": "model",
                    "value": "anthropic/claude-opus-4-8",
                    "scope": "session",
                    "session_id": absent,
                },
                agent_loop_factory=lambda: loop,
            )

    assert loop.switches == [], "a refused switch must not move the default binding"
    assert loop.session_bindings == {}
    on_disk = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert on_disk["agents"]["defaults"]["model"] == "anthropic/claude-sonnet-4-5"


async def test_a_default_scope_with_a_session_id_still_writes_the_default(fake_home: Path, monkeypatch) -> None:
    """``/model X --default`` sends both ``scope="default"`` and the caller's
    session id, and the scope has to win.

    Without the scope conjunct the session id alone decides, and the switch
    silently becomes an override on the asking session -- the file is never
    written, so nothing a new session starts on ever changes.
    """
    import raven.rpc.methods.config as config_mod

    (fake_home / ".raven").mkdir()
    (fake_home / ".raven" / "config.json").write_text(
        json.dumps({"agents": {"defaults": {"model": "anthropic/claude-sonnet-4-5"}}})
    )

    new_provider = SimpleNamespace(name="new-prov")
    loop = _FakeLoop("old-prov", "anthropic/claude-sonnet-4-5")
    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: new_provider)
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    result = await config_set(
        {
            "key": "model",
            "value": "anthropic/claude-opus-4-8",
            "provider": "anthropic",
            "scope": "default",
            "session_id": "tui:a",
        },
        agent_loop_factory=lambda: loop,
    )

    assert result["scope"] == "default"
    assert loop.switches == [(new_provider, "anthropic/claude-opus-4-8")]
    assert "tui:a" not in loop.session_bindings, "a default switch is not a session override"
    on_disk = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert on_disk["agents"]["defaults"]["model"] == "anthropic/claude-opus-4-8"


async def test_a_default_switch_reports_whether_it_moved_the_asking_session(fake_home: Path, monkeypatch) -> None:
    """The scope alone cannot tell a client whether to repaint the status bar.

    A session that never chose a model reads the default, so a default-scoped
    switch moves it; a session with its own binding stays where it is. The
    client cannot see the difference, so the server answers it.
    """
    import raven.rpc.methods.config as config_mod

    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: SimpleNamespace(name="new-prov"))
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    loop = _FakeLoop("old-prov", "old-model")
    loop.session_bindings["tui:chose"] = SimpleNamespace(provider="own-prov", model="own/model")

    params = {"key": "model", "value": "anthropic/claude-opus-4-8", "provider": "anthropic", "scope": "default"}

    followed = await config_set({**params, "session_id": "tui:followed"}, agent_loop_factory=lambda: loop)
    assert followed["applies_to_session"] is True

    chose = await config_set({**params, "session_id": "tui:chose"}, agent_loop_factory=lambda: loop)
    assert chose["applies_to_session"] is False


async def test_a_session_switch_always_applies_to_its_own_session(fake_home: Path, monkeypatch) -> None:
    import raven.rpc.methods.config as config_mod

    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: SimpleNamespace(name="new-prov"))
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    result = await config_set(
        {"key": "model", "value": "anthropic/claude-opus-4-8", "provider": "anthropic", "session_id": "tui:a"},
        agent_loop_factory=lambda: _FakeLoop("old-prov", "old-model"),
    )
    assert result["applies_to_session"] is True


async def test_a_model_switch_before_the_first_message_writes_no_session_file(tmp_path, monkeypatch) -> None:
    """``session.create`` is lazy: it mints a key and writes nothing until the
    session's first real save. Persisting the model here used to manufacture a
    zero-message record, which ``/sessions list`` then showed as an untitled
    row for every switch made before saying anything."""
    from raven.rpc.methods.config import _remember_session_model
    from raven.session.manager import SessionManager

    sessions = SessionManager(tmp_path)
    loop = SimpleNamespace(sessions=sessions)

    _remember_session_model(loop, "tui:fresh", "vendor-a/model", "anthropic")

    assert sessions.exists("tui:fresh") is False
    assert [s for s in sessions.list_sessions() if s.get("session_key") == "tui:fresh"] == []
    # In memory it is remembered, so the session's first real save carries it.
    assert sessions.get_or_create("tui:fresh").metadata["model"] == "vendor-a/model"


async def test_a_model_switch_on_a_saved_session_is_persisted_at_once(tmp_path) -> None:
    from raven.rpc.methods.config import _remember_session_model
    from raven.session.manager import SessionManager

    sessions = SessionManager(tmp_path)
    record = sessions.get_or_create("tui:saved")
    sessions.save(record)
    loop = SimpleNamespace(sessions=sessions)

    _remember_session_model(loop, "tui:saved", "vendor-b/model", "openrouter")

    reread = SessionManager(tmp_path).peek("tui:saved")
    assert reread.metadata["model"] == "vendor-b/model"
    assert reread.metadata["provider"] == "openrouter"


async def test_language_is_readable_and_writable_over_rpc(fake_home: Path) -> None:
    """Both front ends read ``config.language`` to pick their UI language, and it
    also drives the language the agent replies in. It was missing from the
    hot-changeable whitelist, so ``config.get`` silently omitted it -- a client
    asking for the language got an empty answer and fell back to English with no
    error to explain why.
    """
    from raven.rpc.methods.config import CONFIG_WRITABLE_KEYS, config_get

    assert "language" in CONFIG_WRITABLE_KEYS

    result = await config_get({"keys": ["language"]})
    assert "language" in result["config"], "config.get must answer for a whitelisted key"


async def test_language_rejects_a_value_neither_front_end_can_render(fake_home: Path) -> None:
    # fake_home is not decoration: config_set writes through to a real file,
    # so without it a validator that stopped rejecting would put the bad
    # value in the developer's own ~/.raven/config.json.
    from raven.rpc.errors import ConfigValidationError
    from raven.rpc.methods.config import config_set

    with pytest.raises(ConfigValidationError):
        await config_set({"key": "language", "value": "fr"})


async def test_a_language_write_moves_the_text_the_server_composes(fake_home: Path) -> None:
    """The web picker and the onboarding wizard persist through ``config.set``,
    and the sentences Raven composes itself (the Skill Hub notice) are rendered
    in the process language. Only ``settings.set language`` moved it, so a
    reader who picked Chinese there still got the notice in English. Both
    entries now leave the file and the process answering alike, and an unset
    returns to the default."""
    from raven import i18n
    from raven.rpc.methods.config import config_set, config_unset

    i18n.set_language("en")
    try:
        await config_set({"key": "language", "value": "zh"})
        assert i18n.current_language() == "zh"

        await config_unset({"key": "language"})
        assert i18n.current_language() == "en"
    finally:
        i18n.set_language("en")


# ----------------------------------------------------------------------------
# The write must leave a config that still starts
#
# Every test above asserts what config.set puts in the file. None asserted that
# the file still loads afterwards -- and the one persistence test happened to
# pick tui.theme, the single whitelist entry whose path was right. So the suite
# stayed green while ``config.set('agent.temperature', 0.5)`` wrote a top-level
# "agent" key that the root model forbids: a successful write that stopped the
# next launch, with the value never reaching the field the runtime reads.
# ----------------------------------------------------------------------------


@pytest.mark.parametrize("key", CONFIG_WRITABLE_KEYS)
async def test_every_written_key_leaves_a_loadable_config(key: str, fake_home: Path) -> None:
    from raven.config.loader import load_config
    from raven.rpc.methods.config import _DEFAULTS

    await config_set({"key": key, "value": _DEFAULTS[key]})

    load_config(fake_home / ".raven" / "config.json")  # raises if the app would refuse to start


async def test_the_whitelist_and_the_storage_map_stay_in_lockstep() -> None:
    """A key added to one and not the other is the defect that shipped: the
    wire name was being used as the storage path because there was no map."""
    from raven.rpc.methods.config import _STORAGE_PATHS

    assert set(CONFIG_WRITABLE_KEYS) == set(_STORAGE_PATHS)


async def test_temperature_lands_where_the_runtime_reads_it(fake_home: Path) -> None:
    """resolving_provider reads agents.defaults.temperature. Writing
    agent.temperature used to leave that field untouched, so the setting did
    nothing even on the launches it did not break."""
    await config_set({"key": "agent.temperature", "value": 0.4})

    payload = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert payload["agents"]["defaults"]["temperature"] == 0.4
    assert "agent" not in payload


async def test_a_write_that_would_not_load_is_refused_and_rolled_back(fake_home: Path, monkeypatch) -> None:
    """The general guard, tested by planting the defect that was fixed: any
    storage path the root model rejects must cost the caller an error, not cost
    the user their install."""
    from raven.rpc.methods.config import _STORAGE_PATHS

    cfg_path = fake_home / ".raven" / "config.json"
    await config_set({"key": "tui.theme", "value": "dracula"})
    before = cfg_path.read_text()

    monkeypatch.setitem(_STORAGE_PATHS, "language", "not_a_root_field")
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "language", "value": "zh"})

    assert cfg_path.read_text() == before, "the file must be exactly as it was"


async def test_a_refused_first_write_leaves_no_file_behind(fake_home: Path, monkeypatch) -> None:
    from raven.rpc.methods.config import _STORAGE_PATHS

    monkeypatch.setitem(_STORAGE_PATHS, "language", "not_a_root_field")
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "language", "value": "zh"})

    assert not (fake_home / ".raven" / "config.json").exists()


async def test_the_write_target_follows_raven_home(tmp_path, monkeypatch) -> None:
    """``config.set`` used to rebuild the path from Path.home(), so with
    RAVEN_HOME set it wrote into the default installation instead of the one
    running."""
    elsewhere = tmp_path / "custom-home"
    monkeypatch.setenv("RAVEN_HOME", str(elsewhere))

    await config_set({"key": "language", "value": "zh"})

    assert json.loads((elsewhere / "config.json").read_text())["language"] == "zh"


# ---------------------------------------------------------------------------
# config.unset
# ---------------------------------------------------------------------------


async def test_config_unset_removes_a_stored_override(fake_home: Path) -> None:
    await config_set({"key": "tui.theme", "value": "dark"})
    out = await config_unset({"key": "tui.theme"})
    assert out["removed"] is True
    assert out["previous"] == "dark"
    assert out["default"] is not None
    got = await config_get({"keys": ["tui.theme"]})
    assert got["config"]["tui.theme"] == out["default"]


async def test_config_unset_prunes_the_emptied_parent_table(fake_home: Path) -> None:
    await config_set({"key": "tui.theme", "value": "dark"})
    await config_unset({"key": "tui.theme"})
    payload = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert "theme" not in payload.get("tui", {})
    assert "tui" not in payload


async def test_config_unset_of_nothing_is_not_an_error(fake_home: Path) -> None:
    out = await config_unset({"key": "tui.theme"})
    assert out["removed"] is False
    assert out["previous"] is None


async def test_config_unset_non_whitelisted_raises_readonly(fake_home: Path) -> None:
    with pytest.raises(ConfigFieldReadonlyError):
        await config_unset({"key": "gateway.host"})


async def test_config_unset_model_is_refused(fake_home: Path) -> None:
    with pytest.raises(ConfigValidationError):
        await config_unset({"key": "model"})


async def test_config_unset_missing_key_raises_validation(fake_home: Path) -> None:
    with pytest.raises(ConfigValidationError):
        await config_unset({})


# ----------------------------------------------------------------------------
# permissions.mode: one conversation's own mode versus the default
# ----------------------------------------------------------------------------


@pytest.fixture
def own_mode():
    from raven.permissions.session import set_session_mode

    yield
    set_session_mode("s-1", None)


async def test_a_conversation_mode_stays_in_memory_and_off_the_default(fake_home: Path, own_mode) -> None:
    result = await config_set({"key": "permissions.mode", "value": "full", "session_id": "s-1"})
    assert result == {"applied": True, "previous": None}
    assert not (fake_home / ".raven" / "config.json").exists()
    own = await config_get({"keys": ["permissions.mode"], "session_id": "s-1"})
    assert own["config"]["permissions.mode"] == "full"
    other = await config_get({"keys": ["permissions.mode"], "session_id": "s-2"})
    assert other["config"]["permissions.mode"] == "smart"
    default = await config_get({"keys": ["permissions.mode"]})
    assert default["config"]["permissions.mode"] == "smart"


async def test_a_conversation_mode_moves_both_ways(fake_home: Path, own_mode) -> None:
    await config_set({"key": "permissions.mode", "value": "ask", "session_id": "s-1"})
    result = await config_set({"key": "permissions.mode", "value": "full", "session_id": "s-1"})
    assert result["previous"] == "ask"
    own = await config_get({"keys": ["permissions.mode"], "session_id": "s-1"})
    assert own["config"]["permissions.mode"] == "full"


async def test_scope_default_writes_the_file_even_with_a_session(fake_home: Path, own_mode) -> None:
    await config_set({"key": "permissions.mode", "value": "smart", "session_id": "s-1", "scope": "default"})
    saved = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert saved["permissions"]["mode"] == "smart"
    # A conversation with no mode of its own follows the default it just moved to.
    own = await config_get({"keys": ["permissions.mode"], "session_id": "s-1"})
    assert own["config"]["permissions.mode"] == "smart"


async def test_scope_session_without_a_session_is_refused(fake_home: Path) -> None:
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "permissions.mode", "value": "full", "scope": "session"})
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "permissions.mode", "value": "full", "scope": "session", "session_id": None})


async def test_scope_both_is_refused_for_a_permission_mode(fake_home: Path) -> None:
    """``both`` is the model switch's third scope; a permission mode has no
    "new conversations start on this" half to write twice, and accepting the
    value would silently treat it as a session write."""
    with pytest.raises(ConfigValidationError):
        await config_set({"key": "permissions.mode", "value": "full", "scope": "both", "session_id": "s-1"})


async def test_a_conversation_mode_before_the_first_message_writes_no_session_file(tmp_path, own_mode) -> None:
    """The same lazy rule the model follows: remembered in memory, on disk with
    the session's first real save, never as a manufactured empty record."""
    from raven.session.manager import SessionManager

    sessions = SessionManager(tmp_path)
    loop = SimpleNamespace(sessions=sessions)

    await config_set({"key": "permissions.mode", "value": "full", "session_id": "s-1"}, agent_loop_factory=lambda: loop)

    assert sessions.exists("s-1") is False
    assert sessions.get_or_create("s-1").metadata["permissions_mode"] == "full"


async def test_a_conversation_mode_on_a_saved_session_is_persisted_at_once(tmp_path, own_mode) -> None:
    from raven.session.manager import SessionManager

    sessions = SessionManager(tmp_path)
    sessions.save(sessions.get_or_create("s-1"))
    loop = SimpleNamespace(sessions=sessions)

    await config_set(
        {"key": "permissions.mode", "value": "smart", "session_id": "s-1"}, agent_loop_factory=lambda: loop
    )

    assert SessionManager(tmp_path).peek("s-1").metadata["permissions_mode"] == "smart"


async def test_a_conversation_mode_keeps_a_key_another_writer_added(tmp_path, own_mode) -> None:
    """Remembering the mode on the record speaks for that one key.

    It used to save the whole session, so a flag written to the file after this
    manager loaded its copy -- archiving from another client, say -- was gone
    the next time somebody switched the conversation's mode.
    """
    from raven.session.manager import SessionManager

    sessions = SessionManager(tmp_path)
    sessions.save(sessions.get_or_create("s-1"))
    loop = SimpleNamespace(sessions=sessions)
    SessionManager(tmp_path).append_metadata_patch("s-1", {"archived": True})
    assert sessions.get_or_create("s-1").metadata.get("archived") is None

    await config_set(
        {"key": "permissions.mode", "value": "smart", "session_id": "s-1"}, agent_loop_factory=lambda: loop
    )

    reloaded = SessionManager(tmp_path).peek("s-1")
    assert reloaded.metadata["permissions_mode"] == "smart"
    assert reloaded.metadata.get("archived") is True


async def test_config_set_model_default_scope_persists_when_no_loop_can_be_built(fake_home: Path) -> None:
    """A gateway that started on an empty config has no loop and a latched build
    error; the first-run wizard's first default still has to land on disk."""
    from raven.rpc.errors import InternalError

    (fake_home / ".raven").mkdir()
    (fake_home / ".raven" / "config.json").write_text(json.dumps({"providers": {"deepseek": {"apiKey": "sk-x"}}}))

    def _no_loop():
        raise InternalError("no provider is configured yet", data={"reason": "missing_credentials"})

    out = await config_set(
        {"key": "model", "value": "deepseek-chat", "provider": "deepseek", "scope": "default"},
        agent_loop_factory=_no_loop,
    )

    assert out["applied"] is True
    cfg = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert cfg["agents"]["defaults"]["model"] == "deepseek/deepseek-chat"
    assert cfg["agents"]["defaults"]["provider"] == "deepseek"


async def test_config_set_model_surfaces_a_build_crash_instead_of_persisting(fake_home: Path) -> None:
    """The factory raises the one build error the gateway latched at start. Only
    the unfinished-install kind means "nothing to validate against"; an engine
    crash reported as saved would hide the crash behind a green save."""
    from raven.rpc.errors import InternalError

    (fake_home / ".raven").mkdir()
    (fake_home / ".raven" / "config.json").write_text(json.dumps({"providers": {"deepseek": {"apiKey": "sk-x"}}}))

    def _crashed():
        raise InternalError("plugin init failed", data={"reason": "uncaught", "exception_type": "TypeError"})

    with pytest.raises(InternalError, match="plugin init failed"):
        await config_set(
            {"key": "model", "value": "deepseek-chat", "provider": "deepseek", "scope": "default"},
            agent_loop_factory=_crashed,
        )
    cfg = json.loads((fake_home / ".raven" / "config.json").read_text())
    assert "model" not in cfg.get("agents", {}).get("defaults", {})


async def test_a_first_run_assembles_the_stack_it_started_without(fake_home: Path) -> None:
    """The write that completes a first run also gets this process a loop.

    A process that came up with no model has no loop, and the wiring a turn
    needs is put together with it -- so the config being right was not enough,
    and the reply could only say the gateway had to come back. It now asks the
    host to assemble the stack that was skipped, and reports what came back.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"providers": {"deepseek": {"apiKey": "sk-deep"}}}), encoding="utf-8")

    seen: list[str] = []

    async def _ensure_stack() -> bool:
        seen.append(json.loads((cfg / "config.json").read_text())["agents"]["defaults"]["model"])
        return True

    result = await config_set(
        {"key": "model", "value": "deepseek-chat", "provider": "deepseek"},
        agent_loop_factory=_first_run_factory,
        ensure_stack=_ensure_stack,
    )

    assert result["applied"] is True
    # Asked only after the write: the assembly builds from the config on disk,
    # so a build requested any earlier would rebuild the state that had no
    # model and refuse for the same reason all over again.
    assert seen == ["deepseek/deepseek-chat"]
    assert "needs_restart" not in result


async def test_a_first_run_that_cannot_be_assembled_still_says_restart(fake_home: Path) -> None:
    """An assembly that fails leaves the claim it was meant to remove.

    The write landed and this process still cannot run a turn on it -- the same
    state as before, reached a different way. The flag is the honest answer for
    both, which is why it survives rather than being deleted with the limit.
    """
    cfg = fake_home / ".raven"
    cfg.mkdir(exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({"providers": {"deepseek": {"apiKey": "sk-deep"}}}), encoding="utf-8")

    async def _ensure_stack() -> bool:
        return False

    result = await config_set(
        {"key": "model", "value": "deepseek-chat", "provider": "deepseek"},
        agent_loop_factory=_first_run_factory,
        ensure_stack=_ensure_stack,
    )

    assert result["applied"] is True
    assert result["needs_restart"] is True


async def test_a_switch_on_a_running_process_never_asks_for_an_assembly(fake_home: Path, monkeypatch) -> None:
    """A process that already has a loop re-points it; it does not rebuild.

    Assembly is expensive and a setting write is on the page's critical path.
    The seam is reached only through the answer that says this process has no
    loop, so an ordinary switch cannot pay for one.
    """
    import raven.rpc.methods.config as config_mod

    loop = _FakeLoop("old-prov", "old-model")
    monkeypatch.setattr(config_mod, "make_provider", lambda _cfg: SimpleNamespace(name="new-prov"))
    monkeypatch.setattr(
        config_mod,
        "load_runtime_config",
        lambda *a, **k: SimpleNamespace(agents=SimpleNamespace(defaults=SimpleNamespace(model="", provider="auto"))),
    )

    asked = False

    async def _ensure_stack() -> bool:
        nonlocal asked
        asked = True
        return True

    result = await config_set(
        {"key": "model", "value": "anthropic/claude-opus-4-8", "provider": "anthropic", "scope": "default"},
        agent_loop_factory=lambda: loop,
        ensure_stack=_ensure_stack,
    )

    assert result["applied"] is True
    assert asked is False
