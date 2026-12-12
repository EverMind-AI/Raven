"""Model selection for the strong editor and weak runner."""

from urllib.parse import urlsplit

DEFAULT_STRONG = "tokrouter/gpt-6.2-sol"
DEFAULT_WEAK = "deepseek/deepseek-flash"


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


def role_connection(config, model: str, role: str):
    from raven.providers.auth import credential_status
    from raven.providers.wire import stored_model_id, stored_provider_name

    routed = resolve_host_model(model, config.providers.model_dump(exclude_unset=True))
    name = stored_provider_name(routed, providers=config.providers)
    if "/" not in routed:
        name = config.get_provider_name(routed)
        if name:
            routed = stored_model_id(name, routed)
    name = name or routed.split("/", 1)[0]
    section = config.providers.get(name)
    if section is None or not credential_status(name, section, include_external=True).ok:
        raise ValueError(
            f"Configure a provider connection for the {role} model {model} in Raven model provider settings."
        )
    return routed, name, section


def role_models(record: dict) -> tuple[str, str]:
    legacy_strong = DEFAULT_WEAK if record.get("model") == "deepseek" else DEFAULT_STRONG
    strong, weak = record.get("strong_model"), record.get("weak_model")
    return legacy_strong if strong is None else strong, DEFAULT_WEAK if weak is None else weak


def model_options(config) -> list[str]:
    from raven.config.update_providers import list_providers
    from raven.providers.wire import stored_model_id, stored_provider_name
    from raven.rpc.methods.model import _model_labels, _provider_models

    default_editor = resolve_host_model(DEFAULT_STRONG, config.providers.model_dump(exclude_unset=True))
    editor_provider, editor_id = default_editor.split("/", 1)
    options = []
    for row in list_providers():
        if not row["configured"]:
            continue
        name = row["name"]
        section = config.providers.get(name)
        models = list(section.models or []) if section else []
        if not models:
            models = _provider_models(name, configured=True, section=section)
            if name == editor_provider and editor_id not in models:
                models = [*models, editor_id]
        if config.get_provider_name() == name and config.agents.defaults.model not in models:
            models = [config.agents.defaults.model, *models]
        labels = _model_labels(name, models, section=section)
        for model in models:
            facts = labels.get(model, {})
            if facts.get("kind", "text") == "text":
                routed = stored_model_id(name, model)
                if stored_provider_name(routed, providers=config.providers) != name:
                    routed = f"{name}/{model}"
                options.append(routed)
    default = stored_model_id(config.get_provider_name() or "", config.agents.defaults.model)
    return sorted(set(options), key=lambda model: (model != default, model))
