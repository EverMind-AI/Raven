"""Model selection for the strong editor and weak AppWorld runner."""

DEFAULT_STRONG = "tokrouter/gpt-6.2-sol"
DEFAULT_WEAK = "deepseek/deepseek-flash"


def role_connection(config, model: str, role: str):
    from evolver.launch.models import resolve_host_model
    from raven.config.update_providers import provider_connection

    routed = resolve_host_model(model, config.providers.model_dump(exclude_unset=True))
    name = routed.split("/", 1)[0]
    section = config.providers.get(name)
    if section is None or not provider_connection(name, section)[1]:
        raise ValueError(f"Configure an API key for the {role} model {model} in Raven model provider settings.")
    return routed, name, section


def role_models(record: dict) -> tuple[str, str]:
    legacy_strong = DEFAULT_WEAK if record.get("model") == "deepseek" else DEFAULT_STRONG
    strong, weak = record.get("strong_model"), record.get("weak_model")
    return legacy_strong if strong is None else strong, DEFAULT_WEAK if weak is None else weak


def model_options(config) -> list[str]:
    from raven.config.update_providers import provider_connection
    from raven.providers.catalog import describe
    from raven.providers.registry_data import kind_of

    options = {DEFAULT_STRONG, DEFAULT_WEAK}
    for name in config.providers.model_fields_set:
        section = config.providers.get(name)
        if section is None or not section.models or not provider_connection(name, section)[1]:
            continue
        for model in section.models:
            row = describe(name, model, overlay=section.model_overlay.get(model))
            if kind_of(row.capabilities, row.output_modalities) == "text":
                options.add(model if model.startswith(name + "/") else f"{name}/{model}")
    return sorted(options)
