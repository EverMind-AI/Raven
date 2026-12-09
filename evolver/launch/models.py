"""Role call_fn factory: yaml ``models:`` section -> {driver, design, verdict}.

Provider specs:

- ``{provider: openai_compat, base_url, model, ...}`` -> one OpenAI-compatible
  chat endpoint (:func:`evolver.orchestrator.providers.openai_compat.make_call_fn`).
- ``{provider: claude_cli, model, ...}`` -> ``claude -p`` subprocess per call.
- ``{provider: raven, model?, api_base?, api_key_env?}`` -> raven's own
  ``LitellmProvider`` bridged to a sync call_fn; ``model`` omitted falls back
  to the raven config's ``agents.defaults.model`` — so a config file with no
  ``models:`` section evolves with whatever model Raven itself is running.

Role fallbacks: ``design`` omitted -> reuse driver; ``verdict`` omitted ->
None (the orchestrator then drafts verdicts with the driver). Note the driver
model and the *subject's* model are different knobs: the subject agent's model
lives in the bench config and is pinned for the whole run (same-regime rule).
"""

from __future__ import annotations

import asyncio
from typing import Callable, Optional
from urllib.parse import urlsplit

CallFn = Callable[[list], str]

_DEFAULT_SPEC = {"provider": "raven"}


def resolve_host_model(model: str, providers: dict) -> str:
    """TokRouter may be registered under its name or as Raven's custom endpoint."""
    if not model.startswith("tokrouter/") or providers.get("tokrouter"):
        return model
    custom = providers.get("custom") or {}
    fallback = custom.get("api_base") or custom.get("apiBase") or ""
    addresses = [ep.get("api_base") or ep.get("apiBase") or fallback for ep in custom.get("endpoints") or []]
    endpoints = [urlsplit(address) for address in addresses or [fallback]]
    if all(endpoint.scheme == "https" and endpoint.hostname == "tokrouter.ai" for endpoint in endpoints):
        return "custom/" + model.split("/", 1)[1]
    return model


def _raven_default_model() -> str:
    from raven.config.loader import load_config

    return load_config().agents.defaults.model


def make_raven_call_fn(
    model: Optional[str] = None,
    *,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
    max_tokens: int = 8192,
    temperature: float = 0.0,
    reasoning_effort: Optional[str] = None,
) -> CallFn:
    from raven.config.loader import load_config
    from raven.providers.auth import MissingCredentialsError
    from raven.providers.factory import make_provider
    from raven.providers.litellm_provider import LiteLLMProvider
    from raven.providers.registry import split_model_id

    cfg = load_config()
    defaults = cfg.agents.defaults
    target_model = model or defaults.model
    if api_key is None and api_base is None:
        target_model = resolve_host_model(target_model, cfg.providers.model_dump(exclude_unset=True))
    eff_reasoning = reasoning_effort if reasoning_effort is not None else defaults.reasoning_effort

    merged_overrides = dict(defaults.model_overrides or {})

    provider = None
    if api_key is None and api_base is None:
        cfg_copy = cfg.model_copy(deep=True)
        cfg_copy.agents.defaults.model = target_model
        cfg_copy.agents.defaults.reasoning_effort = eff_reasoning
        head = split_model_id(target_model)[0]
        if head and cfg_copy.providers.get(head) is not None:
            cfg_copy.agents.defaults.provider = head
        cfg_copy.agents.defaults.model_overrides = merged_overrides
        try:
            provider = make_provider(cfg_copy, model=target_model)
        except MissingCredentialsError:
            provider = None
    if provider is None:
        provider = LiteLLMProvider(
            api_key=api_key,
            api_base=api_base,
            default_model=target_model,
            # The user's per-model overrides apply here too: a model that needs a
            # particular temperature needs it whichever code path calls it.
            model_overrides=merged_overrides,
        )

    def call(messages: list) -> str:
        # Sync bridge: each call owns a private event loop, so this is safe
        # from the loop's worker threads (parallel taxonomy induction).
        call_kwargs: dict = {
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if eff_reasoning is not None:
            call_kwargs["reasoning_effort"] = eff_reasoning
        resp = asyncio.run(provider.chat_with_retry(messages, **call_kwargs))
        if getattr(resp, "finish_reason", None) == "error":
            from raven.providers.call_record import scrub_credentials

            detail = scrub_credentials(resp.content or "provider returned an error")
            raise RuntimeError(f"{target_model}: {detail[:400]}")
        content = getattr(resp, "content", None)
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("raven provider returned empty content")
        return content

    return call


def build_call_fn(spec: dict, *, role: str = "?") -> CallFn:
    try:
        return _build_call_fn(spec)
    except TypeError as exc:
        # An unknown/missing kwarg in the provider factory is a config typo,
        # not a programming error — surface it as the readable kind.
        raise ValueError(f"models.{role}: {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"models.{role}: {exc}") from exc


def _build_call_fn(spec: dict) -> CallFn:
    if not isinstance(spec, dict):
        raise ValueError(f"model spec must be a mapping, got {type(spec).__name__}")
    kind = spec.get("provider", "raven")
    kwargs = {k: v for k, v in spec.items() if k != "provider"}
    if kind == "openai_compat":
        from evolver.orchestrator.providers.openai_compat import make_call_fn

        if "retry_delays" in kwargs:
            delays = kwargs["retry_delays"]
            if not isinstance(delays, (list, tuple)):
                raise ValueError("retry_delays must be a list of seconds")
            kwargs["retry_delays"] = tuple(delays)
        return make_call_fn(**kwargs)
    if kind == "claude_cli":
        import shutil

        from evolver.orchestrator.providers.claude_cli import make_claude_call_fn

        model = kwargs.pop("model", None)
        if not model:
            raise ValueError("claude_cli spec requires 'model'")
        claude_bin = kwargs.get("claude_bin", "claude")
        if shutil.which(claude_bin) is None:
            raise ValueError(
                f"claude_cli: {claude_bin!r} not found on PATH — install the "
                "Claude Code CLI and log in, or switch this role to "
                "openai_compat/raven"
            )
        return make_claude_call_fn(model, **kwargs)
    if kind == "raven":
        model = kwargs.pop("model", None)
        return make_raven_call_fn(model, **kwargs)
    raise ValueError(f"unknown model provider {kind!r} (expected openai_compat / claude_cli / raven)")


def build_role_call_fns(models_cfg: dict) -> dict[str, Optional[CallFn]]:
    driver = build_call_fn(models_cfg.get("driver", _DEFAULT_SPEC), role="driver")
    design = build_call_fn(models_cfg["design"], role="design") if models_cfg.get("design") else driver
    verdict = build_call_fn(models_cfg["verdict"], role="verdict") if models_cfg.get("verdict") else None
    return {"driver": driver, "design": design, "verdict": verdict}


def describe_models(models_cfg: dict) -> dict:
    """Resolved model description for the run_meta snapshot (no secrets)."""
    out = {}
    for role in ("driver", "design", "verdict"):
        spec = models_cfg.get(role)
        if spec is None:
            if role == "driver":
                spec = _DEFAULT_SPEC
            elif role == "design":
                spec = {"inherit": "driver"}
            else:
                spec = {"omitted": "driver drafts verdicts"}
        out[role] = {k: v for k, v in spec.items() if "key" not in k.lower()}
        if (
            out[role].get("provider", "raven") == "raven"
            and "model" not in out[role]
            and "inherit" not in out[role]
            and "omitted" not in out[role]
        ):
            try:
                out[role]["model"] = _raven_default_model()
            except Exception:  # noqa: BLE001 — description is best-effort
                out[role]["model"] = "<raven default>"
    return out


__all__ = ["CallFn", "build_call_fn", "build_role_call_fns", "describe_models", "make_raven_call_fn"]
