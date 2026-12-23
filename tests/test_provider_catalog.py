"""Catalog-shape tests for the LLM provider registry and backend classes.

These pin the *current* shape so that adding / removing a provider spec or a
concrete backend class trips a test instead of silently drifting.
"""

from __future__ import annotations

import pytest

from raven.providers.base import LLMProvider
from raven.providers.common_models import common_models_for
from raven.providers.registry import PROVIDERS, find_by_name

# Pin the current registry so any drift (add/remove a ProviderSpec) is caught here.
EXPECTED_PROVIDER_NAMES = {
    "custom",
    "azure_openai",
    "openrouter",
    "aihubmix",
    "siliconflow",
    "volcengine",
    "anthropic",
    "openai",
    "openai_codex",
    "github_copilot",
    "deepseek",
    "gemini",
    "zai",
    "dashscope",
    "moonshot",
    "nvidia_nim",
    "minimax",
    "minimax_cn_api",
    "minimax_global",
    "minimax_cn",
    "hosted_vllm",
    "lm_studio",
    "ollama_chat",
    "groq",
    "xai",
    "mistral",
    "together_ai",
    "fireworks_ai",
    "perplexity",
    "cerebras",
    "huggingface",
    "poe",
    "xiaomi_mimo",
    "baichuan",
    "baidu_cloud",
    "stepfun",
    "longcat",
    "modelscope",
    "qiniu",
    "ai302",
    "dmxapi",
    "burncloud",
    "ocoolai",
    "ppio",
    "lanyun",
    "alayanew",
    "sophnet",
    "tokenhub",
    "xirang",
    "ph8",
    "aionly",
    "radeon_cloud",
    "opper",
    "worldrouter",
    "gpustack",
    "ovms",
    "splash",
    "bigmodel",
}


def test_registry_has_exactly_58_providers() -> None:
    assert len(PROVIDERS) == 58
    assert len(EXPECTED_PROVIDER_NAMES) == 58


def test_registry_provider_name_set_is_pinned() -> None:
    assert {spec.name for spec in PROVIDERS} == EXPECTED_PROVIDER_NAMES


def test_provider_names_are_unique() -> None:
    names = [spec.name for spec in PROVIDERS]
    assert len(names) == len(set(names))


def test_concrete_providers_have_https_homepages() -> None:
    missing_or_insecure = {
        spec.name: spec.homepage
        for spec in PROVIDERS
        if spec.name != "custom" and not spec.homepage.startswith("https://")
    }
    assert not missing_or_insecure


def test_a_specs_route_prefix_is_a_provider_litellm_knows() -> None:
    """The prefix decides where LiteLLM sends the request.

    Defaulting it to our own name only works while that name is one LiteLLM
    carries; a name it does not know would route every request nowhere.
    """
    import litellm

    known = {str(getattr(p, "value", p)) for p in litellm.provider_list}
    for spec in PROVIDERS:
        if spec.model_prefix:
            assert spec.model_prefix in known, spec.name


def test_via_driver_names_another_vendor_that_litellm_actually_speaks() -> None:
    """A borrowed driver must be somebody else's, and must exist.

    Naming your own driver is a no-op that invites the two to drift apart;
    naming a vendor LiteLLM has never heard of routes nowhere. Neither can be
    caught by reading the field -- only by checking it against LiteLLM.
    """
    from raven.providers.litellm_setup import import_litellm

    known = {str(getattr(p, "value", p)) for p in import_litellm().provider_list}
    for spec in PROVIDERS:
        if not spec.via_driver:
            continue
        assert spec.via_driver not in spec.route_names, f"{spec.name}: via_driver is one of its own names"
        assert spec.via_driver in known, f"{spec.name}: LiteLLM does not know driver {spec.via_driver!r}"


def test_a_providers_name_is_litellms_spelling_whenever_litellm_has_one() -> None:
    """One name per provider: ours is LiteLLM's wherever LiteLLM has one.

    This is what removed the reconciliation layer. A spec whose own name is
    absent from LiteLLM while an alias of it is present means the rename went
    the wrong way, and every prefix comparison downstream inherits two answers.
    """
    from raven.providers.litellm_setup import import_litellm

    known = {str(getattr(p, "value", p)) for p in import_litellm().provider_list}
    for spec in PROVIDERS:
        stale = [a for a in spec.name_aliases if a in known and spec.name not in known]
        assert not stale, f"{spec.name}: LiteLLM knows {stale} but not {spec.name!r} -- adopt LiteLLM's spelling"


def test_registry_and_schema_declare_the_same_providers() -> None:
    # A provider needs both a ProviderSpec (env keys, prefixes, detection) and a
    # ProvidersConfig field (where its credentials live). Miss either half and it
    # is unconfigurable or unreachable, with nothing else failing.
    from raven.config.schema import ProvidersConfig

    assert {spec.name for spec in PROVIDERS} == set(ProvidersConfig.model_fields)


# Direct providers seeded in the model picker (issue #100). Each must expose a
# non-empty default_model drawn from its curated shortlist, so the onboarding
# fallback and the picker stay in sync and no provider defaults to empty.
_SEEDED_DIRECT_PROVIDERS = [
    "deepseek",
    "openai",
    "anthropic",
    "gemini",
    "zai",
    "dashscope",
    "groq",
    "nvidia_nim",
    "minimax_cn_api",
    "minimax_global",
    "minimax_cn",
]


@pytest.mark.parametrize("slug", _SEEDED_DIRECT_PROVIDERS)
def test_seeded_provider_default_model_in_shortlist(slug: str) -> None:
    default = find_by_name(slug).default_model
    assert default, f"{slug} has no default_model"
    assert default in common_models_for(slug)


def test_no_shortlist_omits_its_own_providers_default_model() -> None:
    """Derived from the registry, so a new provider is covered without editing a list.

    The list above pins which providers must be seeded at all; this pins the
    consistency of every provider that is. A default_model absent from its own
    non-empty shortlist means the picker recommends an id it does not offer --
    which is how OpenRouter kept pointing at claude-sonnet-4-5 after the
    shortlist moved to claude-sonnet-5.
    """
    drifted = {
        spec.name: spec.default_model
        for spec in PROVIDERS
        if spec.default_model and (shortlist := common_models_for(spec.name)) and spec.default_model not in shortlist
    }
    assert not drifted


def _concrete_provider_subclasses() -> set[type]:
    """All non-abstract LLMProvider subclasses defined in raven.providers."""
    # Import each backend module so its subclass is registered on LLMProvider.
    import raven.providers.azure_openai_provider  # noqa: F401
    import raven.providers.endpoint_rotor  # noqa: F401
    import raven.providers.litellm_provider  # noqa: F401
    import raven.providers.minimax_oauth_provider  # noqa: F401
    import raven.providers.openai_codex_provider  # noqa: F401
    import raven.providers.per_model_provider  # noqa: F401
    import raven.providers.relay_provider  # noqa: F401

    seen: set[type] = set()
    stack = list(LLMProvider.__subclasses__())
    while stack:
        cls = stack.pop()
        stack.extend(cls.__subclasses__())
        if getattr(cls, "__abstractmethods__", frozenset()):
            continue
        # LazyProvider is a proxy over a real backend, not a backend itself, and
        # is not imported above -- so its presence via __subclasses__ depends on
        # ambient imports from other tests. Skip it to keep the set deterministic.
        if cls.__module__ == "raven.providers.lazy":
            continue
        if cls.__module__.startswith("raven.providers"):
            seen.add(cls)
    return seen


def test_exactly_these_concrete_backend_classes() -> None:
    # This asserts class existence only, not the dispatch wiring.
    from raven.providers.anthropic_messages_provider import AnthropicMessagesProvider
    from raven.providers.azure_openai_provider import AzureOpenAIProvider
    from raven.providers.endpoint_rotor import EndpointRotorProvider
    from raven.providers.litellm_provider import LiteLLMProvider
    from raven.providers.minimax_oauth_provider import MiniMaxOAuthProvider
    from raven.providers.openai_codex_provider import OpenAICodexProvider
    from raven.providers.openai_responses_provider import OpenAIResponsesProvider
    from raven.providers.per_model_provider import PerModelProvider
    from raven.providers.relay_provider import RelayProvider
    from raven.providers.resolving_provider import ResolvingProvider

    expected = {
        LiteLLMProvider,
        AzureOpenAIProvider,
        OpenAICodexProvider,
        MiniMaxOAuthProvider,
        PerModelProvider,
        ResolvingProvider,
        # Multi-endpoint rotation/failover wrapper: a real backend in dispatch
        # terms -- make_provider returns it for a section that resolves to
        # more than one endpoint.
        EndpointRotorProvider,
        # The two native transports a per-model protocol can select instead of
        # the LiteLLM chat path (providers.<slug>.protocol / modelProtocols).
        OpenAIResponsesProvider,
        AnthropicMessagesProvider,
        # The LiteLLM chat path when the host that launched this agent makes its
        # calls (the LLM relay): built in LiteLLMProvider's place by the factory.
        RelayProvider,
    }
    assert _concrete_provider_subclasses() == expected
    for cls in expected:
        assert issubclass(cls, LLMProvider)


def test_every_gateway_prefixes_the_models_it_routes() -> None:
    """The prefix is what sends the request to the gateway rather than the vendor.

    Reading the raw registry field instead of the resolved prefix dropped it for
    any gateway whose name is already LiteLLM's, so a stored "anthropic/claude-x"
    went out unprefixed and LiteLLM handed the gateway's key to Anthropic.
    """
    from raven.providers.litellm_provider import LiteLLMProvider

    for spec in PROVIDERS:
        if not spec.is_gateway:
            continue
        provider = LiteLLMProvider(api_key="K", provider_name=spec.name, default_model="probe-model")
        resolved = provider._resolve_model("probe-model")
        assert resolved.startswith(f"{spec.model_prefix}/"), f"{spec.name}: {resolved}"


def test_a_failed_catalogue_read_is_not_cached_for_the_life_of_the_process() -> None:
    """The index is cached; a failure to build it must not be.

    ``lru_cache`` remembers whatever the call returned, so an empty result from a
    transient import failure would leave every provider that has no curated
    shortlist showing no models at all, for as long as the process runs, with no
    way to retry. Eleven providers depend on this index for their candidates.
    """
    from functools import lru_cache

    from raven.providers import common_models

    calls = {"n": 0}
    real = common_models._cached_chat_models_by_provider

    # Wrapped in a genuine lru_cache rather than a stub with an inert cache_clear:
    # what is under test is that the next call retries, and a stubbed clear made
    # the test pass either way. For this case the retry comes from lru_cache
    # storing only successful returns -- the guarantee the code leans on.
    @lru_cache(maxsize=1)
    def _fail_then_succeed() -> dict[str, tuple[str, ...]]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient import failure")
        return {"deepseek": ("deepseek/deepseek-chat",)}

    common_models._cached_chat_models_by_provider = _fail_then_succeed  # type: ignore[assignment]
    try:
        assert common_models._litellm_chat_models_by_provider() == {}
        assert common_models._litellm_chat_models_by_provider() == {"deepseek": ("deepseek/deepseek-chat",)}
        assert calls["n"] == 2, "the second read never happened, so the failure was cached"
    finally:
        common_models._cached_chat_models_by_provider = real  # type: ignore[assignment]
        real.cache_clear()


def test_an_empty_catalogue_is_not_cached_either() -> None:
    """An import that succeeds but yields nothing is the same hazard.

    It is what a LiteLLM whose table has not loaded yet returns, and caching it
    is indistinguishable from caching the failure above.
    """
    from functools import lru_cache

    from raven.providers import common_models

    calls = {"n": 0}
    real = common_models._cached_chat_models_by_provider

    @lru_cache(maxsize=1)
    def _empty_then_full() -> dict[str, tuple[str, ...]]:
        calls["n"] += 1
        return {} if calls["n"] == 1 else {"deepseek": ("deepseek/deepseek-chat",)}

    common_models._cached_chat_models_by_provider = _empty_then_full  # type: ignore[assignment]
    try:
        assert common_models._litellm_chat_models_by_provider() == {}
        assert common_models._litellm_chat_models_by_provider() != {}
        assert calls["n"] == 2, "the second read never happened, so the empty result was cached"
    finally:
        common_models._cached_chat_models_by_provider = real  # type: ignore[assignment]
        real.cache_clear()


def test_a_model_family_quirk_is_declared_not_branched_on_in_the_factory() -> None:
    """The factory builds providers; it does not know which models need what.

    OpenRouter's qwen routing flag lived as an `if` there, because a fact about
    one model family behind one gateway had nowhere else to go. A second such
    fact would have meant a second branch.
    """
    from pathlib import Path

    from raven.providers import factory as _helpers
    from raven.providers.capabilities import wire_overrides

    assert wire_overrides("openrouter", "openrouter/qwen/qwen3.7-max") == {"reasoning": {"enabled": False}}
    assert wire_overrides("openrouter", "openrouter/anthropic/claude-opus-4-8") == {}
    assert wire_overrides("anthropic", "anthropic/qwen-lookalike") == {}, "another provider must not inherit it"

    source = Path(_helpers.__file__).read_text(encoding="utf-8")
    assert "qwen" not in source, "the model-family branch is back in the factory"


def test_the_bundled_registry_is_packaged() -> None:
    """A data file the wheel omits is missing only for installed users.

    The build include list is a whitelist of patterns, so a new non-Python asset
    is absent from the wheel by default -- and every test here runs from a source
    checkout, where it is present either way.
    """
    import fnmatch
    import tomllib
    from pathlib import Path

    from raven.providers.registry_data import MODELS_FILE, PROVIDER_MODELS_FILE, PROVIDERS_FILE

    root = Path(__file__).resolve().parents[1]
    patterns = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["include"]
    for path in (MODELS_FILE, PROVIDER_MODELS_FILE, PROVIDERS_FILE):
        assert path.exists(), f"{path.name} is missing; run scripts/refresh_provider_registry.py"
        relative = str(path.relative_to(root))
        assert any(fnmatch.fnmatch(relative, p) for p in patterns), f"{relative} matches no build include pattern"


#: Providers whose models the registry labels today. A refresh that drops one is
#: a regression no total can show: the catalogue grew from 16 providers to 37
#: while a criterion change silently took every label off three gateways, and
#: both the provider count and the model count still went up. Taking a name off
#: this list means arguing the vendor is gone, not noticing a test went red.
LABELLED_PROVIDERS = frozenset(
    {
        "aihubmix",
        "anthropic",
        "azure_openai",
        "cerebras",
        "dashscope",
        "deepseek",
        "gemini",
        "github_copilot",
        "groq",
        "huggingface",
        "minimax",
        "minimax_cn",
        "minimax_cn_api",
        "minimax_global",
        "mistral",
        "moonshot",
        "openai",
        "openrouter",
        "perplexity",
        "poe",
        "siliconflow",
        "xai",
        "zai",
    }
)


def test_a_rank_only_row_does_not_hide_the_row_that_describes_the_model() -> None:
    """A curated entry ranks a model; it does not describe one.

    A provider upstream carries no rows for gets its shortlist from the curated
    array alone, so the row filed under it holds a rank and nothing else. Found
    by provider, that row is not None, which used to end the lookup and label
    the model with its own id -- the picker then offered a shortlist of bare ids
    for exactly the providers whose shortlist had to be written by hand.
    """
    from raven.providers.catalog import SOURCE_SNAPSHOT, describe
    from raven.providers.common_models import common_models_for
    from raven.providers.registry_data import row_by_name, row_for
    from raven.providers.wire import split_model_id

    shadowed = []
    for spec in PROVIDERS:
        for stored in common_models_for(spec.name):
            vendor_id = split_model_id(stored)[1] or stored
            own = row_for(spec.name, vendor_id)
            if own is None or own.name:
                continue
            # Nameless under its own provider, but described elsewhere: the
            # borrowed row is what a reader must be shown.
            elsewhere = row_by_name(vendor_id)
            if elsewhere is not None and elsewhere.name:
                shadowed.append((spec.name, stored, describe(spec.name, stored).source))

    regressed = [row for row in shadowed if row[2] != SOURCE_SNAPSHOT]
    assert not regressed, f"a rank-only row hid a described one: {regressed}"
    assert shadowed, "no curated row is currently nameless -- this guard now proves nothing"


def _rows_by_provider() -> dict[str, list]:
    from collections import defaultdict

    from raven.providers.registry_data import _index

    out: dict[str, list] = defaultdict(list)
    for (provider, _), row in _index().items():
        out[provider].append(row)
    return out


def test_the_registry_labels_every_provider_it_labelled_before() -> None:
    rows = _rows_by_provider()
    missing = sorted(LABELLED_PROVIDERS - set(rows))
    assert not missing, f"the refresh dropped labels for: {missing}"

    # Present, non-empty, and every row unlabelled renders exactly like being
    # absent -- the id as its own label -- so presence alone is not the property.
    unlabelled = sorted(name for name in LABELLED_PROVIDERS if not any(row.name for row in rows[name]))
    assert not unlabelled, f"present but no model carries a name: {unlabelled}"


def test_the_registry_records_where_it_came_from() -> None:
    """Provenance a reader can act on, not a date they have to trust.

    The catalogue is refreshed from someone else's repository; without the
    revision it was built at, "the registry is stale" is unanswerable and a
    regenerated file is unreviewable. That revision is the commit when the rows
    came from the repository tree, and the SHA-256 of the rendered ``api.json``
    when they came from that file -- ``sha_kind`` says which, and a file written
    before the kind was recorded is a commit.
    """
    import json

    from raven.providers.registry_data import MODELS_FILE, PROVIDER_MODELS_FILE, PROVIDERS_FILE

    for path in (MODELS_FILE, PROVIDER_MODELS_FILE, PROVIDERS_FILE):
        source = json.loads(path.read_text(encoding="utf-8")).get("_source")
        assert source, f"{path.name} has no _source; regenerate with scripts/refresh_provider_registry.py"
        assert source.keys() >= {"repo", "ref", "sha"}, source
        kind = source.get("sha_kind", "commit")
        assert kind in {"commit", "content"}, source
        assert len(source["sha"]) == (64 if kind == "content" else 40), source["sha"]


def test_the_registry_carries_no_context_window_anywhere() -> None:
    """The one number these files must never answer, asserted field by field.

    A window sizes trimming, so it shapes the next request and only the tables
    that also route may answer it (``providers/rates.py``). Everything else here
    is read for display: a stale tag costs an icon, a stale price costs an
    inaccurate total. Carrying a window would make a community-maintained file
    able to cause a truncated request, which is the failure the split exists to
    prevent. ``maxOutputTokens`` is not that number -- it is a ceiling the
    provider enforces, reported next to the model, and nothing sizes a prompt
    with it.
    """
    import json

    from raven.providers.registry_data import MODELS_FILE, PROVIDER_MODELS_FILE

    banned = {"contextWindow", "context_window", "context", "maxInputTokens", "limit"}
    for path in (MODELS_FILE, PROVIDER_MODELS_FILE):
        payload = json.loads(path.read_text(encoding="utf-8"))
        for key in ("models", "overrides", "curated"):
            for row in payload.get(key) or []:
                offending = banned & set(row)
                assert not offending, f"{path.name} {key} row {row.get('id') or row.get('apiModelId')}: {offending}"


def test_every_tag_in_the_registry_is_one_the_uis_can_draw() -> None:
    """A closed vocabulary, because an icon table cannot render a new string.

    The reader drops an unknown tag on the way in, so this asserts the data
    rather than the reader: a refresh that introduces a name nobody has drawn
    should fail here, where the fix is a mapping or an icon, not silently show
    one fewer icon.
    """
    import json

    from raven.providers.registry_data import CAPABILITIES, MODALITIES, MODELS_FILE, PROVIDER_MODELS_FILE

    for path in (MODELS_FILE, PROVIDER_MODELS_FILE):
        payload = json.loads(path.read_text(encoding="utf-8"))
        for key in ("models", "overrides", "curated"):
            for row in payload.get(key) or []:
                assert set(row.get("capabilities") or []) <= set(CAPABILITIES), row
                assert set(row.get("inputModalities") or []) <= set(MODALITIES), row
                assert set(row.get("outputModalities") or []) <= set(MODALITIES), row


def test_nothing_that_shapes_a_request_reads_the_registry() -> None:
    """The boundary as an import rule, which is the half a schema cannot state.

    A field can be display-only and still be read by the code that builds a
    request; that is how the previous snapshot's cost figures would have become
    routing input if anyone had reached for them. The modules listed here decide
    what goes on the wire, so a registry import appearing in one is the change
    this test exists to catch.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "raven" / "providers"
    request_path = (
        "binding.py",
        "capabilities.py",
        "endpoints.py",
        "factory.py",
        "litellm_provider.py",
        "prompt_cache.py",
        "protocol.py",
        "resolving_provider.py",
        "streaming.py",
        "truncation.py",
        "wire.py",
    )
    for name in request_path:
        source = (root / name).read_text(encoding="utf-8")
        assert "registry_data" not in source, f"{name} reads the display registry"


def test_a_model_in_the_snapshot_is_described_and_one_outside_it_still_renders() -> None:
    from raven.providers.catalog import describe

    known = describe("anthropic", "claude-sonnet-4-6")
    assert known.described
    assert known.label == "Claude Sonnet 4.6"
    assert known.ref == "anthropic/claude-sonnet-4-6"

    # A local deployment serves whatever the user put there; no catalogue can
    # know it, and the picker must still have something to show.
    unknown = describe("hosted_vllm", "my-finetune-v3")
    assert not unknown.described
    assert unknown.label == "my-finetune-v3"
    assert unknown.ref == "hosted-vllm/my-finetune-v3"


def test_a_stored_id_round_trips_through_describe() -> None:
    """Describing an already-qualified id must not re-qualify it."""
    from raven.providers.catalog import describe

    assert describe("anthropic", "anthropic/claude-sonnet-4-6").label == "Claude Sonnet 4.6"


def test_vendor_id_normalizes_provider_spelling_like_merge_key() -> None:
    """``_vendor_id``'s fallback branch used to compare ``head == provider``
    with ``head`` already normalized by ``split_model_id`` but ``provider``
    passed through as-is -- unlike ``wire.merge_key``, which normalizes both
    sides of the same comparison. A provider spelled with a hyphen against a
    model prefix spelled with an underscore diverged: the strip was skipped
    and the whole model string came back as if it named no vendor at all.
    """
    from raven.providers.catalog import _vendor_id
    from raven.providers.wire import merge_key

    provider, model = "nano-gpt", "nano_gpt/DeepSeek-V3"
    assert _vendor_id(provider, model) == "DeepSeek-V3"
    assert merge_key(provider, model) == "nano_gpt::deepseek-v3"


def test_what_the_user_states_about_a_model_beats_the_catalogue() -> None:
    """The user naming their own deployment beats a catalogue that never heard of it.

    Only presentation. The overlay also carried `context`/`max_output` once,
    justified as fixing token accounting -- nothing read them, and that
    accounting already has `agents.defaults.contextWindowTokens`.
    """
    from raven.config.schema import ModelOverlay
    from raven.providers.catalog import SOURCE_OVERLAY, describe

    unknown = describe(
        "hosted_vllm",
        "my-finetune-v3",
        overlay=ModelOverlay(label="Our finetune", description="tuned on support tickets"),
    )
    assert unknown.described
    assert unknown.source == SOURCE_OVERLAY
    assert unknown.label == "Our finetune"

    # Stating one fact must not blank the others the catalogue knows.
    partial = describe("anthropic", "claude-sonnet-4-6", overlay=ModelOverlay(label="Sonnet (ours)"))
    assert partial.label == "Sonnet (ours)"
    assert partial.description


def test_an_uncatalogued_model_takes_the_kind_its_family_agrees_on() -> None:
    """A model newer than the snapshot is still its family's model.

    The bundled catalogue describes gpt-image-1.5 and gpt-image-2; nothing
    describes 2.5 yet, and a name alone is not a rule. The family is: every row
    naming that family is an image model, so this one is too.
    """
    from raven.providers.catalog import describe
    from raven.providers.registry_data import kind_of

    row = describe("custom", "gpt-image-2.5")
    assert row.capabilities == ("image-generation",)
    assert kind_of(row.capabilities, row.output_modalities) == "image"

    # No family answer means no tag, rather than a guess.
    assert describe("custom", "zzz-unknown-1").capabilities == ()


def test_a_vendor_s_output_modalities_outrank_the_bundled_catalogue() -> None:
    """The vendor describes the deployment a request actually reaches.

    A catalogue row that says text for the same id is stale by comparison, and
    the capability derived from it goes too: the icon may not contradict the
    bucket.
    """
    from raven.providers.catalog import VendorFacts, describe
    from raven.providers.registry_data import kind_of

    row = describe("openai", "gpt-image-1.5", vendor=VendorFacts(output_modalities=("text",)))
    assert kind_of(row.capabilities, row.output_modalities) == "text"
    assert "image-generation" not in row.capabilities


def test_a_vendor_s_endpoint_type_speaks_for_an_uncatalogued_model() -> None:
    from raven.providers.catalog import VendorFacts, describe
    from raven.providers.registry_data import kind_of

    row = describe("custom", "our-image-model", vendor=VendorFacts(capabilities=("image-generation",)))
    assert kind_of(row.capabilities, row.output_modalities) == "image"


def test_outputs_the_user_states_beat_both_vendor_and_catalogue() -> None:
    from raven.config.schema import ModelOverlay
    from raven.providers.catalog import VendorFacts, describe
    from raven.providers.registry_data import kind_of

    row = describe(
        "openai",
        "gpt-image-1.5",
        vendor=VendorFacts(output_modalities=("image",)),
        overlay=ModelOverlay(output_modalities=["text"]),
    )
    assert kind_of(row.capabilities, row.output_modalities) == "text"
    assert "image-generation" not in row.capabilities


def test_a_vendor_s_outputs_outrank_bundled_embedding_and_rerank_tags() -> None:
    """A provider's own declaration is stronger evidence than a bundled tag.

    The tags exist because the catalogue publishes no flag for these models; a
    vendor that declares outputs is describing the deployment a request reaches,
    and the stale tag may not outvote it. The catalogue-only exception below is
    what keeps the bundled embedders in their bucket.
    """
    from raven.providers.catalog import VendorFacts, describe
    from raven.providers.registry_data import kind_of

    for model in ("text-embedding-3-small", "bge-reranker-v2-m3"):
        row = describe("custom", model, vendor=VendorFacts(output_modalities=("text",)))
        assert kind_of(row.capabilities, row.output_modalities) == "text"
        assert "embedding" not in row.capabilities
        assert "rerank" not in row.capabilities

    # The catalogue's own legacy outputs are not a vendor declaration: the tag
    # still decides for a row nothing else describes.
    catalogue = describe("custom", "text-embedding-3-small")
    assert kind_of(catalogue.capabilities, catalogue.output_modalities) == "embedding"


def test_a_vendor_s_vector_output_keeps_an_embedder_embedding() -> None:
    from raven.providers.catalog import VendorFacts, describe
    from raven.providers.registry_data import kind_of

    row = describe("custom", "text-embedding-3-small", vendor=VendorFacts(output_modalities=("vector",)))
    assert kind_of(row.capabilities, row.output_modalities) == "embedding"
    assert "embedding" in row.capabilities


def test_a_stated_reranker_keeps_its_kind_when_the_overlay_states_text() -> None:
    """A reranker's output is text; the capability is the kind statement.

    Every UI path states a reranker as rerank plus text outputs, so stripping
    the tag the same overlay stated filed the explicit choice as Text. A stated
    outputs-only overlay on an inferred embedder must still strip that tag.
    """
    from raven.config.schema import ModelOverlay
    from raven.providers.catalog import describe
    from raven.providers.registry_data import kind_of

    stated = describe(
        "hosted_vllm",
        "our-finetune",
        overlay=ModelOverlay(capabilities=["rerank"], output_modalities=["text"]),
    )
    assert stated.capabilities == ("rerank",)
    assert kind_of(stated.capabilities, stated.output_modalities) == "reranker"

    text_only = describe("custom", "text-embedding-3-small", overlay=ModelOverlay(output_modalities=["text"]))
    assert text_only.capabilities == ()
    assert kind_of(text_only.capabilities, text_only.output_modalities) == "text"


def test_an_endpoint_proved_embedding_survives_the_vendor_s_text_outputs() -> None:
    """The vendor's own endpoint proof is not a stale bundled tag.

    A model served from `/embeddings/models` is proved an embedder by the same
    vendor whose main list writes text outputs; the proof survives, so the
    add-model row and the label agree.
    """
    from raven.providers.catalog import VendorFacts, describe
    from raven.providers.registry_data import kind_of

    row = describe(
        "openrouter",
        "voyageai/voyage-code-4",
        vendor=VendorFacts(capabilities=("embedding",), output_modalities=("text",)),
    )
    assert row.capabilities == ("embedding",)
    assert kind_of(row.capabilities, row.output_modalities) == "embedding"


def test_an_overlay_written_bare_matches_the_qualified_id() -> None:
    """Overlays are matched by identity, so a pre-contract spelling still applies."""
    from raven.providers.wire import merge_key

    assert merge_key("anthropic", "claude-sonnet-4-6") == merge_key("anthropic", "anthropic/claude-sonnet-4-6")


# ---------------------------------------------------------------------------
# LiteLLM checks us, not the other way round
# ---------------------------------------------------------------------------

#: Providers whose ``env_key`` deliberately differs from LiteLLM's, with the
#: argument. Adding a name here is a claim, not a way to make a test pass.
_ENV_KEY_EXEMPT: dict[str, str] = {
    # A gateway speaking OpenAI's API: its key travels in OPENAI_API_KEY because
    # that is the variable the driver handling the request reads. LiteLLM names
    # the vendor's own variable, which nothing here sets.
    "volcengine": "OPENAI_API_KEY",
    # A local deployment takes an address, not a key. LiteLLM answers with the
    # address variable, which is a different field of ours.
    "ollama_chat": "OLLAMA_API_KEY",
}


def _litellm_env_keys(spec) -> list[str]:
    """The variables LiteLLM would look for, or [] when it has no answer.

    Asked with the environment emptied of credentials, because the answer is
    phrased as *missing* keys: on a machine that already exports the variable,
    LiteLLM reports nothing missing and this test would quietly skip the provider
    it was written to check. Coverage must not depend on whose laptop it runs on.
    """
    import os
    from unittest import mock

    from raven.providers.litellm_setup import import_litellm

    stripped = {k: v for k, v in os.environ.items() if not k.endswith(("_API_KEY", "_API_BASE", "_KEY"))}
    try:
        with mock.patch.dict(os.environ, stripped, clear=True):
            info = import_litellm().validate_environment(model=f"{spec.model_prefix or spec.name}/probe-model")
    except Exception:
        return []
    return list(info.get("missing_keys") or [])


@pytest.mark.parametrize("spec", [s for s in PROVIDERS if s.env_key], ids=lambda s: s.name)
def test_our_env_key_is_the_one_litellm_will_read(spec) -> None:
    """The registry was written by copying LiteLLM; this makes LiteLLM check it.

    A vendor renaming its variable is a silent break otherwise -- the key is set,
    the request goes out without it, and the error is about authentication rather
    than about a stale table. Where LiteLLM has no answer there is nothing to
    compare and the case is skipped rather than assumed correct.
    """
    expected = _litellm_env_keys(spec)
    if not expected:
        pytest.skip("LiteLLM does not name an environment variable for this provider")

    if spec.name in _ENV_KEY_EXEMPT:
        assert spec.env_key == _ENV_KEY_EXEMPT[spec.name], (
            f"{spec.name}: exempted with a stated value that no longer matches the registry"
        )
        return

    assert spec.env_key in expected, f"{spec.name}: we set {spec.env_key!r}, LiteLLM reads one of {expected}"


def test_a_json_configured_providers_env_key_matches_the_file_litellm_ships() -> None:
    """The check above skips these, so the same drift would pass unnoticed.

    LiteLLM serves its "openai_like" vendors from a bundled JSON table rather
    than from a driver, and ``validate_environment`` names no variable for them
    -- which is a gap in the evidence, not a licence to guess. The table itself
    is the answer, so read it: a vendor that renames its variable upstream fails
    here instead of failing as an authentication error at the first call.
    """
    import json
    from pathlib import Path

    from raven.providers.litellm_setup import import_litellm

    table = Path(import_litellm().__file__).parent / "llms" / "openai_like" / "providers.json"
    if not table.exists():
        pytest.skip("LiteLLM no longer ships an openai_like provider table")

    declared = json.loads(table.read_text(encoding="utf-8"))
    checked = 0
    for spec in PROVIDERS:
        entry = declared.get(spec.name)
        if not isinstance(entry, dict) or not entry.get("api_key_env"):
            continue
        if spec.model_prefix != spec.name:
            # Reached through another vendor's driver, so the variable LiteLLM
            # reads is that driver's and this row describes a route we do not
            # take. AiHubMix speaks OpenAI's API and its key rides
            # OPENAI_API_KEY; the vendor's own name here would set nothing.
            continue
        checked += 1
        assert spec.env_key == entry["api_key_env"], (
            f"{spec.name}: we set {spec.env_key!r}, LiteLLM's table names {entry['api_key_env']!r}"
        )
        if spec.default_api_base and entry.get("base_url"):
            assert spec.default_api_base == entry["base_url"], (
                f"{spec.name}: we probe {spec.default_api_base!r}, LiteLLM posts to {entry['base_url']!r}"
            )
    assert checked, "no registry provider is served from LiteLLM's openai_like table any more"


def test_the_env_key_exemption_list_has_no_stale_entries() -> None:
    """An exemption whose divergence has gone away is a claim nobody rechecked."""
    stale = []
    for name, declared in _ENV_KEY_EXEMPT.items():
        spec = find_by_name(name)
        expected = _litellm_env_keys(spec)
        if expected and declared in expected:
            stale.append(f"{name}: LiteLLM now names {declared!r} too -- drop the exemption")
    assert not stale, "\n".join(stale)


def test_the_qwen_vendor_is_shelved_under_the_cloud_that_runs_it() -> None:
    """The service is DashScope and the company is Alibaba Cloud.

    Every id and config section is written with the service name, so that is
    what the slug stays; what a person picks from a list is the company, which
    is how the rest of the industry labels this shelf. The address is the
    OpenAI-compatible endpoint, offered as a default rather than forced onto
    the wire -- LiteLLM's own driver already knows where a dashscope call goes,
    and a second answer is how a working route breaks.
    """
    from raven.providers.registry import find_by_name

    spec = find_by_name("dashscope")
    assert spec.name == "dashscope", "the slug is what stored ids and config keys are written with"
    assert spec.display_name == "Alibaba Cloud"
    assert spec.env_key == "DASHSCOPE_API_KEY"
    assert spec.default_api_base == "https://dashscope.aliyuncs.com/compatible-mode/v1/"
    assert spec.usable_default_api_base == "", "shown and probed, never sent as a per-call base"

    # A model id written before the rename still resolves to the same section.
    from raven.providers.registry import find_by_model

    assert find_by_model("dashscope/qwen-plus") is spec


def test_describe_carries_the_overlay_effort_levels() -> None:
    from raven.config.schema import ModelOverlay
    from raven.providers.catalog import describe

    row = describe("hosted_vllm", "mine", overlay=ModelOverlay(reasoning_efforts=["low", "high"]))
    assert row.reasoning_efforts == ("low", "high")


def test_describe_drops_an_overlay_word_outside_the_ladder() -> None:
    """The config file accepts any string; the label must state only words the
    build can send, or the picker and the model table disagree."""
    from raven.config.schema import ModelOverlay
    from raven.providers.catalog import describe

    mixed = describe("hosted_vllm", "mine", overlay=ModelOverlay(reasoning_efforts=["high", "Turbo"]))
    assert mixed.reasoning_efforts == ("high",)
    invalid = describe("hosted_vllm", "mine", overlay=ModelOverlay(reasoning_efforts=["High"]))
    assert invalid.reasoning_efforts == ()
