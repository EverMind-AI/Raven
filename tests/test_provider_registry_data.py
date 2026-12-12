"""The bundled registry's reader: what it folds together, and what it refuses to.

The data itself is asserted in ``test_provider_catalog.py`` (it is the same three
files those contract tests police). This file is about the resolution: a
provider's row over the canonical model, the curated layer over both, and the
shortlist that comes out the other end.
"""

from __future__ import annotations

import json

import pytest

from raven.providers import registry_data
from raven.providers.registry_data import (
    CAPABILITIES,
    MODALITIES,
    curated_for,
    inferred_tags,
    kind_of,
    provider_metadata,
    row_for,
)


def test_a_reseller_reads_the_vendors_row_without_carrying_a_copy() -> None:
    """One model, one description, however many gateways front it.

    The single-file snapshot stored each reseller's copy separately, so the same
    model could be described two ways depending on which column it was picked
    from. The canonical id is what makes them one row.
    """
    direct = row_for("anthropic", "claude-opus-5")
    gateway = row_for("openrouter", "anthropic/claude-opus-5")
    assert direct is not None and gateway is not None
    assert direct.model_id == gateway.model_id == "anthropic/claude-opus-5"
    assert direct.name == gateway.name
    assert direct.capabilities == gateway.capabilities


@pytest.mark.parametrize(("provider", "prefix"), [("minimax", "minimax"), ("minimax_cn_api", "minimax-cn-api")])
def test_minimax_m4_is_an_optional_direct_model(provider, prefix) -> None:
    from raven.providers import effort_levels, rates
    from raven.providers.common_models import common_models_for

    model = f"{prefix}/MiniMax-M4"
    assert common_models_for(provider)[:2] == [f"{prefix}/MiniMax-M3", model]
    assert effort_levels.levels_for(model, provider=provider) == ("low", "medium", "high", "xhigh", "max")
    assert rates.resolve_context_window(model, allow_fetch=False) == 1_000_000
    assert rates.declared_max_output_tokens(model, allow_fetch=False) == 262_144
    assert rates.token_rates(model) == pytest.approx((0.80e-6, 3.10e-6))


def test_minimax_m4_does_not_declare_minimal_through_per_level_flags() -> None:
    """The declared ladder wins today, but a reader of the per-level flags must
    not infer minimal from the absence of a flag either."""
    from raven.providers import effort_levels
    from raven.providers.litellm_setup import RAVEN_MODEL_ROWS

    row = RAVEN_MODEL_ROWS["minimax/MiniMax-M4"]
    assert row["supports_minimal_reasoning_effort"] is False
    assert "minimal" not in effort_levels._derive(row)


@pytest.mark.parametrize("provider", ["minimax", "minimax_cn_api"])
def test_the_minimax_api_key_shortlists_rank_m4_second_without_duplicates(provider) -> None:
    from raven.providers.registry_data import curated_for

    rows = curated_for(provider)
    assert [row.rank for row in rows] == list(range(1, len(rows) + 1))
    assert [row.api_model_id for row in rows[:2]] == ["MiniMax-M3", "MiniMax-M4"]


def test_a_curated_row_lends_tags_to_a_model_its_provider_never_listed() -> None:
    """A Copilot seat publishes no catalogue; the model it serves is still known.

    The row names three facts no upstream states: ``apiModelId`` is what the seat
    answers to, ``modelId`` is the canonical Anthropic id, and the tags are what a
    person knows about a release the bundled snapshot predates.
    """
    row = row_for("github_copilot", "claude-opus-5.5")
    assert row is not None
    assert row.model_id == "anthropic/claude-opus-5-5"
    assert "function-call" in row.capabilities
    assert row.owned_by == "anthropic"


def test_the_shortlist_keeps_the_spelling_its_metadata_is_filed_under() -> None:
    """Two providers declare their own underscored prefix, and it is load-bearing.

    ``github_copilot/gpt-5.6-luna`` resolves a context window from LiteLLM's table;
    the canonical ``github-copilot/gpt-5.6-luna`` resolves none, because that table is
    keyed by the underscored name. A shortlist that handed the picker the
    canonical spelling would silently drop the window off every row.
    """
    from raven.providers.common_models import common_models_for

    assert "github_copilot/gpt-6.1-terra" in common_models_for("github_copilot")
    assert "ollama_chat/llama3.1" in common_models_for("ollama_chat")
    # Everywhere else the derived spelling is the right one, prefix and all.
    assert common_models_for("openrouter")[0].startswith("openrouter/")
    assert "minimax-global/MiniMax-M3" in common_models_for("minimax_global")


@pytest.mark.parametrize(("provider", "prefix"), [("minimax", "minimax"), ("minimax_cn_api", "minimax-cn-api")])
def test_minimax_flash_is_offered_on_both_api_key_routes(provider: str, prefix: str) -> None:
    from raven.providers.common_models import common_models_for

    assert f"{prefix}/MiniMax-M3.1-Flash" in common_models_for(provider)


@pytest.mark.parametrize(
    ("provider", "picker_id", "cost"),
    [
        ("minimax", "minimax/MiniMax-M3.1-Flash", {"input": 0.15, "output": 0.6}),
        ("minimax_cn_api", "minimax-cn-api/MiniMax-M3.1-Flash", {"input": 0.1494, "output": 0.5976}),
    ],
)
def test_minimax_flash_curated_entry_resolves_its_window(
    provider: str, picker_id: str, cost: dict[str, float], monkeypatch: pytest.MonkeyPatch
) -> None:
    from raven.providers import rates
    from raven.providers.common_models import common_models_for

    row = next(row for row in curated_for(provider) if row.api_model_id == "MiniMax-M3.1-Flash")

    assert row.rank == 7
    assert row.max_output_tokens == 524_288
    assert row.cost == cost
    assert row.capabilities == ("function-call", "reasoning", "image-recognition")
    assert row.input_modalities == ("text", "image")
    assert picker_id in common_models_for(provider)

    monkeypatch.setattr(
        rates,
        "_OPENROUTER_CACHE",
        {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}},
        raising=False,
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)
    # The gateway row above is the control: it says 1,048,576 (1 MiB), where
    # MiniMax's global and CN guides both state 1,000,000 for its own route.
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None, raising=False)

    assert rates.resolve_context_window(picker_id, allow_fetch=False) == 1_000_000


@pytest.mark.parametrize(
    ("provider", "picker_id"),
    [("minimax", "minimax/MiniMax-M3.1-Flash"), ("minimax_cn_api", "minimax-cn-api/MiniMax-M3.1-Flash")],
)
def test_minimax_flash_declares_five_reasoning_effort_levels(provider: str, picker_id: str) -> None:
    """MiniMax documents low/medium/high/xhigh/max for Flash, and defaults to
    max. A picker that offers the model without them hides every effort choice.

    The picker id is the stored one, so the global and CN routes are asked the
    way the turn and the model picker ask: MiniMax's own spelling, not a
    pre-mapped metadata id.
    """
    from raven.providers import effort_levels

    expected = ("low", "medium", "high", "xhigh", "max")

    assert effort_levels.levels_for(picker_id) == expected
    assert effort_levels.levels_for(picker_id, provider=provider) == expected


def test_minimax_flash_does_not_declare_minimal_through_per_level_flags() -> None:
    """The fallback row states its own ladder, and a reader of the per-level
    flags must not infer minimal from the absence of a flag either.

    The ladder is asserted on the row rather than through ``levels_for``: the
    installed LiteLLM row answers that lookup while it is present, so deleting
    this row's list would otherwise pass on somebody else's declaration."""
    from raven.providers import effort_levels
    from raven.providers.litellm_setup import RAVEN_MODEL_ROWS

    row = RAVEN_MODEL_ROWS["minimax/MiniMax-M3.1-Flash"]
    assert row["reasoning_effort_levels"] == ["low", "medium", "high", "xhigh", "max"]
    assert row["supports_minimal_reasoning_effort"] is False
    assert "minimal" not in effort_levels._derive(row)


@pytest.mark.parametrize("provider", ["minimax", "minimax_cn_api"])
def test_minimax_shortlist_ranks_are_unique(provider: str) -> None:
    ranks = [row.rank for row in curated_for(provider)]

    assert ranks
    assert all(rank is not None for rank in ranks)
    assert len(ranks) == len(set(ranks))


def test_the_shortlist_comes_back_in_the_order_it_was_ranked() -> None:
    """The file is sorted for a stable diff; the shortlist is not sorted at all.

    Rank is the curation -- the first model in a provider's list is the one it
    recommends -- so a reader that took file order would quietly reorder every
    picker on the next refresh.
    """
    rows = curated_for("anthropic")
    assert [row.rank for row in rows] == sorted(row.rank for row in rows if row.rank is not None)
    assert rows[0].api_model_id == "claude-opus-5-5"


def test_every_provider_spec_default_model_is_in_its_own_shortlist() -> None:
    """A default nobody offers is a default the picker cannot show as chosen."""
    from raven.providers.common_models import common_models_for
    from raven.providers.registry import PROVIDERS

    for spec in PROVIDERS:
        shortlist = common_models_for(spec.name)
        if spec.default_model and shortlist:
            assert spec.default_model in shortlist, spec.name


def test_every_provider_key_in_the_data_is_spelled_the_way_a_lookup_asks_for_it() -> None:
    """No shipped key may differ from its own normalised form.

    Every reader reaches this data through `canonical_provider_name`, which
    underscores, so a hyphen in a key is a row nothing can ever find. 593
    nano-gpt rows shipped that way -- a quarter of the file, all of them priced
    -- and nothing caught it, because the provider tests iterate `ProviderSpec`
    slugs, which by construction contain no hyphen.

    Asserted against the files rather than the loaded index so it holds whatever
    the reader does with the keys afterwards.
    """
    from raven.providers.registry import normalize_provider_name

    offenders: list[str] = []
    root = registry_data.DATA

    doc = json.loads((root / "provider-models.json").read_text(encoding="utf-8"))
    for array in ("overrides", "curated"):
        for row in doc.get(array) or []:
            key = row.get("providerId") or ""
            if key and normalize_provider_name(key) != key:
                offenders.append(f"provider-models.json:{array}:{key}")

    doc = json.loads((root / "providers.json").read_text(encoding="utf-8"))
    for row in doc.get("providers") or []:
        key = row.get("id") or ""
        if key and normalize_provider_name(key) != key:
            offenders.append(f"providers.json:{key}")

    doc = json.loads((root / "models.json").read_text(encoding="utf-8"))
    for row in doc.get("models") or []:
        key = row.get("providerId") or ""
        if key and normalize_provider_name(key) != key:
            offenders.append(f"models.json:{key}")

    assert not offenders, f"keys no lookup can produce: {sorted(set(offenders))[:10]}"


def test_a_shown_address_reaches_the_pane_and_nothing_else() -> None:
    """The pane shows each vendor's address so the field it offers is not blank.
    That is display data and must stay display data.

    `default_api_base` is not the place for it: the catalogue probe pings that
    one, `env_extras` interpolates it, and with `passes_default_api_base` the
    router sends to it. Putting these six there sent Gemini's probe to
    /v1/models instead of the /v1beta/models its catalogue shape asks for, and
    started probing three vendors that publish no catalogue at all.
    """
    from raven.providers.registry import find_by_name

    shown = {
        "openai": "https://api.openai.com/v1",
        "anthropic": "https://api.anthropic.com",
        "gemini": "https://generativelanguage.googleapis.com",
        "deepseek": "https://api.deepseek.com",
        "zai": "https://api.z.ai/api/paas/v4",
        "groq": "https://api.groq.com/openai/v1",
    }
    for slug, address in shown.items():
        spec = find_by_name(slug)
        assert spec.display_api_base == address, slug
        assert spec.default_api_base == "", f"{slug} would now be probed and interpolated at that address"
        assert spec.usable_default_api_base == "", f"{slug} would now send its own base to the router"


def test_only_the_address_a_spec_shows_in_place_of_a_default_is_display_only() -> None:
    """A section holding the shown address holds no address of its own, which is
    what lets a write and a migration drop it. That holds only where the shown
    address stands in for a default the spec does not state: a stated default is
    the real answer, one the router may send to, so a spec carrying both keeps
    the address. No spec in the registry does today, which is why this is
    asserted on specs built here. Nor is anything but a string the address: both
    callers hand it values read from JSON."""
    from raven.providers.registry import ProviderSpec

    shown = ProviderSpec(name="v", keywords=(), env_key="", shown_api_base="https://api.v.test")
    stated = ProviderSpec(
        name="w", keywords=(), env_key="", default_api_base="https://api.w.test", shown_api_base="https://api.w.test"
    )

    assert shown.is_display_only("https://api.v.test/")
    assert not shown.is_display_only("https://api.v.test/v1")
    assert not shown.is_display_only(None)
    assert not shown.is_display_only(123)
    assert not stated.is_display_only("https://api.w.test")


def test_a_hyphenated_vendor_still_reaches_its_rows() -> None:
    """The case that went wrong, named. nano-gpt is the one vendor in the file
    whose upstream name carries a hyphen, and it is reachable only because the
    key is written underscored."""
    from raven.providers.registry import canonical_provider_name

    assert registry_data.catalogue_for(canonical_provider_name("nano-gpt"))
    assert registry_data.provider_metadata(canonical_provider_name("nano-gpt")).get("name")


def test_an_unknown_tag_is_dropped_rather_than_handed_to_a_surface() -> None:
    """A vocabulary the UIs cannot draw is filtered at the door.

    The alternative is a name reaching an icon table that has no entry for it,
    which renders as a gap the reader reads as "no capability" -- a wrong fact
    rather than a missing one.
    """
    row = registry_data._row(
        "acme",
        "m",
        "acme/m",
        {"capabilities": ["function-call", "telepathy"], "inputModalities": ["text", "smell"]},
        None,
    )
    assert row.capabilities == ("function-call",)
    assert row.input_modalities == ("text",)


def test_tags_come_back_in_the_vocabularys_order_not_the_files() -> None:
    """Two models with the same tags must draw the same icon row.

    Ordered by the file, a refresh that re-sorted one row's array would reshuffle
    its icons against an identical neighbour's, which reads as a difference.
    """
    row = registry_data._row(
        "acme",
        "m",
        "acme/m",
        {"capabilities": ["file-input", "reasoning", "function-call"]},
        None,
    )
    assert row.capabilities == ("function-call", "reasoning", "file-input")


def test_a_price_is_flattened_to_the_shape_its_callers_already_read() -> None:
    from raven.providers.catalog import model_cost

    cost = model_cost("anthropic/claude-opus-5")
    assert cost and cost["input"] > 0 and cost["output"] > 0


def test_a_damaged_file_costs_labels_and_not_startup(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The failure mode that matters: a bad install must still run.

    Every loader folds a read error into an empty answer, so the picker falls
    back to ids. Raising here would take down the gateway over a data file that
    only decides how a list reads.
    """
    broken = tmp_path / "models.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(registry_data, "MODELS_FILE", broken)
    monkeypatch.setattr(registry_data, "PROVIDER_MODELS_FILE", tmp_path / "absent.json")
    registry_data.reset_cache()
    try:
        assert row_for("anthropic", "claude-opus-5") is None
        assert curated_for("anthropic") == ()
    finally:
        registry_data.reset_cache()


def test_the_provider_row_carries_links_and_no_way_to_reach_the_endpoint() -> None:
    """``ProviderSpec`` owns addressing; this file owns what a person clicks.

    A base URL here would be a second answer to "where do requests go", which is
    the one question a display file must never be able to answer.
    """
    row = provider_metadata("anthropic")
    assert row["name"]
    assert row["metadata"]["website"]["docs"]
    assert not {"api", "apiBase", "baseUrl", "env"} & set(row)


def test_the_vocabularies_the_reader_enforces_match_the_generator() -> None:
    """One list, two files. A generator that learns a tag the reader drops emits
    data no surface can draw, and the mismatch is invisible in both files."""
    import ast
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "refresh_provider_registry.py"
    tree = ast.parse(script.read_text(encoding="utf-8"))
    literals = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in {"CAPABILITIES", "KEPT_MODALITIES"}
    }
    assert set(literals["CAPABILITIES"]) == set(CAPABILITIES)
    assert set(literals["KEPT_MODALITIES"]) <= set(MODALITIES)


def test_regenerating_would_not_rewrite_the_curated_layer() -> None:
    """The array a person maintains is copied through, not derived.

    Folded into the generated rows, the first refresh reads its own deltas back
    as hand-written ones and no upstream correction can reach them again -- which
    is exactly what the first attempt at this did.
    """
    from raven.providers.registry_data import PROVIDER_MODELS_FILE

    payload = json.loads(PROVIDER_MODELS_FILE.read_text(encoding="utf-8"))
    assert payload["curated"], "the shortlist is the curated layer; an empty one is a lost file"
    _assert_curated_rows_narrow_what_upstream_states(payload)


def _assert_curated_rows_narrow_what_upstream_states(payload: dict) -> None:
    """A curated row may narrow the display tags its upstream states.

    A field the upstream row leaves empty is a hole, not a claim that the model
    has no tags there: the generator writes ``capabilities: []`` for a catalogue
    entry that publishes none, and a curated row naming that model fills it in.
    Only a stated set is authoritative, and only then must the curated one stay
    inside it.
    """
    generated = {(row["providerId"], row["apiModelId"]): row for row in payload["overrides"]}
    models = registry_data._models()
    for row in payload["curated"]:
        assert "rank" in row or "modelId" in row, row
        generated_row = generated.get((row["providerId"], row["apiModelId"]))
        if generated_row is None:
            continue
        base = {**models.get(generated_row.get("modelId"), {}), **generated_row}
        for field in {"capabilities", "inputModalities", "outputModalities"} & set(row):
            stated = base.get(field) or ()
            if not stated:
                continue
            assert set(row[field]) <= set(stated), row


def test_a_curated_row_may_fill_a_tag_a_sparse_upstream_never_stated(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """KOLORS arrives through a reseller that publishes only its price.

    The curated row still supplies the name, output modality and image
    generation, so the resolved model reads exactly as it does without the
    sparse record. Rejecting that as an invented capability rejected data that
    changes nothing.
    """
    from raven.providers.registry_data import PROVIDER_MODELS_FILE

    payload = json.loads(PROVIDER_MODELS_FILE.read_text(encoding="utf-8"))
    payload["overrides"].append({"providerId": "siliconflow", "apiModelId": "Kwai-Kolors/Kolors", "capabilities": []})
    scratch = tmp_path / "provider-models.json"
    scratch.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(registry_data, "PROVIDER_MODELS_FILE", scratch)
    registry_data.reset_cache()
    try:
        resolved = row_for("siliconflow", "Kwai-Kolors/Kolors")
        assert resolved is not None
        assert "image-generation" in resolved.capabilities
        assert resolved.output_modalities == ("image",)
        _assert_curated_rows_narrow_what_upstream_states(payload)
    finally:
        registry_data.reset_cache()


def test_a_curated_row_may_not_add_a_tag_its_upstream_contradicts() -> None:
    """The other side of the same rule: a stated set is a claim, not a hole."""
    from raven.providers.registry_data import PROVIDER_MODELS_FILE

    payload = json.loads(PROVIDER_MODELS_FILE.read_text(encoding="utf-8"))
    payload["overrides"].append(
        {
            "providerId": "siliconflow",
            "apiModelId": "Kwai-Kolors/Kolors",
            "capabilities": ["function-call"],
        }
    )
    with pytest.raises(AssertionError):
        _assert_curated_rows_narrow_what_upstream_states(payload)


def test_an_embedding_model_is_recognised_from_its_name_when_nothing_publishes_it() -> None:
    """The one class of model no catalogue marks.

    models.dev carries no flag for either kind: BGE M3 arrives with
    ``modalities.output = ["text"]`` and ``tool_call = false``, which is
    indistinguishable from a small chat model. So a gateway's whole embedding
    shelf reached the surfaces untagged and filed under Text -- and curation
    cannot cover it, because a live fetch returns names nobody wrote down.
    """
    from raven.providers.registry_data import inferred_tags

    assert inferred_tags("BAAI/bge-m3") == ("embedding",)
    assert inferred_tags("Qwen/Qwen3-Embedding-8B") == ("embedding",)
    assert inferred_tags("text-embedding-3-large") == ("embedding",)
    assert inferred_tags("netease-youdao/bce-embedding-base_v1") == ("embedding",)
    # Rerankers are named after the embedding family they rerank for, so the
    # other order would file every one of them as an embedder.
    assert inferred_tags("BAAI/bge-reranker-v2-m3") == ("rerank",)
    assert inferred_tags("gte-rerank-v2") == ("rerank",)
    # And nothing else is touched.
    assert inferred_tags("anthropic/claude-opus-5") == ()
    assert inferred_tags("deepseek-v4-pro") == ()


def test_no_chat_model_in_the_bundled_catalogue_is_mistaken_for_an_embedder() -> None:
    """The name rule, measured against every model Raven ships rather than
    against the examples it was written from.

    A guess is only worth making if it is this narrow: anything it marks must
    really be an embedder or a reranker, because the icon it draws is a claim.
    """
    from raven.providers.registry_data import _models, inferred_tags

    marked = {mid: inferred_tags(mid) for mid in _models() if inferred_tags(mid)}
    assert marked, "the corpus has embedding models; the rule matching none of them is the other failure"
    for mid in marked:
        bare = mid.rsplit("/", 1)[-1].lower()
        assert any(hint in bare for hint in ("embed", "rerank", "bge", "gte", "e5", "m3e", "text2vec", "uae")), mid


def test_a_catalogued_capability_is_never_argued_with_by_a_guess() -> None:
    """Added where the catalogue is silent, never substituted for what it says.

    A multimodal embedder really does read images: ``cohere-embed-v4`` has to
    keep ``image-recognition`` and gain ``embedding``, not trade one for the
    other.
    """
    from raven.providers.catalog import describe

    row = describe("azure_openai", "cohere-embed-v-4-0")
    assert "embedding" in row.capabilities
    assert "image-recognition" in row.capabilities

    # A model the catalogue describes fully is left exactly as it is.
    opus = describe("anthropic", "claude-opus-5")
    assert "embedding" not in opus.capabilities
    assert "function-call" in opus.capabilities


def test_a_model_no_catalogue_carries_still_lands_in_the_right_bucket() -> None:
    """The case that started this: a live fetch from a gateway.

    SiliconFlow serves hundreds of these under ids the bundled files have never
    seen, so the row comes back with no label and no tags -- and an untagged
    embedder sits in the Text filter, which is where they were.
    """
    from raven.providers.catalog import describe
    from raven.providers.registry_data import kind_of, row_for

    assert row_for("siliconflow", "BAAI/bge-m3") is None, "the premise: the registry does not carry it"
    row = describe("siliconflow", "BAAI/bge-m3")
    assert row.capabilities == ("embedding",)
    assert kind_of(row.capabilities, row.output_modalities) == "embedding"


def test_a_model_its_provider_does_not_list_is_still_known_from_elsewhere() -> None:
    """Upstream files models per provider, and its coverage is uneven.

    SiliconFlow gets twelve rows and none of them are the image models it
    actually serves -- while the same models are described in full under
    another provider. Keyed by name, a model the registry knows anywhere is a
    model it knows everywhere, which is the difference between an Image filter
    with four models in it and one with none.
    """
    from raven.providers.catalog import describe
    from raven.providers.registry_data import kind_of, row_for

    assert row_for("siliconflow", "Qwen/Qwen-Image") is None, "the premise: not in this provider's own rows"
    row = describe("siliconflow", "Qwen/Qwen-Image")
    assert row.label == "Qwen Image"
    assert "image-generation" in row.capabilities
    assert kind_of(row.capabilities, row.output_modalities) == "image"


def test_a_borrowed_row_lends_its_description_and_never_its_price() -> None:
    """The price on another provider's row is that provider's price.

    Everything else about a model is the same wherever it is served, which is
    what makes the borrow safe; what it costs is the one fact that is not.
    """
    from raven.providers.catalog import describe, model_cost

    assert describe("siliconflow", "black-forest-labs/FLUX.1-dev").capabilities == ("image-generation",)
    assert model_cost("siliconflow/black-forest-labs/FLUX.1-dev") is None


def test_a_name_two_providers_disagree_about_borrows_nothing() -> None:
    """Seven names in the catalogue are filed under two different kinds -- one
    reseller lists GPT-5.1 as answering with images. Filing a chat model under
    Image is a worse answer than filing it under nothing, so a name whose rows
    disagree is left alone."""
    import json
    import re

    from raven.providers.registry_data import MODELS_FILE, kind_of, row_by_name

    rows = json.loads(MODELS_FILE.read_text(encoding="utf-8"))["models"]
    groups: dict[str, set[str]] = {}
    for row in rows:
        key = re.sub(r"[^a-z0-9]", "", row["id"].rsplit("/", 1)[-1].lower())
        groups.setdefault(key, set()).add(kind_of(row.get("capabilities") or [], row.get("outputModalities") or []))
    contested = [key for key, kinds in groups.items() if len(kinds) > 1]
    assert contested, "the guard is only worth having while the catalogue still disagrees somewhere"
    for key in contested:
        assert row_by_name(key) is None, key


def test_the_curated_layer_answers_for_a_model_no_catalogue_carries() -> None:
    """The escape hatch, on the model that needed it.

    Kolors is served by several gateways and described by none of them; a
    curated row is the one place to say so. Written against a provider, it
    reaches every provider through the name index -- and it survives a refresh,
    which is the whole point of keeping the hand layer in its own array.
    """
    from raven.providers.catalog import describe

    for slug in ("siliconflow", "openrouter"):
        row = describe(slug, "Kwai-Kolors/Kolors")
        assert row.label == "Kolors"
        assert row.capabilities == ("image-generation",)


def test_a_model_tagged_from_its_endpoint_reaches_the_same_bucket_as_a_catalogued_one() -> None:
    """The two spellings of one fact have to agree.

    The generator derives ``image-generation`` from ``outputModalities``, so a
    catalogued model states both -- but a model tagged from the endpoint it was
    served at has only the capability. Reading just the modality put 35 of
    OpenRouter's 50 image models in the Text bucket.
    """
    from raven.providers.registry_data import kind_of

    assert kind_of(["image-generation"], []) == "image"
    assert kind_of([], ["image"]) == "image"
    assert kind_of(["audio-generation"], []) == "audio"
    assert kind_of(["video-generation"], []) == "video"
    # Reading pictures is still something a text model does.
    assert kind_of(["image-recognition"], ["text"]) == "text"


# The same nine rows, with the same kinds, sit in ui-web/src/features/model/types.test.ts:
# the page copies inferred_tags' two patterns for a typed id's chip, and this
# table is what keeps the copy honest.
NAME_GUESSES = [
    ("openai/text-embedding-3-small", "embedding"),
    ("BAAI/bge-reranker-v2-m3", "reranker"),
    ("my-team/bge-reranker-custom", "reranker"),
    ("jina-embeddings-v3", "embedding"),
    ("bge-m3", "embedding"),
    ("gte-large", "embedding"),
    ("rerank-co/gpt-4", "text"),
    ("google/gemini-2.5-flash-image", "text"),
    ("deepseek-v4-pro", "text"),
]


@pytest.mark.parametrize(("model_id", "kind"), NAME_GUESSES)
def test_kind_of_a_name_alone(model_id: str, kind: str) -> None:
    assert kind_of(inferred_tags(model_id), ()) == kind


def test_kind_follows_output_modalities_before_a_capability() -> None:
    """What a model writes is the fact; a capability is derived from it.

    The generator derives ``image-generation`` from ``outputModalities``, so
    bundled rows agree. When a stronger source overrides the outputs -- a
    vendor's own model list, or the user -- the stale derivation must not
    outvote them.
    """
    from raven.providers.registry_data import kind_of

    assert kind_of(["image-generation"], ["text"]) == "text"
    assert kind_of(["audio-generation"], ["text"]) == "text"
    assert kind_of([], ["vector"]) == "embedding"
    assert kind_of([], ["text", "image"]) == "image"
    assert kind_of(["image-generation"], ["image"]) == "image"


def test_embedding_and_rerank_tags_still_decide_before_outputs() -> None:
    """The bundled catalogue writes ``("text",)`` for all 24 embedding and
    rerank rows; their tag is the only thing that says what they are, and letting
    outputs decide would file every one of them as text."""
    from raven.providers.registry_data import kind_of

    assert kind_of(["embedding"], ["text"]) == "embedding"
    assert kind_of(["rerank"], ["text"]) == "reranker"


def test_a_kind_tag_decides_before_the_outputs_it_can_live_with() -> None:
    """A reranker writes text, and that text cannot contradict it.

    The stated-tags path used to answer from outputs alone, which filed every
    explicitly chosen reranker as text. A kind tag is the statement; the output
    vocabulary has no word for a ranking. Stale tags are stripped by the caller
    before this function sees them, which is what keeps a Text choice on an
    inferred embedder working.
    """
    from raven.providers.registry_data import kind_of

    assert kind_of(["rerank"], ["text"]) == "reranker"
    assert kind_of(["embedding"], ["text"]) == "embedding"
    assert kind_of(["function-call"], ["image"]) == "image"


def test_an_uncatalogued_version_inherits_its_family_s_kind() -> None:
    """The snapshot describes the family, not a release newer than itself.

    ``gpt-image-2.5`` arrived after the bundled files; every row naming its
    family is an image model and nothing else, so the family answers for it.
    No family name appears in the rule -- the catalogue supplies the tokens.
    """
    from raven.providers.registry_data import family_tags

    assert family_tags("gpt-image-2.5") == ("image-generation",)
    assert family_tags("gpt-image-2.5-flare") == ("image-generation",)
    assert family_tags("gpt-images-2.5") == ()
    assert family_tags("gpt-4o") == ()


def test_a_mixed_family_answers_nothing() -> None:
    """A prefix covering chat, image and audio models is not a fact to inherit;
    answering with the majority would file chat models under Image."""
    from raven.providers.registry_data import family_tags

    assert family_tags("gpt-9-nova") == ()


def test_no_name_in_the_catalogue_is_filed_as_an_image_by_the_family_fallback() -> None:
    """Leave-one-out over the catalogue's own names.

    Each name is removed from the family table and the rest of its family is
    asked. A non-image name must never come back Image: the fallback may miss a
    model, but a wrong bucket is the failure this rule exists to avoid.
    """
    import collections

    from raven.providers.registry_data import _family_tokens, _index, kind_of

    names: dict[str, set[str]] = collections.defaultdict(set)
    for row in _index().values():
        name = row.model_id or row.api_model_id
        if not name:
            continue
        bare = name.rsplit("/", 1)[-1].lower()
        names[bare].add(kind_of(row.capabilities, row.output_modalities))

    families: dict[tuple[str, ...], collections.Counter] = collections.defaultdict(collections.Counter)
    for name, kinds in names.items():
        for kind in kinds:
            families[_family_tokens(name)][kind] += 1

    def infer(name: str) -> str | None:
        tokens = _family_tokens(name)
        for size in range(len(tokens), 0, -1):
            answer = families.get(tokens[:size])
            if not answer:
                continue
            # The excluded name contributes only to its own full tuple. Taking
            # its kind off a shorter prefix removes somebody else's vote and
            # can leave a false unanimous answer behind.
            rest = answer
            if size == len(tokens):
                rest = answer - collections.Counter({kind: 1 for kind in names[name]})
            if not rest:
                continue
            return next(iter(rest)) if len(rest) == 1 else None
        return None

    false_image = []
    hits = 0
    for name, kinds in names.items():
        if len(kinds) != 1:
            continue
        answer = infer(name)
        if kinds == {"image"}:
            hits += bool(answer == "image")
        elif answer == "image":
            false_image.append(name)
    assert hits, "the fallback recovered no image name at all; the corpus or the tokens moved"
    assert not false_image, f"the family fallback filed a non-image name as image: {false_image[:10]}"
