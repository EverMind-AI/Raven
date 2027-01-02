"""Tests for raven.providers.rates -- what a model costs and how much it holds.

Split out of ``test_token_wise_pricing.py`` when the resolution ladder moved into
``raven.providers``: these exercise where a number comes from, while the cost
arithmetic on top of it stays with the module that does the arithmetic.
"""

from __future__ import annotations

import importlib.machinery
import json
import os
import sys
import time
import types

import httpx
import pytest

from raven.providers import model_catalog_cache, rates
from raven.providers.base import send_max_tokens
from raven.providers.litellm_setup import import_litellm
from raven.providers.rates import (
    _FALLBACK_RATES,
    resolve_context_window,
    token_rates,
)

# Imported here, at collection, and not left to whichever test asks for it first:
# `_patch_openrouter` replaces `httpx.Client` process-wide, and LiteLLM builds
# clients on the way up. A first import under that patch leaves the module
# half-initialised, and every later `import litellm` -- including the ones inside
# these tests -- gets back the broken one with a circular-import AttributeError.
import_litellm()

# The real fetch, captured before conftest's autouse guard stubs it to {}.
_REAL_FETCH = rates._fetch_openrouter_models

# The real Ollama driver call, captured for the same reason: the suite's autouse
# guard replaces it with an offline stub, and ``litellm.utils`` reads the class
# at call time, so a test that wants the request path has to put it back.
from litellm.llms.ollama.common_utils import OllamaModelInfo as _OllamaModelInfo

_REAL_OLLAMA_INFO = _OllamaModelInfo.get_model_info
_REAL_OLLAMA_LOOKUP_INFO = getattr(_OllamaModelInfo, "look_up_model_info", None)


@pytest.fixture(autouse=True)
def _reset_catalog_state():
    rates.reset_openrouter_cache()
    yield
    rates.reset_openrouter_cache()


@pytest.fixture
def minimax_row(monkeypatch):
    """Pin the one row the assertions below need and the offline table lacks.

    LiteLLM's bundled table carries no `minimax/MiniMax-M3` -- only the
    bedrock-prefixed MiniMax models -- so the figure these two read was coming
    from the table LiteLLM fetches remotely. Pinned here, what they exercise is
    the resolution ladder rather than what MiniMax published this morning.
    `minimax/` and not `minimax-global/`: `_candidates` maps the plan-billed
    prefix onto the direct one before the table is consulted.
    """
    litellm = import_litellm()
    monkeypatch.setattr(
        litellm, "model_cost", {**litellm.model_cost, "minimax/MiniMax-M3": {"max_input_tokens": 1_000_000}}
    )


def _patch_openrouter(monkeypatch, handler):
    """Route the real OpenRouter fetch through a MockTransport.

    Restores the real ``_fetch_openrouter_models`` (conftest stubs it to {} so no
    test hits the network by default), then mocks the httpx transport. Returns a
    counter dict whose ``["calls"]`` tracks network hits.
    """
    counter = {"calls": 0}

    def counting_handler(request):
        counter["calls"] += 1
        return handler(request)

    transport = httpx.MockTransport(counting_handler)
    real_client = httpx.Client

    def client_factory(*args, **kwargs):
        kwargs.setdefault("transport", transport)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(rates, "_fetch_openrouter_models", _REAL_FETCH)
    monkeypatch.setattr(rates.httpx, "Client", client_factory)
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0)
    return counter


def _models_response(models):
    return httpx.Response(200, content=json.dumps({"data": models}))


def _rate_cost(model, input_tokens, output_tokens):
    """Rates applied to token counts, so a tier can be asserted as a figure."""
    pair = token_rates(model, input_tokens, output_tokens)
    return None if pair is None else input_tokens * pair[0] + output_tokens * pair[1]


_DEEPSEEK_MODELS = [
    {
        "id": "deepseek/deepseek-v4-pro",
        "context_length": 163840,
        "pricing": {"prompt": "0.0000005", "completion": "0.0000015"},
    }
]


# --- The tier LiteLLM answers (see `rates.token_rates` for the order) ---


def test_the_suite_reads_litellms_table_offline():
    """The table has to be a fixed input, not whatever a vendor published today.

    LiteLLM fetches it at import unless this is set, and setting it after the
    import is too late, so the value is published from `conftest` before any test
    module loads. Asserted rather than assumed: without it a row appearing
    upstream answers a lookup the tests below arrange to miss, and they fail on
    numbers no commit here touched.
    """
    assert os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True"


def test_a_litellm_mapped_model_is_priced_without_touching_the_network(monkeypatch):
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert token_rates("anthropic/claude-sonnet-4-5", 1000, 500) is not None
    assert counter["calls"] == 0


def test_a_model_no_tier_knows_has_no_rates():
    assert token_rates("nonexistent-vendor/imaginary-model-9000", 100, 100) is None


# --- The tier the bundled snapshot answers, keyed by provider ---


def test_a_vendor_litellm_does_not_price_is_answered_by_its_own_published_rate(monkeypatch):
    """The tier that exists so a direct route is not priced off a gateway's table.

    ``zai/glm-5.2`` was reported at OpenRouter's figure because the live catalogue
    happened to carry a model of that name. The snapshot is keyed by provider, so
    Z.ai's own published price is the one that answers.
    """
    from raven.providers.catalog import model_cost

    published = model_cost("zai/glm-5.2")
    if not published:
        pytest.skip("the snapshot no longer carries this model")

    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))
    pair = rates._try_snapshot_rates("zai/glm-5.2")

    assert pair == (published["input"] / 1e6, published["output"] / 1e6)
    assert counter["calls"] == 0, "the vendor's own row needs no live catalogue"


def test_the_snapshot_tier_is_silent_about_a_model_it_does_not_carry():
    assert rates._try_snapshot_rates("nonexistent-vendor/imaginary-model-9000") is None


# --- The tier OpenRouter's live catalogue answers, for ids naming it ---


def test_an_openrouter_model_litellm_lags_on_is_priced_live(monkeypatch):
    _patch_litellm_blind(monkeypatch)
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    cost = _rate_cost("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert cost == pytest.approx(1000 * 0.0000005 + 500 * 0.0000015, rel=1e-9)


def test_a_bare_id_under_openrouter_resolves_to_the_same_row(monkeypatch):
    """Within OpenRouter's own namespace a bare id names the model the full one
    does, so the alias stays. What was removed is asking this table at all about a
    request that does not go to OpenRouter."""
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert _rate_cost("openrouter/deepseek-v4-pro", 1000, 0) == pytest.approx(1000 * 0.0000005, rel=1e-9)


def test_an_openrouter_model_absent_from_the_table_has_no_rates(monkeypatch):
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert token_rates("openrouter/some/model-not-listed", 1000, 500) is None


def test_a_network_failure_falls_through_to_the_bundled_copy(monkeypatch):
    """Offline, the ladder keeps going rather than inventing a number.

    The live tier degrades to nothing and the bundled snapshot answers, which is
    the whole reason a copy ships: a figure from the last refresh beats no figure
    at all for a total nobody can act on. Nothing is fabricated -- a model absent
    from every tier is still None.
    """
    from raven.providers.catalog import model_cost

    _patch_litellm_blind(monkeypatch)

    def boom(req):
        raise httpx.ConnectError("offline")

    _patch_openrouter(monkeypatch, boom)

    published = model_cost("openrouter/deepseek/deepseek-v4-pro")
    if published:
        assert token_rates("openrouter/deepseek/deepseek-v4-pro", 1000, 500) == (
            published["input"] / 1e6,
            published["output"] / 1e6,
        )
    assert token_rates("openrouter/nobody/has-heard-of-this", 1000, 500) is None


def test_the_gateway_price_is_the_one_charged(monkeypatch):
    """Who sends the request is also who bills for it.

    LiteLLM 1.108 dropped its ``openrouter/`` rows, so the gateway's own
    catalogue is the only price source for an ``openrouter/`` id: tier 1
    misses, and the numbers the catalogue reports are the ones charged.
    """
    assert rates._try_litellm_rates("openrouter/openai/gpt-4.1", 1000, 500) is None

    gateway_prompt, gateway_completion = 4e-6, 1.2e-5
    _patch_openrouter(
        monkeypatch,
        lambda req: _models_response(
            [
                {
                    "id": "openai/gpt-4.1",
                    "pricing": {"prompt": str(gateway_prompt), "completion": str(gateway_completion)},
                }
            ]
        ),
    )
    rates._fetch_openrouter_models()  # tier 0 is cache-only; warm it as a real run does

    assert token_rates("openrouter/openai/gpt-4.1", 1000, 500) == (gateway_prompt, gateway_completion)


def test_a_direct_id_is_never_priced_from_the_gateways_table(monkeypatch):
    """The other half. Reading OpenRouter's row for an id that does not name it
    is what priced a self-hosted deployment at a hosted model's rate, and tier 0
    must not reintroduce it.
    """
    _patch_openrouter(
        monkeypatch,
        lambda req: _models_response([{"id": "openai/gpt-4.1", "pricing": {"prompt": "999", "completion": "999"}}]),
    )
    rates._fetch_openrouter_models()

    direct = token_rates("openai/gpt-4.1", 1000, 500)

    assert direct is not None
    assert direct != (999.0, 999.0)


def test_the_price_ladder_never_fetches_on_its_first_tier(monkeypatch):
    """Pricing runs after every call, inside the turn. Tier 0 reads a catalogue
    already in hand; making it fetch would put an HTTP round-trip on the path of
    every completion.
    """
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    # A model LiteLLM's table files directly, so tier 1 answers and the fetch
    # tier never runs. ``openrouter/`` ids have no table row in 1.108; their
    # live-catalogue path is covered by ``test_the_live_table_is_fetched_once_and_reused``.
    assert token_rates("deepseek/deepseek-chat", 1000, 500) is not None

    assert counter["calls"] == 0


def test_the_live_table_is_fetched_once_and_reused(monkeypatch):
    _patch_litellm_blind(monkeypatch)
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    token_rates("openrouter/deepseek/deepseek-v4-pro", 1000, 500)
    token_rates("openrouter/deepseek/deepseek-v4-pro", 10, 20)

    assert counter["calls"] == 1


_UNMAPPED_CATALOG = [
    {
        "id": "fakevendor/imaginary-priced-9000",
        "context_length": 163840,
        "pricing": {"prompt": "0.0000005", "completion": "0.0000015"},
    }
]


def test_a_model_that_does_not_route_through_openrouter_never_reads_its_table(monkeypatch):
    """The bare-name hijack, asserted from the other side.

    OpenRouter's table used to answer for every id LiteLLM missed. It is a
    cross-vendor catalogue, so a self-hosted deployment or a direct vendor route
    was reported at somebody else's price -- and, worse, somebody else's context
    window. An id that does not name OpenRouter must not reach it at all.
    """
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_UNMAPPED_CATALOG))

    assert token_rates("fakevendor/imaginary-priced-9000", 1000, 500) is None
    assert counter["calls"] == 0, "the live catalogue was consulted for a non-OpenRouter id"


def test_the_hijacked_model_reports_neither_a_price_nor_a_window(monkeypatch):
    """The case this was filed for: a self-hosted vLLM borrowed a hosted model's
    numbers because the bare name matched. Unknown is the correct answer -- the
    caller keeps its configured window rather than trimming to a stranger's."""
    _patch_openrouter(monkeypatch, lambda req: _models_response(_UNMAPPED_CATALOG))

    assert token_rates("hosted_vllm/qwen3-32b") is None
    assert resolve_context_window("hosted_vllm/qwen3-32b") is None


# --- The manual table, last ---


def test_the_manual_table_answers_a_model_too_new_for_the_others():
    model = next(iter(_FALLBACK_RATES))
    p_rate, c_rate = _FALLBACK_RATES[model]

    assert _rate_cost(model, 1000, 500) == pytest.approx(1000 * p_rate + 500 * c_rate, rel=0.01)


# --- Context windows ---


def _patch_litellm_info(monkeypatch, fn):
    """Stub litellm.get_model_info (offline) -- fn(model) returns a dict or raises."""
    import litellm

    monkeypatch.setattr(litellm, "get_model_info", fn)


def _litellm_miss(_model):
    raise Exception("This model isn't mapped yet")


def _patch_litellm_blind(monkeypatch):
    """Make LiteLLM miss for real: the price table is consulted before the ask.

    Stubbing ``get_model_info`` alone stopped being enough once the table is read
    first -- a model the table keys exactly is answered there and never reaches
    the OpenRouter tier, which is the point of reading it first.
    """
    import litellm

    monkeypatch.setattr(litellm, "model_cost", {})
    _patch_litellm_info(monkeypatch, _litellm_miss)


def test_a_litellm_mapped_window_comes_from_litellm_with_no_network(monkeypatch):
    _patch_litellm_info(monkeypatch, lambda m: {"max_input_tokens": 200000})
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert resolve_context_window("anthropic/claude-sonnet-4-5") == 200000
    assert counter["calls"] == 0


def test_an_openrouter_window_falls_back_to_the_live_table(monkeypatch):
    _patch_litellm_blind(monkeypatch)
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert resolve_context_window("openrouter/deepseek/deepseek-v4-pro") == 163840
    assert resolve_context_window("openrouter/deepseek-v4-pro") == 163840


def test_a_direct_route_reads_the_gateways_table_without_fetching_it(monkeypatch):
    """The window half of the hijack, as it stands now. A direct ``deepseek/``
    route is still not an OpenRouter request, so it never sends one -- the
    counter is the assertion that matters here. What it may read is a row filed
    under its own vendor and id, because that row states the model's window and
    the model is the same one either way. Reading it is what stopped a home
    running ``deepseek/deepseek-v4-pro`` from being sized against the fallback
    while the row naming it sat in the table on disk.
    """
    _patch_litellm_blind(monkeypatch)
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert resolve_context_window("deepseek/deepseek-v4-pro") is None, "nothing on hand, and nothing fetched"
    assert counter["calls"] == 0

    _seed_catalog(monkeypatch, {"deepseek/deepseek-v4-pro": {"context_length": 163_840}})
    assert resolve_context_window("deepseek/deepseek-v4-pro") == 163_840
    assert counter["calls"] == 0, "a table on hand is read; one that is not there is not sent for"


def test_the_snapshot_is_not_a_window_source(monkeypatch):
    """A window sizes trimming, so it shapes the next request -- which is the line
    the catalogue snapshot is deliberately kept on the other side of. It carries
    labels and a price and no ``limit``, and this asserts it stays that way even
    for a model it fully describes."""
    from raven.providers.catalog import model_cost

    assert model_cost("zai/glm-5.2"), "premise changed; pick another snapshot-only model"
    _patch_litellm_blind(monkeypatch)
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert resolve_context_window("zai/glm-5.2") is None


def test_a_window_unknown_to_every_source_is_none(monkeypatch):
    _patch_litellm_info(monkeypatch, _litellm_miss)
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert resolve_context_window("openrouter/some/model-not-listed") is None


# --- effective_context_window: explicit config > real window > fallback ---


def test_a_configured_window_wins_even_when_the_real_one_disagrees(monkeypatch):
    """A pin is an override, so it answers even when the model has a real window."""
    monkeypatch.setattr(rates, "resolve_context_window", lambda model, **kw: 200_000)

    assert rates.effective_context_window("anthropic/claude-sonnet-4-5", 40_000) == 40_000


def test_no_configured_window_falls_back_to_the_real_one(monkeypatch):
    monkeypatch.setattr(rates, "resolve_context_window", lambda model, **kw: 200_000)

    assert rates.effective_context_window("anthropic/claude-sonnet-4-5", None) == 200_000
    assert rates.effective_context_window("anthropic/claude-sonnet-4-5", 0) == 200_000


def test_neither_configured_nor_resolvable_uses_the_documented_default(monkeypatch):
    monkeypatch.setattr(rates, "resolve_context_window", lambda model, **kw: None)

    assert rates.effective_context_window("some/unknown-model", None) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS


def test_effective_context_window_passes_allow_fetch_through(monkeypatch):
    """The construction-time caller's ``allow_fetch=False`` must reach the ladder."""
    seen: dict = {}
    monkeypatch.setattr(
        rates,
        "resolve_context_window",
        lambda model, **kw: seen.update(kw) or 200_000,
    )

    rates.effective_context_window("anthropic/claude-sonnet-4-5", None, allow_fetch=False)

    assert seen == {"allow_fetch": False}


# --- Models whose driver would start an interactive login ---

_COPILOT_MODELS = [
    {
        "id": "github_copilot/gpt-4.1",
        "pricing": {"prompt": "0.000002", "completion": "0.000008"},
        "context_length": 128000,
    }
]


def _forbid(recorder: list):
    """A stub that records the call and misses.

    Recorded rather than raised: both lookups swallow exceptions to move to the
    next candidate, so a probe that raises is caught and proves nothing. That is
    how the first version of these tests passed against the unfixed code.
    """

    def _stub(*args, **kwargs):
        recorder.append(kwargs.get("model") or (args[0] if args else "?"))
        raise Exception("unmapped")

    return _stub


def test_the_window_of_a_login_prompting_model_comes_from_the_table(monkeypatch):
    """Asking LiteLLM about a Copilot model starts a GitHub device flow.

    It resolves the model's credentials on the way to its metadata, so with no
    token file on disk the lookup prints device codes to stdout and blocks --
    twice over, because the bare and the openrouter-prefixed candidate reach the
    same driver. session.create runs this before the first turn, so the symptom
    was a gateway that hung on opening.
    """
    import litellm

    asked: list[str] = []
    monkeypatch.setattr(litellm, "get_model_info", _forbid(asked))
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert resolve_context_window("github_copilot/gpt-4.1") == 128000
    assert not asked, f"a login-prompting model was handed to LiteLLM: {asked}"
    assert counter["calls"] == 0


def test_the_rates_of_a_login_prompting_model_skip_litellm(monkeypatch):
    """The same hang, on the path that runs after every single call.

    ``cost_per_token`` resolves credentials too, so the cost estimate blocked on
    the same device flow. Fixing only the window lookup left this one, and
    answering "can this be handed to LiteLLM" separately in each place is what
    made the first attempt at this wrong.
    """
    import litellm

    asked: list[str] = []
    monkeypatch.setattr(litellm, "cost_per_token", _forbid(asked))
    _patch_openrouter(monkeypatch, lambda req: _models_response(_COPILOT_MODELS))

    token_rates("github_copilot/gpt-4.1", 1000, 100)

    assert not asked, f"a login-prompting model was handed to LiteLLM: {asked}"


def test_a_login_prompting_model_no_source_knows_is_never_asked(monkeypatch):
    """No row and no safe way to ask: degrade, do not prompt.

    Both lookups fall through to what they already do for an unknown model -- the
    caller keeps its configured window, and there are no rates. A read that runs
    every turn is not worth a login prompt.
    """
    import litellm

    asked: list[str] = []
    monkeypatch.setattr(litellm, "get_model_info", _forbid(asked))
    monkeypatch.setattr(litellm, "cost_per_token", _forbid(asked))
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert resolve_context_window("github_copilot/not-a-real-model") is None
    assert token_rates("github_copilot/not-a-real-model", 1000, 100) is None
    assert not asked, f"asked anyway: {asked}"


def test_reading_the_table_does_not_replace_asking_litellm(monkeypatch):
    """The ask does more than key normalization, so it stays for everything else.

    "anthropic/claude-sonnet-4-5" is absent from the table -- it keys that model
    bare -- and prefixed ids are the form Raven stores. Stripping the prefix to
    read the table instead looked free and was not: for an openrouter-prefixed
    candidate LiteLLM derives OpenRouter's own numbers, which are in no row, and
    stripping answered three MiniMax models with the direct figure instead.
    """
    import litellm

    assert "anthropic/claude-sonnet-4-5" not in getattr(litellm, "model_cost", {}), (
        "premise changed; this test proves nothing"
    )
    _patch_litellm_info(monkeypatch, lambda m: {"max_input_tokens": 200000})
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    assert resolve_context_window("anthropic/claude-sonnet-4-5") == 200000
    assert counter["calls"] == 0


def test_one_place_decides_whether_a_model_can_be_handed_to_litellm():
    """Both lookups reach the same authenticator, so both consult one answer.

    The first attempt at this guarded the metadata lookup only, and would have
    needed the same decision again for the pricing call -- and again for
    ``validate_environment``, which turned out to prompt as well.
    """
    import ast
    import pathlib

    source = (pathlib.Path(__file__).resolve().parents[1] / "raven" / "providers" / "rates.py").read_text()
    tree = ast.parse(source)
    owner = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "may_prompt")
    allowed = range(owner.lineno, (owner.end_lineno or owner.lineno) + 1)
    offenders = [
        f"line {i}: {line.strip()}"
        for i, line in enumerate(source.splitlines(), 1)
        if "authenticator.py" in line and i not in allowed
    ]
    assert not offenders, "ask may_prompt instead:\n" + "\n".join(offenders)


# --- Field reading and id candidates ---


def test_prose_in_a_numeric_field_is_not_read_as_a_number():
    """LiteLLM ships a self-documenting row whose numeric fields hold sentences."""
    from raven.providers.rates import _numeric

    prose = {"max_input_tokens": "max input tokens, if the provider specifies it"}
    assert _numeric(prose, "max_input_tokens") is None
    assert _numeric({"max_input_tokens": 128000}, "max_input_tokens") == 128000
    assert _numeric({"max_tokens": 8192}, "max_input_tokens", "max_tokens") == 8192
    assert _numeric(None, "max_tokens") is None


def test_which_drivers_can_prompt_is_read_from_the_installed_litellm():
    """Derived, not snapshotted, so a LiteLLM bump cannot make it stale.

    A frozen list would need regenerating on every bump, and a stale one brings
    the hang back for the vendor it missed. The driver ships ``authenticator.py``
    or it does not.
    """
    from raven.providers.rates import may_prompt

    assert may_prompt("github_copilot/gpt-4.1")
    assert may_prompt("openrouter/github_copilot/gpt-4.1"), "any segment counts"
    assert may_prompt("chatgpt/gpt-5.1")
    assert may_prompt("gigachat/GigaChat-2-Max")
    for safe in ("openai/gpt-4o", "anthropic/claude-sonnet-4-5", "deepseek/deepseek-v4-pro", "gpt-4o"):
        assert not may_prompt(safe), safe


def test_a_model_reached_by_region_or_subscription_is_looked_up_as_the_vendor_files_it():
    """Routing says where the request goes; the table is keyed by what the model
    is. Asking with the routing id missed every time, so a Codex or MiniMax OAuth
    model had no context window and no price at all."""
    assert rates._candidates("openai-codex/gpt-5.3-codex") == ["chatgpt/gpt-5.3-codex"]
    assert rates._candidates("minimax-global/MiniMax-M3") == ["minimax/MiniMax-M3"]
    assert rates._candidates("minimax-cn/MiniMax-M3") == ["minimax/MiniMax-M3"]

    # Everything else is asked as it routes, with the alias behind it.
    assert rates._candidates("deepseek/deepseek-chat") == [
        "deepseek/deepseek-chat",
        "openrouter/deepseek/deepseek-chat",
    ]
    assert rates._candidates("openrouter/anthropic/claude-opus-4.8") == ["openrouter/anthropic/claude-opus-4.8"]


# --- Plan billing ---


def test_plan_billing_is_declared_not_inferred_from_oauth():
    """OAuth is how you authenticate, not how you are charged -- Vertex is OAuth
    and metered, so the flag cannot stand in for the other."""
    from raven.providers.registry import PROVIDERS

    plan_billed = {spec.name for spec in PROVIDERS if spec.billing == "plan"}
    assert plan_billed == {"openai_codex", "github_copilot", "minimax_global", "minimax_cn"}


def test_a_plan_billed_provider_still_reports_a_window(minimax_row):
    """Occupancy is the measure that means something on a subscription, so the
    window resolves even where no per-token figure describes the call."""
    for model in ("github_copilot/gpt-6.1-terra", "openai-codex/gpt-5.3-codex", "minimax-global/MiniMax-M3"):
        assert resolve_context_window(model), f"{model}: window still expected"


def test_a_directly_routed_model_is_priced_as_the_vendor_prices_it(monkeypatch):
    """The alias answers with OpenRouter's numbers, which a user routing straight
    to the vendor does not pay. Asked alias-first, this model reported half its
    window at half its price."""
    assert resolve_context_window("deepseek/deepseek-chat") == 131_072
    assert _rate_cost("deepseek/deepseek-chat", 1_000_000, 0) == pytest.approx(0.28)

    # Routed through the gateway, OpenRouter's own numbers are the right ones.
    # 1.108 dropped its openrouter rows, so the catalogue is the source.
    _seed_catalog(monkeypatch, {"deepseek/deepseek-chat": {"context_length": 65_536}})
    assert resolve_context_window("openrouter/deepseek/deepseek-chat", allow_fetch=False) == 65_536


def test_the_window_those_families_report_is_the_vendors_own(minimax_row):
    """Read from LiteLLM's table offline, so this is the number, not a default."""
    assert rates._try_litellm_context_window("openai-codex/gpt-5.3-codex") == 272_000
    assert rates._try_litellm_context_window("minimax-global/MiniMax-M3") == 1_000_000


# --- allow_import=False: a sync caller must not pay LiteLLM's ~2-7s import ---
#
# A sync window read runs on the event loop while ``LazyProvider``'s
# background thread may still be importing LiteLLM. Reaching for the import
# here on the main thread defeats the whole point of deferring it.
# ``import_litellm()`` was already forced at module load (see the top of this
# file), so these tests clear Raven's stored module to exercise the
# not-yet-initialised branch.


def test_try_litellm_context_window_allow_import_false_skips_the_import_when_absent(monkeypatch):
    from raven.providers import litellm_setup

    monkeypatch.delitem(sys.modules, "litellm", raising=False)
    monkeypatch.setattr(litellm_setup, "_READY", None)
    called = {"n": 0}
    real_import_litellm = import_litellm

    def _spy():
        called["n"] += 1
        return real_import_litellm()

    monkeypatch.setattr("raven.providers.litellm_setup.import_litellm", _spy)

    assert rates._try_litellm_context_window("openai-codex/gpt-5.3-codex", allow_import=False) is None
    assert called["n"] == 0


def test_try_litellm_context_window_allow_import_false_skips_an_uninitialised_litellm(monkeypatch):
    """A module in ``sys.modules`` is not Raven's finished pass.

    The pass holds the initialisation lock after the module body returns, so a
    caller that reads the module as ready blocks on that lock from the event
    loop. The stored module is the pass's own signal, and a later
    ``import_litellm`` answers it before taking the lock.
    """
    from raven.providers import litellm_setup

    imported = types.ModuleType("litellm")
    imported.__spec__ = importlib.machinery.ModuleSpec("litellm", loader=None)
    imported.__spec__._initializing = False
    monkeypatch.setitem(sys.modules, "litellm", imported)
    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(litellm_setup, "_READY", None)
    called = {"n": 0}

    def _spy():
        called["n"] += 1
        raise AssertionError("import_litellm called before Raven's pass finished")

    monkeypatch.setattr("raven.providers.litellm_setup.import_litellm", _spy)

    assert rates._try_litellm_context_window("openai-codex/gpt-5.3-codex", allow_import=False) is None
    assert rates._try_litellm_max_output("openai-codex/gpt-5.3-codex", allow_import=False) is None
    assert called["n"] == 0


def test_litellm_ready_follows_raven_initialisation_not_the_module_body(monkeypatch):
    """A module in sys.modules is not ready until Raven's pass has finished.

    The pass holds the initialisation lock after the module body returns, so
    trusting the module body let an event-loop caller into import_litellm and
    onto that lock. The stored module is the pass's own signal, and a later
    ``import_litellm`` answers it before taking the lock.
    """
    from raven.providers import litellm_setup

    imported = types.ModuleType("litellm")
    imported.__spec__ = importlib.machinery.ModuleSpec("litellm", loader=None)
    imported.__spec__._initializing = False
    monkeypatch.setitem(sys.modules, "litellm", imported)
    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(litellm_setup, "_READY", None)

    assert rates._litellm_ready() is False

    monkeypatch.setattr(litellm_setup, "_READY", imported)

    assert rates._litellm_ready() is True


def test_try_litellm_context_window_allow_import_false_still_answers_once_initialised():
    """Once Raven's initialisation pass is done the gate is free, and the
    answer must not differ from the ``allow_import=True`` (default) path."""
    from raven.providers.litellm_setup import litellm_initialised

    assert litellm_initialised()
    assert rates._try_litellm_context_window(
        "openai-codex/gpt-5.3-codex", allow_import=False
    ) == rates._try_litellm_context_window("openai-codex/gpt-5.3-codex")


def test_resolve_context_window_allow_fetch_false_also_forwards_allow_import_false(monkeypatch):
    """One flag, one layer of semantics: allow_fetch=False must reach the
    LiteLLM tier as allow_import=False, not just the OpenRouter tier.

    The memo flag travels beside it: the tier is where a daemon's earlier
    answer lives, so a caller that cannot name the instance its request reaches
    must show up there as a read that may not ask it.
    """
    seen = {}

    def _fake_litellm_tier(
        model,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        seen["allow_import"] = allow_import
        seen["allow_fetch"] = allow_fetch
        seen["allow_endpoint_memo"] = allow_endpoint_memo
        seen["endpoint_api_base"] = endpoint_api_base
        return None

    monkeypatch.setattr(rates, "_try_litellm_context_window", _fake_litellm_tier)
    monkeypatch.setattr(rates, "_lookup_openrouter_entry", lambda model, **_: None)

    rates.resolve_context_window("openrouter/deepseek/deepseek-v4-pro", allow_fetch=False)

    assert seen["allow_import"] is False
    assert seen["allow_fetch"] is False
    assert seen["allow_endpoint_memo"] is True

    rates.resolve_context_window("openrouter/deepseek/deepseek-v4-pro", allow_fetch=False, allow_endpoint_memo=False)
    assert seen["allow_endpoint_memo"] is False


# --- Disk persistence of the OpenRouter catalog ---

_DEEPSEEK_PRICE = (0.0000005, 0.0000015)


def _disk_payload(fetched_at, *, prompt="0.0000005", completion="0.0000015", version=None):
    return {
        "version": model_catalog_cache.CACHE_VERSION if version is None else version,
        "fetched_at": fetched_at,
        "models": {
            "deepseek/deepseek-v4-pro": {
                "pricing": {"prompt": prompt, "completion": completion},
                "context_length": 163840,
            }
        },
    }


@pytest.fixture
def disk_cache(tmp_path, monkeypatch):
    """Point the OpenRouter disk cache at a temp file; never touch real ~/.raven."""
    path = tmp_path / "model-catalog.json"
    monkeypatch.setattr(model_catalog_cache, "_CACHE_PATH", path, raising=False)
    rates.reset_openrouter_cache()
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0)
    return path


def test_cold_fetch_writes_disk_cache(monkeypatch, disk_cache):
    """A cold network fetch persists the catalog as a versioned envelope."""
    _patch_litellm_blind(monkeypatch)
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    token_rates("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert disk_cache.exists()
    payload = json.loads(disk_cache.read_text(encoding="utf-8"))
    assert payload["version"] == model_catalog_cache.CACHE_VERSION
    assert payload["fetched_at"] > 0
    assert "deepseek/deepseek-v4-pro" in payload["models"]


def test_warm_disk_hit_skips_network(monkeypatch, disk_cache):
    """A fresh disk file hydrates the in-proc cache with zero network calls."""
    disk_cache.write_text(json.dumps(_disk_payload(time.time())), encoding="utf-8")
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    cost = _rate_cost("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert counter["calls"] == 0
    assert cost == pytest.approx(1000 * _DEEPSEEK_PRICE[0] + 500 * _DEEPSEEK_PRICE[1], rel=1e-9)


def test_expired_disk_triggers_refetch(monkeypatch, disk_cache):
    """A disk file older than the TTL is not served fresh -- the catalog refetches."""
    _patch_litellm_blind(monkeypatch)
    stale_at = time.time() - (rates._OPENROUTER_CACHE_TTL + 100)
    disk_cache.write_text(json.dumps(_disk_payload(stale_at, prompt="9", completion="9")), encoding="utf-8")
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    cost = _rate_cost("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert counter["calls"] == 1
    assert cost == pytest.approx(1000 * _DEEPSEEK_PRICE[0] + 500 * _DEEPSEEK_PRICE[1], rel=1e-9)


def test_version_mismatch_ignored(monkeypatch, disk_cache):
    """A file whose version differs from CACHE_VERSION is treated as a miss."""
    _patch_litellm_blind(monkeypatch)
    disk_cache.write_text(
        json.dumps(_disk_payload(time.time(), prompt="9", completion="9", version=999)),
        encoding="utf-8",
    )
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    cost = _rate_cost("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert counter["calls"] == 1
    assert cost == pytest.approx(1000 * _DEEPSEEK_PRICE[0] + 500 * _DEEPSEEK_PRICE[1], rel=1e-9)
    # The bad-version file is overwritten with a current-version envelope.
    assert json.loads(disk_cache.read_text(encoding="utf-8"))["version"] == model_catalog_cache.CACHE_VERSION


def test_valid_json_non_dict_cache_is_a_miss(monkeypatch, disk_cache):
    """A file holding valid JSON that is not a dict ([] / null / 42) is a miss.

    raw.get on a list raised AttributeError straight through
    resolve_context_window and token_rates -- the exact raise the loader's
    docstring promises never reaches the cost path.
    """
    _patch_litellm_blind(monkeypatch)
    disk_cache.write_text("[]", encoding="utf-8")
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    cost = _rate_cost("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert counter["calls"] == 1
    assert cost == pytest.approx(1000 * _DEEPSEEK_PRICE[0] + 500 * _DEEPSEEK_PRICE[1], rel=1e-9)


def test_corrupt_disk_degrades_to_network(monkeypatch, disk_cache):
    """An unparseable cache file degrades to a miss and falls through to network."""
    _patch_litellm_blind(monkeypatch)
    disk_cache.write_text("{ this is not valid json", encoding="utf-8")
    counter = _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    cost = _rate_cost("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert counter["calls"] == 1
    assert cost is not None
    # The corrupt file is replaced by a clean, parseable envelope.
    assert json.loads(disk_cache.read_text(encoding="utf-8"))["version"] == model_catalog_cache.CACHE_VERSION


def test_network_fail_falls_back_to_stale_disk(monkeypatch, disk_cache):
    """On a network failure with an empty in-proc cache, the stale disk file is served."""
    _patch_litellm_blind(monkeypatch)
    stale_at = time.time() - (rates._OPENROUTER_CACHE_TTL + 100)
    disk_cache.write_text(json.dumps(_disk_payload(stale_at)), encoding="utf-8")

    def boom(req):
        raise httpx.ConnectError("offline")

    _patch_openrouter(monkeypatch, boom)

    cost = _rate_cost("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert cost == pytest.approx(1000 * _DEEPSEEK_PRICE[0] + 500 * _DEEPSEEK_PRICE[1], rel=1e-9)


def test_disk_write_is_atomic(monkeypatch, disk_cache):
    """The write leaves no temp file behind and the cache file parses cleanly."""
    _patch_litellm_blind(monkeypatch)
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DEEPSEEK_MODELS))

    token_rates("openrouter/deepseek/deepseek-v4-pro", 1000, 500)

    assert list(disk_cache.parent.glob("*.tmp")) == []
    json.loads(disk_cache.read_text(encoding="utf-8"))


# --- allow_fetch=False: construction / event-loop callers never touch the network ---
#
# ``AgentLoop.__init__`` and ``refresh_context_window`` resolve a window before
# there is a request to size, one of them inside the running event loop -- a
# synchronous ``httpx.Client`` there is a stall, not a slow answer. Both pass
# ``allow_fetch=False`` down to the fetch, which is asserted here to never build
# a client: whatever is cached, of any age, answers instead.


def _forbid_network_client(monkeypatch):
    """Restore the real fetch, then count real ``httpx.Client`` builds.

    Not a raise: ``_fetch_openrouter_models`` wraps the fetch in
    ``except Exception`` to degrade on a network failure, so a raise from here
    would be swallowed as "the network failed" and the test would pass for the
    wrong reason. A counter the caller asserts is 0 actually distinguishes
    "never touched the network" from "touched it and degraded".
    """
    counter = {"calls": 0}
    real_client = rates.httpx.Client

    def _counting_client(*args, **kwargs):
        counter["calls"] += 1
        return real_client(*args, **kwargs)

    monkeypatch.setattr(rates, "_fetch_openrouter_models", _REAL_FETCH)
    monkeypatch.setattr(rates.httpx, "Client", _counting_client)
    return counter


def test_allow_fetch_false_serves_an_expired_in_memory_cache(monkeypatch):
    """In-process cache of any age answers -- expired is still better than a stall."""
    _patch_litellm_blind(monkeypatch)
    counter = _forbid_network_client(monkeypatch)
    rates._OPENROUTER_CACHE.update(
        {
            "deepseek/deepseek-v4-pro": {
                "pricing": {"prompt": "0.0000005", "completion": "0.0000015"},
                "context_length": 163840,
            }
        }
    )
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", time.time() - rates._OPENROUTER_CACHE_TTL - 1000)

    assert rates._fetch_openrouter_models(allow_fetch=False) is rates._OPENROUTER_CACHE
    assert resolve_context_window("openrouter/deepseek/deepseek-v4-pro", allow_fetch=False) == 163840
    assert counter["calls"] == 0


def test_allow_fetch_false_falls_back_to_an_expired_disk_cache(monkeypatch, disk_cache):
    """Empty in-memory, a stale disk file answers and refills memory -- never network."""
    _patch_litellm_blind(monkeypatch)
    counter = _forbid_network_client(monkeypatch)
    stale_at = time.time() - (rates._OPENROUTER_CACHE_TTL + 100)
    disk_cache.write_text(json.dumps(_disk_payload(stale_at)), encoding="utf-8")

    assert resolve_context_window("openrouter/deepseek/deepseek-v4-pro", allow_fetch=False) == 163840
    assert rates._OPENROUTER_CACHE, "the disk hit should have refilled the in-process cache"
    assert counter["calls"] == 0


def test_allow_fetch_false_with_nothing_cached_is_none_and_never_hits_the_network(monkeypatch, disk_cache):
    """Cold everywhere: {} / None, never a synchronous request that could stall
    construction or the event loop for up to 10s."""
    _patch_litellm_blind(monkeypatch)
    counter = _forbid_network_client(monkeypatch)

    assert rates._fetch_openrouter_models(allow_fetch=False) == {}
    assert resolve_context_window("openrouter/deepseek/deepseek-v4-pro", allow_fetch=False) is None
    assert (
        rates.effective_context_window("openrouter/deepseek/deepseek-v4-pro", None, allow_fetch=False)
        == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    )
    assert counter["calls"] == 0


def test_allow_fetch_false_never_calls_fetch_with_a_keyword_it_may_not_accept(monkeypatch):
    """``resolve_context_window(..., allow_fetch=False)`` must not depend on
    ``_fetch_openrouter_models`` declaring ``allow_fetch``.

    ``conftest``'s autouse network guard binds ``rates._fetch_openrouter_models``
    to a zero-argument stub (``lambda: {}``) for every test by default. Calling
    that name with ``allow_fetch=False`` -- as the no-fetch branch of
    ``_lookup_openrouter_entry`` used to -- raises ``TypeError`` against that
    exact stub. This test reproduces the stub shape directly (not via the
    fixture, so it stays correct even if the fixture's own lambda changes) and
    asserts the no-fetch ladder still answers.
    """
    _patch_litellm_blind(monkeypatch)
    monkeypatch.setattr(rates, "_fetch_openrouter_models", lambda: {})

    assert resolve_context_window("openrouter/deepseek/deepseek-v4-pro", allow_fetch=False) is None
    assert (
        rates.effective_context_window("openrouter/deepseek/deepseek-v4-pro", None, allow_fetch=False)
        == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    )


# --- Output ceilings: a catalogue row that files a window as a ceiling ---


def _patch_table(monkeypatch, table: dict, *, info=_litellm_miss):
    import litellm
    from litellm import utils as litellm_utils

    monkeypatch.setattr(litellm, "model_cost", table)
    # LiteLLM matches a name without case through an index of the first table it
    # read, rebuilt only once an indexed key has gone: dropped, this table is the
    # one indexed, and the real table's index comes back after the test.
    monkeypatch.setattr(litellm_utils, "_model_cost_lowercase_map", None)
    monkeypatch.setattr(litellm, "get_model_info", info)


def _seed_catalog(monkeypatch, table: dict) -> None:
    """Put rows in the in-process OpenRouter catalogue, without a fetch."""
    rates.reset_openrouter_cache()
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE", table, raising=False)
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0, raising=False)


@pytest.mark.parametrize(
    "model", ["ollama/raven-uncached-model", "ollama_chat/raven-uncached-model", "ollama-chat/raven-uncached-model"]
)
@pytest.mark.parametrize("lookup", [rates.resolve_context_window, rates.declared_max_output_tokens])
def test_no_fetch_metadata_does_not_ask_the_ollama_driver_on_a_table_miss(monkeypatch, model, lookup):
    asked = []

    def info(candidate):
        asked.append(candidate)
        return {"max_input_tokens": 16384, "max_output_tokens": 4096}

    _patch_table(monkeypatch, {}, info=info)

    assert lookup(model, allow_fetch=False) is None
    assert asked == []


@pytest.mark.parametrize("model", ["custom/raven-uncached-model", "openrouter/ollama/raven-uncached-model"])
@pytest.mark.parametrize(
    ("lookup", "expected"),
    [(rates.resolve_context_window, 16384), (rates.declared_max_output_tokens, 4096)],
)
def test_no_fetch_metadata_still_asks_litellm_for_a_driver_that_reads_a_table(monkeypatch, model, lookup, expected):
    asked = []

    def info(candidate):
        asked.append(candidate)
        return {"max_input_tokens": 16384, "max_output_tokens": 4096}

    _patch_table(monkeypatch, {}, info=info)

    assert lookup(model, allow_fetch=False) == expected
    assert asked == [model]


@pytest.mark.parametrize(
    "model",
    ["ollama/Raven-Cached-Model", "litellm_proxy/ollama/raven-cached-model", "github/ollama/raven-cached-model"],
)
@pytest.mark.parametrize(
    ("lookup", "expected"),
    [(rates.resolve_context_window, 16384), (rates.declared_max_output_tokens, 4096)],
)
def test_no_fetch_metadata_reads_an_ollama_model_litellm_answers_from_its_table(monkeypatch, model, lookup, expected):
    """LiteLLM asks the daemon only for an Ollama-routed id none of whose names it files.

    It matches those names without case, and a proxy or ``github/`` prefix routes
    the model through another driver, so each of these reads the ``ollama/`` row
    with no request made. Skipping the ask sized them on the fallback window.
    """
    from litellm.llms.ollama.common_utils import OllamaModelInfo

    litellm = import_litellm()
    row = {"max_input_tokens": 16384, "max_output_tokens": 4096, "litellm_provider": "ollama"}
    _patch_table(monkeypatch, {"ollama/raven-cached-model": row}, info=litellm.get_model_info)
    daemon = _REAL_OLLAMA_INFO
    asked = []

    def ask(self, model, api_base=None, api_key=None):
        asked.append(model)
        return daemon(self, model, api_base, api_key)

    monkeypatch.setattr(OllamaModelInfo, "get_model_info", ask)
    monkeypatch.setattr(OllamaModelInfo, "look_up_model_info", ask, raising=False)

    assert lookup(model, allow_fetch=False) == expected
    assert asked == []


def test_no_fetch_metadata_falls_back_to_the_ollama_segment_without_litellms_own_check(monkeypatch):
    """The check is LiteLLM's own, so a release without it skips the ask for any
    id with an Ollama segment -- and for no other id."""
    from litellm import utils as litellm_utils

    monkeypatch.delattr(litellm_utils, "_get_potential_model_names")

    assert rates._may_query_endpoint("litellm_proxy/ollama-chat/llama3")
    assert rates._try_litellm_context_window("litellm_proxy/ollama/llama3", allow_fetch=False) is None
    assert rates._try_litellm_context_window("openai/gpt-4o-mini", allow_fetch=False)


@pytest.mark.parametrize(
    "model",
    ["openai/gpt-4o-mini", "openai/gpt-4o", "vertex_ai/gemini-2.5-pro", "anthropic/claude-sonnet-4-5"],
)
def test_no_fetch_metadata_answers_a_direct_vendor_the_way_a_fetch_does(model):
    """The table files these under the bare name, so only ``get_model_info`` finds them.

    It finds them offline, by stripping the routing prefix. Skipping it on a
    cache-only lookup sized the turn on the fallback window, or on the
    ``openrouter/`` alias row, which carries OpenRouter's numbers rather than
    the vendor's.
    """
    assert rates._table_entry(model) is None
    assert rates._try_litellm_context_window(model, allow_fetch=False) == rates._try_litellm_context_window(model)
    assert rates._try_litellm_max_output(model, allow_fetch=False) == rates._try_litellm_max_output(model)
    assert rates._try_litellm_context_window(model, allow_fetch=False)
    assert rates._try_litellm_max_output(model, allow_fetch=False)


@pytest.mark.parametrize(
    "model", ["ollama/raven-uncached-model", "ollama_chat/raven-uncached-model", "ollama-chat/raven-uncached-model"]
)
def test_no_fetch_metadata_does_not_reach_the_ollama_daemon(monkeypatch, model):
    from litellm.llms.ollama.common_utils import OllamaModelInfo

    # Route aliases can share LiteLLM's id-keyed cache across parameter cases.
    import_litellm().get_model_info.cache_clear()
    asked = []

    def info(self, model, api_base=None, api_key=None):
        asked.append(model)
        return {"max_input_tokens": 16384, "max_output_tokens": 4096}

    monkeypatch.setattr(OllamaModelInfo, "get_model_info", info)
    monkeypatch.setattr(OllamaModelInfo, "look_up_model_info", info, raising=False)

    assert rates.resolve_context_window(model, allow_fetch=False) is None
    assert rates.declared_max_output_tokens(model, allow_fetch=False) is None
    assert asked == []

    assert rates.resolve_context_window(model, allow_fetch=True) == 16384
    assert asked


@pytest.mark.parametrize(
    ("lookup", "expected"),
    [(rates.resolve_context_window, 16384), (rates.declared_max_output_tokens, 4096)],
)
def test_no_fetch_metadata_reads_a_loaded_alias_row(monkeypatch, lookup, expected):
    model = "ollama/raven-cached-model"
    asked = []

    def info(candidate):
        asked.append(candidate)
        return {}

    _patch_table(
        monkeypatch,
        {f"openrouter/{model}": {"max_input_tokens": 16384, "max_output_tokens": 4096}},
        info=info,
    )

    assert lookup(model, allow_fetch=False) == expected
    assert asked == []


@pytest.mark.parametrize(
    ("lookup", "expected"),
    [(rates.resolve_context_window, 16384), (rates.declared_max_output_tokens, 4096)],
)
def test_metadata_lookup_can_ask_litellm_when_fetch_is_allowed(monkeypatch, lookup, expected):
    model = "ollama/raven-uncached-model"
    asked = []

    def info(candidate):
        asked.append(candidate)
        return {"max_input_tokens": 16384, "max_output_tokens": 4096}

    _patch_table(monkeypatch, {}, info=info)

    assert lookup(model, allow_fetch=True) == expected
    assert asked == [model]


def test_a_model_the_catalogue_does_not_know_gets_the_one_fallback(monkeypatch):
    _patch_table(monkeypatch, {})

    assert rates.resolve_max_output_tokens("probe/unknown") == 64_000
    assert send_max_tokens("probe/unknown", pinned=None) is None
    assert send_max_tokens("probe/unknown", pinned=90_000) == 90_000


def test_a_row_filing_its_window_as_the_ceiling_is_not_trusted(monkeypatch):
    """Measured on the pinned LiteLLM: 1036 of 2708 rows carry
    ``max_output_tokens >= max_input_tokens``, and one of them is the id this
    repo documents as an example -- ``openrouter/anthropic/claude-sonnet-4.5``
    reports 1000000 for both where Anthropic's real ceiling is 64000.

    A request carrying that is refused outright, and the refusal is classified
    ``invalid_request``: not retryable, not fallback-worthy, not compressible.
    The turn dies. Every call, not an edge case.
    """
    _patch_table(monkeypatch, {"probe/big": {"max_input_tokens": 1000000, "max_output_tokens": 1000000}})

    assert rates.declared_max_output_tokens("probe/big") is None, "the row declares nothing the guard will take"
    assert rates.resolve_max_output_tokens("probe/big") == rates.DEFAULT_MAX_OUTPUT_TOKENS


def test_the_same_row_shape_is_rejected_at_the_second_lookup_too(monkeypatch):
    """The table is asked first and ``get_model_info`` second, and the bad rows
    answer both -- the documented id reports 1000000 from either. A guard on
    one tier alone leaves the other to hand back what it just rejected."""
    _patch_table(monkeypatch, {}, info=lambda m: {"max_input_tokens": 1000000, "max_output_tokens": 1000000})

    assert rates.declared_max_output_tokens("probe/big") is None, "the second tier rejects the shape too"
    assert rates.resolve_max_output_tokens("probe/big") == rates.DEFAULT_MAX_OUTPUT_TOKENS


def test_a_row_whose_ceiling_sits_below_its_window_is_left_alone(monkeypatch):
    """The ordinary shape, and the majority of the table. Left alone means the
    guard takes the row's own number rather than discarding it; what a request
    finally carries is that number bounded, which is a separate step.
    """
    _patch_table(monkeypatch, {"probe/sane": {"max_input_tokens": 200000, "max_output_tokens": 64000}})

    assert rates.declared_max_output_tokens("probe/sane") == 64000
    assert rates.resolve_max_output_tokens("probe/sane") == rates.DEFAULT_MAX_OUTPUT_TOKENS


def test_an_explicit_pin_is_still_the_caller_s_to_make(monkeypatch):
    _patch_table(monkeypatch, {"probe/roomy": {"max_input_tokens": 200_000, "max_output_tokens": 64_000}})

    assert send_max_tokens("probe/roomy", pinned=2048) == 2048, "the summary pin is untouched"
    assert send_max_tokens("probe/roomy", pinned=64) == 64, "the judge's pin is untouched"
    assert send_max_tokens("probe/roomy", pinned=999_999) == rates.DEFAULT_MAX_OUTPUT_TOKENS


def test_a_declaration_above_the_fallback_is_honoured(monkeypatch):
    """The direction the ceiling decision turns on, and it turned. A row that
    states a ceiling below its window is stating the ceiling, so that is what a
    request carries -- clamping it to our constant had a 131072-token endpoint
    asked for 64000 on every call.

    What keeps this from resurrecting the absurd figures is the guard, not a
    constant: measured over the whole pinned table, honouring declarations
    moves 284 of 2708 rows up, none down, and none of the 1036 rows that file a
    window as a ceiling at all.
    """
    _patch_table(monkeypatch, {"probe/roomy": {"max_input_tokens": 2_000_000, "max_output_tokens": 131_072}})

    assert rates.declared_max_output_tokens("probe/roomy") == 131_072, "the declaration is read, not replaced"

    _patch_table(monkeypatch, {"probe/modest": {"max_input_tokens": 2_000_000, "max_output_tokens": 8_000}})
    assert send_max_tokens("probe/modest", pinned=16_000) == 8_000, (
        "a declaration under the per-iteration bound is what the request carries, which is what "
        "substituting the fallback used to lose"
    )


def test_a_row_filing_its_window_as_a_ceiling_still_gets_the_fallback(monkeypatch):
    """Honouring declarations does not honour this shape, which is the whole
    reason the fallback is not raised to meet it.

    ``openrouter/anthropic/claude-sonnet-4.5`` files 1000000 for both where
    Anthropic's real ceiling is 64000, and a request carrying that classifies
    as ``invalid_request`` -- not retryable, so the turn dies. The fallback
    answers instead, and its own value is this guard's threshold: at 131072,
    386 of those 1036 rows would stop being rejected and this model would be
    asked for 131072.
    """
    _patch_table(
        monkeypatch, {"probe/window_as_ceiling": {"max_input_tokens": 1_000_000, "max_output_tokens": 1_000_000}}
    )

    assert rates.declared_max_output_tokens("probe/window_as_ceiling") is None
    assert rates.resolve_max_output_tokens("probe/window_as_ceiling") == rates.DEFAULT_MAX_OUTPUT_TOKENS
    assert rates.DEFAULT_MAX_OUTPUT_TOKENS == 64_000, "raising this raises what those rows are sent"


def test_an_endpoint_declaring_less_than_the_bound_lowers_it(monkeypatch):
    """Why the catalogue is read at all. 137 of the 435 models OpenRouter lists
    declare an output ceiling below the fallback, so a fixed constant asks them
    for more than they accept -- and too large for a small model is a 400.

    Read from ``top_provider.max_completion_tokens`` in the catalogue row this
    module already fetches for prices, so no second fetch and no second cache.
    """
    _patch_table(monkeypatch, {})
    _seed_catalog(monkeypatch, {"vendor/tiny": {"context_length": 262_144, "max_completion_tokens": 4096}})

    assert rates.declared_max_output_tokens("openrouter/vendor/tiny", allow_fetch=False) == 4096
    assert rates.resolve_max_output_tokens("openrouter/vendor/tiny", allow_fetch=False) == 4096
    assert rates.declared_max_output_tokens("hosted_vllm/vendor/tiny", allow_fetch=False) is None, (
        "an id that does not name OpenRouter must not read OpenRouter's row"
    )


# --- Hyphen/dot version spellings (OpenRouter files what vendors hyphenate) ---


_DOTTED_MODELS = [
    {
        "id": "anthropic/claude-sonnet-4.5",
        "context_length": 200000,
        "pricing": {"prompt": "0.000003", "completion": "0.000015"},
    },
    {
        "id": "meta-llama/llama-3.3-70b-instruct",
        "context_length": 131072,
        "pricing": {"prompt": "0.00000004", "completion": "0.00000012"},
    },
]


def test_a_hyphenated_version_finds_the_dotted_openrouter_row(monkeypatch):
    """Raven routes Anthropic's ``claude-sonnet-4-5``; OpenRouter files the same
    model as ``claude-sonnet-4.5``. Exact-key lookup missed, so the default model
    Raven itself recommends reported a cost of None on every turn."""
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DOTTED_MODELS))

    entry = rates._lookup_openrouter_entry("openrouter/anthropic/claude-sonnet-4-5")
    assert entry is not None
    assert entry["pricing"]["prompt"] == "0.000003"
    assert _rate_cost("openrouter/anthropic/claude-sonnet-4-5", 1000, 100) is not None


def test_only_one_boundary_is_dotted_at_a_time(monkeypatch):
    """``llama-3-3-70b`` is ``llama-3.3-70b``, never ``llama-3.3.70b`` -- so the
    variants are tried one digit boundary at a time rather than all at once."""
    _patch_openrouter(monkeypatch, lambda req: _models_response(_DOTTED_MODELS))

    entry = rates._lookup_openrouter_entry("openrouter/meta-llama/llama-3-3-70b-instruct")
    assert entry is not None
    assert entry["pricing"]["prompt"] == "0.00000004"
    assert rates._lookup_openrouter_entry("openrouter/meta-llama/llama-3-3-70b-nope") is None


def test_a_vendors_own_id_reads_the_catalogue_row_filed_under_it(monkeypatch):
    """LiteLLM's table ships pinned with the dependency, so a model published
    after that pin is unknown to it -- which is every model a person adds by
    hand. The catalogue that does carry the window files it under the vendor's
    own id, and the lookup admitted ``openrouter/`` ids only: a home running
    ``deepseek/deepseek-v4-pro`` was sized against the fallback while the row
    naming that exact id sat in the table on its own disk.
    """
    _patch_litellm_blind(monkeypatch)
    _seed_catalog(monkeypatch, {"deepseek/deepseek-v4-pro": {"context_length": 1_048_576}})

    assert rates.resolve_context_window("deepseek/deepseek-v4-pro", allow_fetch=False) == 1_048_576
    assert rates.effective_context_window("deepseek/deepseek-v4-pro", None, allow_fetch=False) == 1_048_576


def test_a_vendors_own_id_matches_the_row_whatever_case_it_is_spelled_in(monkeypatch):
    """The catalogue publishes every id in lower case; a routed id need not be.
    Raven's own MiniMax shortlist stores ``minimax/MiniMax-M2.5``, which the
    catalogue keys ``minimax/minimax-m2.5``, so an exact match on the string as
    typed left a built-in vendor route on the fallback window while the row
    sat in the table.
    """
    _patch_litellm_blind(monkeypatch)
    _seed_catalog(monkeypatch, {"minimax/minimax-m2.5": {"context_length": 1_048_576}})

    assert rates.resolve_context_window("minimax/MiniMax-M2.5", allow_fetch=False) == 1_048_576
    assert rates.resolve_context_window("openrouter/MiniMax/MiniMax-M2.5", allow_fetch=False) == 1_048_576


def test_a_regional_route_reads_the_catalogue_row_filed_under_the_vendor_spelling(monkeypatch):
    """The CN picker id names the route ``minimax-cn-api`` while the catalogue
    files the model under ``minimax/...``. Reading only the string as typed
    missed the row, so the route fell through to the default window.

    The documented-window table answers first for M3, so the lookup is asked
    directly: this is the candidate the regional route adds, not the value.
    """
    _patch_litellm_blind(monkeypatch)
    _seed_catalog(monkeypatch, {"minimax/minimax-m3": {"context_length": 1_048_576}})

    entry = rates._lookup_openrouter_entry("minimax-cn-api/MiniMax-M3", by_vendor=True, allow_fetch=False)

    assert entry == {"context_length": 1_048_576}


def test_a_direct_route_reads_the_window_its_vendor_documents(monkeypatch):
    """MiniMax's global and CN guides state 1,000,000 for Flash, where
    OpenRouter files the same model at 1,048,576 (1 MiB) -- the gateway's own
    context length. A request sent to MiniMax is sized by MiniMax's figure; the
    ``openrouter/`` spelling keeps the gateway's.
    """
    _patch_litellm_blind(monkeypatch)
    _seed_catalog(monkeypatch, {"minimax/minimax-m3.1-flash": {"context_length": 1_048_576}})

    assert rates.resolve_context_window("minimax/MiniMax-M3.1-Flash", allow_fetch=False) == 1_000_000
    assert rates.resolve_context_window("minimax-cn-api/MiniMax-M3.1-Flash", allow_fetch=False) == 1_000_000
    assert rates.resolve_context_window("openrouter/minimax/minimax-m3.1-flash", allow_fetch=False) == 1_048_576


def test_a_direct_m3_route_reads_the_window_its_vendor_documents(monkeypatch):
    """The same correction for MiniMax-M3, the CN shortlist's first model: both
    regional guides state 1,000,000 where OpenRouter files 1,048,576. A trim
    sized at the gateway figure would admit requests over the vendor's limit.
    """
    _patch_litellm_blind(monkeypatch)
    _seed_catalog(monkeypatch, {"minimax/minimax-m3": {"context_length": 1_048_576}})

    assert rates.resolve_context_window("minimax/MiniMax-M3", allow_fetch=False) == 1_000_000
    assert rates.resolve_context_window("minimax-cn-api/MiniMax-M3", allow_fetch=False) == 1_000_000
    assert rates.resolve_context_window("openrouter/minimax/minimax-m3", allow_fetch=False) == 1_048_576


def test_a_deployment_named_after_somebody_elses_model_still_reads_nothing(monkeypatch):
    """Why the door was shut in the first place, and why matching the vendor
    half rather than dropping it is what reopens it safely: a self-hosted
    ``hosted_vllm/qwen3-32b`` used to match OpenRouter's ``qwen/qwen3-32b``
    through the bare alias and was reported at another operator's window.
    """
    _patch_litellm_blind(monkeypatch)
    _seed_catalog(
        monkeypatch,
        {"qwen/qwen3-32b": {"context_length": 262_144}, "qwen3-32b": {"context_length": 262_144}},
    )

    assert rates.resolve_context_window("hosted_vllm/qwen3-32b", allow_fetch=False) is None
    assert rates.resolve_context_window("qwen3-32b", allow_fetch=False) is None, (
        "a bare id names no vendor, so nothing vouches for the row it happens to spell"
    )


def test_the_vendors_own_id_buys_a_window_and_not_a_price(monkeypatch):
    """A window is a fact about the model. A price is a fact about whose account
    serves it, and OpenRouter's is not the vendor's -- so only the window tier
    passes ``by_vendor``.
    """
    _patch_litellm_blind(monkeypatch)
    _seed_catalog(
        monkeypatch,
        {
            "deepseek/deepseek-v4-pro": {
                "context_length": 1_048_576,
                "pricing": {"prompt": "0.000001", "completion": "0.000002"},
            }
        },
    )

    assert rates._lookup_openrouter_entry("deepseek/deepseek-v4-pro", allow_fetch=False) is None
    assert rates._lookup_openrouter_entry("deepseek/deepseek-v4-pro", allow_fetch=False, by_vendor=True) is not None
    assert rates._try_openrouter_rates("deepseek/deepseek-v4-pro") is None


def test_dotted_variants_are_a_fallback_not_a_rewrite():
    """No digit boundary, nothing to try; and the exact key is always preferred,
    so a wrong guess can only ever degrade to the None it replaced."""
    assert rates._dotted_version_variants("openai/gpt-4o-mini") == []
    assert rates._dotted_version_variants("anthropic/claude-sonnet-4-5") == ["anthropic/claude-sonnet-4.5"]
    # Only digit-to-digit boundaries count: the hyphen in "x-1" joins a letter
    # to a digit and is left alone.
    assert rates._dotted_version_variants("x-1-2-3") == ["x-1.2-3", "x-1-2.3", "x-1.2.3"]


# --- The default window is a guess, and a guess is said out loud ------------------
#
# 2026-09-11: ``deepseek/deepseek-flash`` (DeepSeek's own id, 1,048,576 tokens) was
# in no catalogue, so trimming was sized against the 65,536 default -- one
# sixteenth of the window -- and nothing in raven's own output said so; only
# LiteLLM's DEBUG noise did. The fallback stays (a request has to be sized with
# something), but it is announced once per model, with the knob that pins it.


def _warning_sink():
    from loguru import logger

    lines: list[str] = []
    handle = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    return lines, handle


def test_falling_back_to_the_default_window_warns_once_per_model(monkeypatch):
    from loguru import logger

    _patch_litellm_blind(monkeypatch)
    monkeypatch.setattr(rates, "_DEFAULT_WINDOW_WARNED", set())
    lines, handle = _warning_sink()
    try:
        assert rates.effective_context_window("nobody/unmapped-model", None) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
        assert rates.effective_context_window("nobody/unmapped-model", None) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    finally:
        logger.remove(handle)

    mine = [line for line in lines if "nobody/unmapped-model" in line]
    assert len(mine) == 1
    assert "200,000" in mine[0]
    assert "agents.defaults.contextWindowTokens" in mine[0]


def test_a_pinned_window_is_not_a_fallback_and_says_nothing(monkeypatch):
    from loguru import logger

    _patch_litellm_blind(monkeypatch)
    monkeypatch.setattr(rates, "_DEFAULT_WINDOW_WARNED", set())
    lines, handle = _warning_sink()
    try:
        assert rates.effective_context_window("nobody/unmapped-model", 1_048_576) == 1_048_576
    finally:
        logger.remove(handle)

    assert not [line for line in lines if "nobody/unmapped-model" in line]


def test_the_cheap_tier_does_not_report_a_miss_the_next_call_may_fill(monkeypatch):
    """``allow_fetch=False`` answers from what is loaded; a None there is not the
    catalogues' verdict, so it is not announced as one."""
    from loguru import logger

    _patch_litellm_blind(monkeypatch)
    monkeypatch.setattr(rates, "_DEFAULT_WINDOW_WARNED", set())
    lines, handle = _warning_sink()
    try:
        rates.effective_context_window("nobody/unmapped-model", None, allow_fetch=False)
    finally:
        logger.remove(handle)

    assert not [line for line in lines if "nobody/unmapped-model" in line]


# ── offline context (rates_offline) ────────────────────────────────────


def test_offline_context_blocks_warm_and_lookups(monkeypatch):
    """Inside rates_offline(): no warm thread, no fetch, no rate ladder."""
    import threading

    called = threading.Event()
    monkeypatch.setattr(rates, "_fetch_openrouter_models", lambda **_k: called.set() or {})
    monkeypatch.setattr(rates, "_WARM_AT", 0.0)
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0)

    with rates.rates_offline():
        rates.warm_catalog_in_background()
        assert rates.token_rates("openrouter/openai/gpt-4o-mini") is None

    assert not called.wait(0.3)


def test_offline_context_does_not_leak(monkeypatch):
    """After the context exits, a normal turn's warm still fires its thread."""
    import threading

    called = threading.Event()
    monkeypatch.setattr(rates, "_fetch_openrouter_models", lambda **_k: called.set() or {})
    monkeypatch.setattr(rates, "_WARM_AT", 0.0)
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0)

    with rates.rates_offline():
        rates.warm_catalog_in_background()

    rates.warm_catalog_in_background()
    assert called.wait(5), "the warm thread should run normally outside the offline context"


def test_offline_fetch_entry_is_cache_only(monkeypatch):
    """Even a direct fetch call inside the context answers from cache only."""
    monkeypatch.setattr(rates, "_OPENROUTER_CACHE_TIME", 0.0)
    rates._OPENROUTER_CACHE.update({"m": {"pricing": {}}})

    def _boom(*_a, **_k):
        raise AssertionError("network fetch attempted inside rates_offline()")

    monkeypatch.setattr(rates.model_catalog_cache, "load", lambda: None)
    monkeypatch.setattr(rates.httpx, "get", _boom, raising=False)
    with rates.rates_offline():
        # The real implementation (conftest's autouse guard stubs the name).
        table = _REAL_FETCH()
    assert table == {"m": {"pricing": {}}}


@pytest.mark.parametrize("allow_fetch", [False, True])
def test_a_huggingface_id_is_never_handed_to_litellm_for_its_window(monkeypatch, allow_fetch):
    """The lookup that was supposed to read a table went to the network.

    LiteLLM resolves a huggingface id's window by fetching the repo's
    `config.json`, on every call and cached nowhere. Even where fetching is
    allowed, this driver is skipped: the id still carries its routing prefix,
    so the address is `huggingface.co/huggingface/<repo>`, which is not a repo.
    """
    from raven.providers import rates
    from raven.providers.wire import metadata_candidates

    model = "huggingface/deepseek-ai/DeepSeek-V4-Pro"
    assert any("huggingface" in c for c in metadata_candidates(model)), "the case needs a huggingface candidate"

    asked: list[str] = []

    class _Fake:
        @staticmethod
        def get_model_info(candidate: str) -> dict:
            asked.append(candidate)
            return {"max_input_tokens": 4096}

    monkeypatch.setattr(rates, "import_litellm", lambda: _Fake, raising=False)
    monkeypatch.setattr("raven.providers.litellm_setup.import_litellm", lambda: _Fake)
    monkeypatch.setattr(rates, "_table_entry", lambda _c: None)

    rates.resolve_context_window(model, allow_fetch=allow_fetch)

    assert not [c for c in asked if "huggingface" in c], f"handed over: {asked}"


def _serve_ollama(monkeypatch, window: int | None = None, *, payload: dict | None = None):
    """Point LiteLLM's Ollama driver at a real socket, and count the asks.

    A stand-in for the daemon rather than for the driver: ``litellm.utils``
    reaches the driver through ``OllamaModelInfo`` looked up on the module at call
    time, so a patched class attribute is answered by whichever stub is
    installed -- the suite's own offline guard among them -- and the request
    path this exercises is never entered. A socket on a loopback port is the
    only layer both sides agree on, and it is what the driver's own
    ``OLLAMA_API_BASE`` lookup reads.
    """
    import http.server
    import threading

    hits: list[str] = []
    body = payload if payload is not None else {"model_info": {"llama.context_length": window}}

    class _Daemon(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 -- the name http.server dispatches on
            length = int(self.headers.get("content-length") or 0)
            self.rfile.read(length)
            hits.append(self.path)
            answer = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):  # keep the suite's output clean
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Daemon)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OLLAMA_API_BASE", f"http://127.0.0.1:{server.server_address[1]}")
    # Every call starts with nothing learned, so a second call inside one test
    # -- a daemon that failed, then one that answers -- is a fresh ask. LiteLLM
    # memoizes its own answer too, and that one is keyed by id alone, so a stand-in
    # server serving different bytes for the same id has to clear both.
    import litellm

    litellm.get_model_info.cache_clear()
    rates.reset_openrouter_cache()
    # The suite's offline guard stubs this class attribute, and ``litellm.utils``
    # reads the class at call time, so a socket is not enough on its own: the
    # stub has to be lifted for the driver to send anything at all. Restored by
    # the same fixture that installed it.
    from litellm.llms.ollama.common_utils import OllamaModelInfo

    monkeypatch.setattr(OllamaModelInfo, "get_model_info", _REAL_OLLAMA_INFO)
    if _REAL_OLLAMA_LOOKUP_INFO is not None:
        monkeypatch.setattr(OllamaModelInfo, "look_up_model_info", _REAL_OLLAMA_LOOKUP_INFO)
    return hits


def _capture_chat(monkeypatch):
    """Record what a built adapter hands LiteLLM for one non-streamed call.

    The request path's own merge is what decides the id, address and driver, so
    a window test that reasons about them asserts the kwargs here rather than
    reading the adapter's fields. Returns the list the fake appends to.
    """
    from unittest.mock import MagicMock

    seen: list[dict] = []

    async def fake_acompletion(**kwargs):
        seen.append(kwargs)
        message = MagicMock(content="ok", tool_calls=None)
        return MagicMock(choices=[MagicMock(message=message, finish_reason="stop")], usage=None)

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    return seen


def _capture_stream(monkeypatch):
    """Record what a built adapter hands LiteLLM for one streamed call."""
    from unittest.mock import MagicMock

    seen: list[dict] = []

    async def fake_acompletion(**kwargs):
        seen.append(kwargs)

        async def chunks():
            delta = MagicMock(content="ok", tool_calls=None, reasoning_content=None, refusal=None)
            choice = MagicMock(delta=delta, finish_reason=None, index=0)
            yield MagicMock(choices=[choice], usage=None, provider=None)

        return chunks()

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    return seen


def test_a_window_the_endpoint_reported_answers_a_later_cache_only_read(monkeypatch):
    """The reading turn asks the daemon and cannot reuse the answer; the writing turn can.

    A window resolved on a caller that is allowed to fetch has to reach the
    daemon. Throwing the answer away left the binding -- which resolves
    cache-only, inside the turn, on the event loop -- on the 200000-token
    fallback for a model the daemon had just reported as 8192, on every
    iteration, for the life of the process.

    Keyed by wire spelling: a window learned through ``ollama_chat/`` is also
    available through ``ollama/`` and the stored ``ollama-chat/`` spelling.
    """
    hits = _serve_ollama(monkeypatch, 8192)

    assert rates.resolve_context_window("ollama_chat/qwen2.5", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    assert rates._endpoint_memo("ollama-chat/qwen2.5") == (8192, None)
    assert rates.resolve_context_window("ollama-chat/qwen2.5", allow_fetch=False) == 8192
    assert rates.resolve_context_window("ollama/qwen2.5", allow_fetch=False) == 8192
    assert hits == ["/api/show"], "the later reads were answered without another request"

    # The ceiling is deliberately not remembered as the window. A daemon reports
    # one number for both fields, and a row whose ceiling equals its window is
    # one ``_trustworthy_ceiling`` rejects -- it is a window filed twice, not an
    # output ceiling. The memo retains the input window by itself.
    assert rates.declared_max_output_tokens("ollama/qwen2.5", allow_fetch=False) is None
    assert send_max_tokens("ollama/qwen2.5", pinned=None, allow_fetch=False) is None


def test_a_configured_ollama_model_learns_its_window_and_reuses_it_without_fetching(monkeypatch):
    """Follow the stored id through the daemon and a later cache-only read.

    This binding's provider is a bare stand-in: it names no address, so the
    binding's own read stays on the id-keyed tiers and the daemon's answer is
    not pre-filled. A provider that names the address the probe dialled does
    adopt it -- the fixed single endpoint case is covered below.
    """
    from unittest.mock import Mock

    from raven.providers.base import LLMProvider
    from raven.providers.binding import ModelBinding
    from raven.providers.wire import stored_model_id

    model = stored_model_id("ollama_chat", "qwen2.5")
    assert model == "ollama-chat/qwen2.5"
    hits = _serve_ollama(monkeypatch, 8192)
    binding = ModelBinding(provider=Mock(spec=LLMProvider), model=model)

    assert rates.resolve_context_window(model, allow_fetch=False) is None
    assert rates.declared_max_output_tokens(model, allow_fetch=False) is None
    assert binding.context_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert hits == []

    assert rates.resolve_context_window(model, allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    assert rates.resolve_context_window(model, allow_fetch=False) == 8192
    assert rates.declared_max_output_tokens(model, allow_fetch=False) is None
    assert send_max_tokens(model, pinned=None, allow_fetch=False) is None
    assert binding.context_window == rates.DEFAULT_CONTEXT_WINDOW_TOKENS, "the instance's answer is not pre-filled"
    assert hits == ["/api/show"], "the cache-only lookups reused the first answer and asked nothing again"


def test_a_local_ollama_binding_keeps_the_stored_key_for_its_window(monkeypatch):
    """The id a request carries is not the id its window is filed under.

    ``wire_model`` sends ``ollama/<name>`` through ``ollama_chat/``, which is the
    spelling LiteLLM routes on -- but its table files the completion route under
    ``ollama/``, and this module keeps the two keys apart on purpose. Rebuilding
    the window key from the request id lost the row, so a built local provider's
    binding fell to the placeholder while the stored id had a real window.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider

    model = "ollama/raven-local-window"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {"ollama_chat": {"apiBase": "http://127.0.0.1:11434", "models": [model]}},
        }
    )
    provider = make_provider(config)
    assert provider.wire_route(model)[0] == "ollama_chat/raven-local-window"

    _patch_table(monkeypatch, {"ollama/raven-local-window": {"max_input_tokens": 16384}})
    monkeypatch.setattr(rates, "relay_active", lambda: False)

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == 16384
    assert binding.__dict__.get("_context_window") == 16384


def test_a_daemon_that_did_not_answer_teaches_nothing(monkeypatch):
    """A failure is not a window, and must not be remembered as one.

    LiteLLM reports an unreachable ``/api/show`` as a row whose every field is
    null. Remembering that row would answer the fallback for the life of the
    process -- the one state a daemon that comes up a minute later cannot
    correct.
    """
    _serve_ollama(monkeypatch, payload={})

    assert rates.resolve_context_window("ollama_chat/qwen2.5", allow_fetch=True) is None
    assert rates.resolve_context_window("ollama/qwen2.5", allow_fetch=False) is None
    assert rates._ENDPOINT_WINDOWS == {}, "nothing was learned, so nothing was kept"

    hits = _serve_ollama(monkeypatch, 8192)
    assert rates.resolve_context_window("ollama_chat/qwen2.5", allow_fetch=True) == 8192
    assert rates.resolve_context_window("ollama_chat/qwen2.5", allow_fetch=False) == 8192
    assert hits == ["/api/show"]


def test_the_endpoint_memo_goes_with_the_catalogue_cache(monkeypatch):
    """One reset for the process's model facts, so a test cannot inherit one.

    The memo is process-wide, like the catalogue it sits beside, and the same
    ``reset_openrouter_cache`` the suite already calls between tests is what
    clears it -- a second reset for callers to remember would be the one that
    gets forgotten.
    """
    _serve_ollama(monkeypatch, 8192)

    assert rates.resolve_context_window("ollama_chat/qwen2.5", allow_fetch=True) == 8192
    assert rates._ENDPOINT_WINDOWS

    rates.reset_openrouter_cache()
    assert rates._ENDPOINT_WINDOWS == {}


def test_a_probe_answer_belongs_to_the_daemon_that_answered(monkeypatch):
    """The memo is about one instance, not about the id alone.

    A wake-up probe of the default daemon reports 8192. A section pointing at a
    different port serves the same model name, and its window is not that
    answer. With no table row of its own, using the memo would show 8192 while
    the fallback shows the truth: the id alone cannot adopt another instance's
    figure. The section is the same kind of local route as the one that does
    adopt -- so what this turn turns on is the address, not the route.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    _serve_ollama(monkeypatch, 8192)
    assert rates.resolve_context_window("ollama_chat/other-instance-model", allow_fetch=True) == 8192

    model = "ollama/other-instance-model"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {"ollama_chat": {"apiBase": "http://127.0.0.1:11435", "models": [model]}},
        }
    )
    provider = make_provider(config)
    assert provider.api_base == "http://127.0.0.1:11435"
    binding = ModelBinding(provider=provider, model=model)

    assert rates._endpoint_memo(model) == (8192, None), "the probe's answer exists"
    declared = request_route(config, model)
    assert declared is not None and declared.api_base != os.environ["OLLAMA_API_BASE"], "a different daemon"

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS


def test_a_binding_adopts_the_window_of_the_address_its_request_reaches(monkeypatch):
    """A fixed single endpoint is sized by its daemon's report, as before.

    The probe answered 8192 for the default instance and this section sends to
    that same address, so the report is a fact about the request this turn
    makes. The binding's read names the address its provider carries and adopts
    the figure without asking anything again.

    The section's spec is the premise: ``find_gateway`` answers one for a local
    deployment too, and only ``is_gateway`` says whether the id is re-filed
    under another vendor's row. If Ollama were ever classified as a gateway,
    this test would be asking for a number the request does not travel to.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    assert rates.resolve_context_window("ollama_chat/same-instance-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    model = "ollama/same-instance-model"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
        }
    )
    declared = request_route(config, model)
    assert declared is not None and declared.gateway is not None, "a local section states a spec"
    assert declared.gateway.is_local and not declared.gateway.is_gateway, "served locally, not re-filed"
    assert declared.api_base == base, "and it names the address the request carries"

    provider = make_provider(config)
    binding = ModelBinding(provider=provider, model=model)

    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "the same daemon's figure sizes the turn"
    assert rates.resolve_context_window("ollama_chat/same-instance-model", allow_fetch=False) == 8192
    assert hits == ["/api/show"], "the binding asked nothing; the probe's answer was reused"


def test_a_gateway_at_the_probed_address_still_keeps_the_id_keyed_answer(monkeypatch):
    """A gateway re-files the id, so the daemon's figure is not its window.

    The section's address is exactly the one the probe dialled, so a rule that
    compared addresses alone would adopt 8192 here. The driver decides it
    instead: a gateway sends the id under its own vendor spelling, and that row
    -- not the endpoint daemon that answered -- is what sizes a request through
    it. The cold declaration therefore names no address, and the turn keeps the
    id-keyed answer and the fallback.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import request_route
    from raven.providers.resolving_provider import ResolvingProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-gateway-same-address-model"
    assert rates.resolve_context_window("ollama_chat/raven-gateway-same-address-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "custom"}},
            "providers": {"custom": {"apiBase": base, "apiKey": "sk-custom-test", "models": [model]}},
        }
    )
    declared = request_route(config, model)
    assert declared is not None and declared.gateway is not None and declared.gateway.is_gateway
    assert declared.api_base is None, "cold: the route's driver is not the probe's"

    provider = ResolvingProvider(config)
    binding = ModelBinding(provider=provider, model=model)

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "a gateway's turn is not sized by the endpoint daemon"
    assert rates._endpoint_memo(model) == (8192, None), "the daemon's answer exists and was not read"
    assert hits == ["/api/show"], "the binding asked nothing"


def test_a_local_section_reads_the_documented_figure_for_a_model_it_serves():
    """A local deployment is a direct route for this table too.

    A local section keeps the stored id (``_metadata_model``), and the model it
    serves is that vendor's model. The documented tier therefore answers here as
    it did before this branch, and it answers before the static table: the read
    contacts no daemon, builds nothing, and does not depend on which row a pinned
    LiteLLM happens to ship. Classifying the section as a gateway would instead
    drop the route to the id-keyed fallback, which is the 200,000 this change is
    about.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import request_route
    from raven.providers.resolving_provider import ResolvingProvider

    model = "minimax/MiniMax-M3.1-Flash"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "hosted_vllm"}},
            "providers": {"hosted_vllm": {"apiBase": "http://127.0.0.1:8000/v1", "models": [model]}},
        }
    )
    declared = request_route(config, model)
    assert declared is not None and declared.gateway is not None
    assert declared.gateway.is_local and not declared.gateway.is_gateway, "served locally, not re-filed"

    provider = ResolvingProvider(config)
    binding = ModelBinding(provider=provider, model=model)

    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert binding.__dict__.get("_context_window") == 1_000_000, "the documented row is retained"


def test_a_resolving_provider_adopts_the_window_its_picked_adapter_reaches(monkeypatch):
    """The production gateway wrapper names the address through its own pick.

    ``ResolvingProvider`` carries no address of its own, but it picks one
    adapter per call and that adapter declares the section's single address, so
    the read can tie a probe's answer to the request. This section sends to the
    address the probe dialled, and the turn is sized by its daemon's figure
    without building or asking anything again.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.resolving_provider import ResolvingProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-gateway-window-model"

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
        }
    )

    assert rates.resolve_context_window("ollama_chat/raven-gateway-window-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    provider = ResolvingProvider(config)
    assert provider.api_base is None, "the wrapper's own field names no daemon; its pick does"
    binding = ModelBinding(provider=provider, model=model)

    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192
    assert hits == ["/api/show"], "the binding asked nothing"


def test_a_resolving_provider_keeps_one_window_when_the_section_address_moves(monkeypatch):
    """The id-keyed window follows the id; the address only moves its identity.

    The section's address moves to another daemon -- what a credentials refresh
    adopts -- and the same model is served there. The figure this binding
    retains is the table's row for that id, so both turns are sized by the same
    number. The address the request carries is part of the retained route, so
    the key moves with it: a figure a daemon reported at the old address cannot
    be reused for the new one. Neither read asks a daemon.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.resolving_provider import ResolvingProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-gateway-moved-model"
    _patch_table(monkeypatch, {"ollama/raven-gateway-moved-model": {"max_input_tokens": 16_384}})
    monkeypatch.setattr(rates, "relay_active", lambda: False)

    def config_for(address: str):
        return Config.model_validate(
            {
                "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
                "providers": {"ollama_chat": {"apiBase": address, "models": [model]}},
            }
        )

    provider = ResolvingProvider(config_for(base))
    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == 16_384
    key = binding.__dict__.get("_context_window_route")
    assert key is not None and key[0] == "ollama/raven-gateway-moved-model", "the id the table is filed under"
    assert len(key) == 3, "the address this request carries is part of the identity"

    # The swap ``ResolvingProvider._refresh_credentials`` makes when the live
    # config moved: adopt the new config and drop the adapters built from the
    # old one.
    provider._config = config_for("http://127.0.0.1:11435")
    provider._by_vendor.clear()
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    assert asyncio.run(binding.ensure_context_window()) == 16_384
    assert binding.__dict__.get("_context_window") == 16_384
    moved = binding.__dict__.get("_context_window_route")
    assert moved is not None and moved[:2] == key[:2] and moved != key, "the address moved with the request"
    assert hits == [], "neither read asks a daemon: the table answered both"


def test_an_endpoint_that_overrides_the_flat_address_is_sized_by_the_id(monkeypatch):
    """An endpoint's own address does not make its daemon's report a turn window.

    ``Config.get_api_base`` reads the flat field (or the registry default), so a
    section whose one endpoint names another ``apiBase`` sends somewhere the
    flat field does not name. Neither address decides this turn's window: a
    probe of the flat daemon is not consumed, and the id-keyed answer sizes the
    request without knowing which of the two the build will reach.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.resolving_provider import ResolvingProvider

    hits = _serve_ollama(monkeypatch, 8192)
    probed = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-endpoint-override-model"
    other = "http://127.0.0.1:11435"

    assert rates.resolve_context_window("ollama_chat/raven-endpoint-override-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {
                "ollama_chat": {
                    "apiBase": probed,
                    "endpoints": [{"label": "other", "apiBase": other, "apiKey": "fake-endpoint-key"}],
                    "models": [model],
                }
            },
        }
    )
    provider = ResolvingProvider(config)
    binding = ModelBinding(provider=provider, model=model)

    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "no instance's figure may be retained"
    assert rates.resolve_context_window(model, allow_fetch=False) == 8192
    assert hits == ["/api/show"], "the other daemon was neither probed nor the one whose answer was read"


def test_a_rotor_over_two_daemons_is_sized_by_the_id_not_either_probe(monkeypatch):
    """Rotation across two Ollama addresses is one route and one window.

    Both endpoints are direct local routes for the same id, so the section
    states a route -- but the rotor names no address, because rotation may
    answer from either daemon. One of the two endpoints is the daemon the probe
    answered, so a cached figure really is available for this very section;
    it still must not size the turn, since the next request may go to the other
    one. The id-keyed figure answers instead, and the first endpoint's address
    does not stand for the group.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    probed = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-rotor-window-model"
    # The build exports a local section's key; pin the name so the run does not
    # inherit this test's synthetic one.
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    # The default daemon answers first, so a value exists that could be
    # mistaken for this section's.
    assert rates.resolve_context_window("ollama_chat/raven-rotor-window-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]
    assert rates._endpoint_memo(model) == (8192, None), "the first endpoint's address has a figure"

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {
                "ollama_chat": {
                    "models": [model],
                    "endpoints": [
                        {"label": "one", "apiBase": probed, "apiKey": "fake-one"},
                        {"label": "two", "apiBase": "http://127.0.0.1:11436", "apiKey": "fake-two"},
                    ],
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None, "one route for the section"
    assert cold.api_base is None, "but two servers behind it, so no one address cold"
    provider = make_provider(config)
    assert provider.wire_route(model) is not None, "two instances of one route"

    binding = ModelBinding(provider=provider, model=model)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "neither instance's figure is a turn window"
    assert provider.window_api_base(model) is None, "the rotor names no one address for the group"
    assert rates.resolve_context_window("ollama_chat/raven-rotor-window-model", allow_fetch=False) == 8192
    assert hits == ["/api/show"], "the section neither probed an endpoint nor read the learned answer"


def test_a_rotor_over_one_daemon_keeps_the_identity_its_cold_route_states(monkeypatch):
    """Several keys for one Ollama service are one address, before and after the build.

    ``apiKeyList`` against one ``apiBase`` builds a rotor, and the factory's cold
    declaration already reports that single address for it. The built rotor has
    to answer the same, or the turn would be sized by the daemon's report only
    until the provider is built and by the 200,000 placeholder afterwards --
    a fixed configuration, not a hot edit. Nothing is probed or built here: the
    address is read off the endpoints the rotor already holds.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-shared-daemon-model"
    # The build exports a local section's key; pin the name so the run does not
    # inherit this test's synthetic one.
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-shared-daemon-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {
                "ollama_chat": {
                    "apiBase": base,
                    "apiKeyList": ["shared-one", "shared-two"],
                    "models": [model],
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.is_local and not cold.gateway.is_gateway, "served locally, not re-filed"
    assert cold.api_base == base, "cold: both keys reach one address"

    provider = make_provider(config)
    assert provider.wire_route(model) is not None, "one route for the whole rotor"
    assert provider.window_api_base(model) == base, "built: the address the cold route stated"

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "the same daemon's figure sizes the turn"
    assert hits == ["/api/show"], "the rotor asked no daemon"


def test_one_daemon_written_two_ways_is_one_address_before_and_after_the_build(monkeypatch):
    """A trailing slash does not make a second server of one Ollama instance.

    Both endpoints send to the address the probe answered, one written with the
    trailing slash LiteLLM itself strips. The cold declaration and the built
    rotor have to reach the same verdict the window memo's lookup already does,
    or a fixed configuration would drop its known 8,192 and stay on the
    placeholder. The address the request carries is not rewritten: the
    declaration reports an endpoint's own spelling, and nothing here adds a
    probe.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.endpoints import address_identity
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-two-spellings-model"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-two-spellings-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {
                "ollama_chat": {
                    "models": [model],
                    "endpoints": [
                        {"label": "bare", "apiBase": base, "apiKey": "spelled-one"},
                        {"label": "slashed", "apiBase": f"{base}/", "apiKey": "spelled-two"},
                    ],
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.is_local and not cold.gateway.is_gateway
    assert cold.api_base in (base, f"{base}/"), "a real endpoint spelling, not the normalised one"
    assert address_identity(cold.api_base) == address_identity(base), "cold: one server"

    provider = make_provider(config)
    built_base = provider.window_api_base(model)
    assert built_base is not None, "built: the group is one server"
    assert address_identity(built_base) == address_identity(base)

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "the daemon's figure sizes the turn"
    assert hits == ["/api/show"], "neither read asks a daemon"


def test_a_native_wire_at_another_path_does_not_take_the_daemons_window(monkeypatch):
    """The Responses client keeps the path its base was written with.

    It appends ``/responses`` to the base exactly as written, so a section at
    ``<daemon>/api/chat`` sends to ``/api/chat/responses`` -- a request path the
    window probe never dialled. The memo still holds the daemon's 8,192 for this
    id; reading it here would size a request that daemon never answered. The
    driver rule already refuses this wire at any path; this test keeps the path
    half explicit, so neither half can regress alone.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-native-path-model"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-native-path-model", allow_fetch=True) == 8192
    assert rates._endpoint_memo(model) == (8192, None)
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {
                "ollama_chat": {
                    "apiBase": f"{base}/api/chat",
                    "apiKey": "native-path-key",
                    "protocol": "responses",
                    "models": [model],
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None, "one route for the section"
    assert cold.gateway.is_local and not cold.gateway.is_gateway
    assert cold.api_base is None, "a path this wire keeps is not the probed instance"

    provider = make_provider(config)
    assert provider.window_api_base(model) is None, "built: the cold verdict, not a comparison"

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "another path's figure is not a turn window"
    assert rates._endpoint_memo(model) == (8192, None), "the figure exists and was not read"
    assert hits == ["/api/show"], "neither read asked a daemon"


def test_a_native_rotor_keeps_the_id_keyed_window_when_one_path_differs(monkeypatch):
    """One daemon written two ways is one instance over chat and two paths native.

    ``<daemon>`` and ``<daemon>/api/chat`` reach one request base through the
    Ollama driver, which drops the suffix, and two request bases through
    Responses (``/responses`` and ``/api/chat/responses``). The group therefore
    confirms no probed instance, cold or built, and the known 8,192 stays on
    hand unread rather than sizing one path with the other's figure.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-native-rotor-model"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-native-rotor-model", allow_fetch=True) == 8192
    assert rates._endpoint_memo(model) == (8192, None)
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {
                "ollama_chat": {
                    "protocol": "responses",
                    "models": [model],
                    "endpoints": [
                        {"label": "bare", "apiBase": base, "apiKey": "native-bare"},
                        {"label": "path", "apiBase": f"{base}/api/chat", "apiKey": "native-path"},
                    ],
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None, "one route for the section"
    assert cold.api_base is None, "cold: the group does not name one confirmed instance"

    provider = make_provider(config)
    assert provider.wire_route(model) is not None, "one route for the whole rotor"
    assert provider.window_api_base(model) is None, "built: the cold verdict"

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "neither path's figure sizes the turn"
    assert rates._endpoint_memo(model) == (8192, None), "the figure exists and was not read"
    assert hits == ["/api/show"], "the rotor asked no daemon"


def test_a_native_wire_at_the_daemons_bare_address_still_keeps_the_id_keyed_window(monkeypatch):
    """A trailing slash does not make the Responses client the probe's driver.

    The memo holds what the Ollama driver answered at ``<daemon>``. A Responses
    section at that same bare address (with or without the slash both clients
    strip) is still a different driver, so it may not take the figure: the cold
    declaration, the built rotor and the turn's own read all keep 200,000 even
    though the address compares equal. This is the driver half of the rule; the
    ``/api/...`` test beside it is the path half.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-native-slashed-model"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-native-slashed-model", allow_fetch=True) == 8192
    assert rates._endpoint_memo(model) == (8192, None)
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {
                "ollama_chat": {
                    "protocol": "responses",
                    "models": [model],
                    "endpoints": [
                        {"label": "bare", "apiBase": base, "apiKey": "native-slash-one"},
                        {"label": "slashed", "apiBase": f"{base}/", "apiKey": "native-slash-two"},
                    ],
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.api_base is None, "cold: not the driver the probe travelled"

    provider = make_provider(config)
    assert provider.window_api_base(model) is None, "built: the same verdict"

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "another driver's figure is not a turn window"
    assert rates._endpoint_memo(model) == (8192, None), "the figure exists and was not read"
    assert hits == ["/api/show"], "neither read asks a daemon"


def test_a_fixed_ollama_section_keeps_its_daemons_window_cold_and_built(monkeypatch):
    """The one route the memo belongs to: one address, one daemon, both states.

    The section resolves to the ``ollama_chat`` spec -- the same answer the
    request path builds the wire id's prefix from -- and its single endpoint is
    the address the probe dialled. The cold declaration names that address, the
    built adapter names it again, and one binding is sized by the daemon's 8,192
    before and after that binding's own build, without a second ask.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.base import GenerationSettings
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route
    from raven.providers.lazy import LazyProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-cold-warm-daemon-model"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-cold-warm-daemon-model", allow_fetch=True) == 8192
    assert rates._endpoint_memo(model) == (8192, None)
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.name == "ollama_chat", "the spec the wire id is prefixed from"
    assert cold.api_base == base, "cold: the daemon the probe dialled"

    built = make_provider(config)
    assert built.wire_route(model) is not None
    assert built.window_api_base(model) == base, "built: the same address"

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)
    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "the daemon's figure sizes the cold turn"

    lazy._built()
    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "and the built turn, on the same binding"
    assert hits == ["/api/show"], "neither state asked the daemon again"


def test_only_proven_generation_parameters_keep_a_request_confirmed():
    """The predicate refuses anything that is not a proven body option.

    Routing keys are refused by name; an unknown key is refused too, because
    LiteLLM folds unknown top-level kwargs into the request body and this repo
    cannot rule out that one of them changes what is asked. A matching entry
    made only of generation parameters leaves the request confirmed.
    """
    from raven.providers.base import override_may_change_identity

    wire = "ollama_chat/raven-predicate-model"
    assert override_may_change_identity({"raven-predicate": {"temperature": 0.2, "max_tokens": 8}}, wire) is False
    assert override_may_change_identity({"raven-predicate": {}}, wire) is False
    assert override_may_change_identity({"other-model": {"model": "x"}}, wire) is False
    assert override_may_change_identity(None, wire) is False
    # Matched against the wire id, exactly as the builder does. A pattern in the
    # stored spelling ("ollama/x") is not a substring of "ollama_chat/x", so the
    # request path never applies it and it does not suppress reuse.
    assert override_may_change_identity({"ollama/x": {"model": "y"}}, "ollama_chat/x") is False
    for key, value in (
        ("model", "x"),
        ("api_base", "http://127.0.0.1:9/v1"),
        ("base_url", "http://127.0.0.1:9/v1"),
        ("custom_llm_provider", "openai"),
        ("deployment_id", "some-deployment"),
        ("extra_body", {"model": "x"}),
        ("repetition_penalty", 1.05),
    ):
        assert override_may_change_identity({"raven-predicate": {key: value}}, wire) is True, key


def test_no_shipped_override_table_changes_the_request_identity():
    """The registry's own table stays inside the proven-neutral set.

    ``_apply_model_overrides`` applies a registry entry before the config
    dictionary, and the window read only inspects the config one. That is sound
    while every shipped entry is a generation parameter -- a registry entry that
    named ``model`` or ``base_url`` would move the request behind the read's
    back.
    """
    from raven.providers.base import override_may_change_identity
    from raven.providers.registry import PROVIDERS

    offenders = []
    for spec in PROVIDERS:
        for pattern, entry in spec.model_overrides:
            if override_may_change_identity({pattern: entry}, pattern):
                offenders.append((spec.name, pattern))
    assert not offenders, f"a registry override changes the request identity: {offenders}"


def test_a_plain_generation_override_keeps_the_daemons_window_cold_and_built(monkeypatch):
    """A body-only override leaves the probed identity in place on both paths.

    The section is the same fixed Ollama route as the unobserved case: one
    address, one daemon, one model. The matching entry carries temperature and
    max_tokens, which reach the request body and change neither the id nor the
    address nor the driver, so the cold declaration, the built adapter, and one
    binding before and after its build all keep the daemon's 8,192 -- and the
    kwargs each send path hands LiteLLM are asserted alongside, so the reuse is
    tied to the parameters that actually go out.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.base import GenerationSettings
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route
    from raven.providers.lazy import LazyProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-plain-override-model"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-plain-override-model", allow_fetch=True) == 8192
    assert rates._endpoint_memo(model) == (8192, None)
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "provider": "ollama_chat",
                    "modelOverrides": {"raven-plain-override-model": {"temperature": 0.2, "max_tokens": 64}},
                }
            },
            "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.name == "ollama_chat"
    assert cold.api_base == base, "cold: a body-only override keeps the daemon"

    built = make_provider(config)
    assert built.window_api_base(model) == base, "built: the same address"

    seen = _capture_chat(monkeypatch)
    asyncio.run(built.chat(messages=[{"role": "user", "content": "hi"}]))
    assert seen[0]["model"] == built.wire_model_id(model), "the id is unchanged"
    assert seen[0]["api_base"] == base, "the address is unchanged"
    assert seen[0]["temperature"] == 0.2
    assert seen[0]["max_tokens"] == 64

    streamed = _capture_stream(monkeypatch)

    async def read_one():
        stream = built.chat_stream(messages=[{"role": "user", "content": "hi"}])
        await stream.__anext__()
        await stream.aclose()

    asyncio.run(read_one())
    assert streamed[0]["model"] == built.wire_model_id(model)
    assert streamed[0]["api_base"] == base
    assert streamed[0]["temperature"] == 0.2
    assert streamed[0]["max_tokens"] == 64

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)
    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "the daemon's figure sizes the cold turn"

    lazy._built()
    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "and the built turn, on the same binding"
    assert hits == ["/api/show"], "neither state asked the daemon again"


def test_a_model_override_that_renames_the_request_keeps_the_id_keyed_window(monkeypatch):
    """A matched override can send another model id, so the memo is not read.

    The probe filed 8,192 for the binding's id at this daemon, and a synthetic
    second figure of 4,096 for the id the override actually sends -- with the
    two distinguishable, neither may size the turn, because this module cannot
    confirm which id goes out. The request path's own merge is proven in
    ``test_litellm_provider_model_overrides`` (chat and streaming both replace
    ``model``); this test holds the window read to refusing the instance value.
    One binding is checked before and after its build, and the id-keyed
    placeholder answers both times.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.base import GenerationSettings
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route
    from raven.providers.lazy import LazyProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-override-a-model"
    renamed = "ollama/raven-override-b-model"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-override-a-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]
    # Filed the way a probe of that id would file it, under the daemon's
    # address: a read that silently followed the override's id would answer
    # 4,096, and one that ignored the override 8,192.
    rates._remember_endpoint(renamed, window=4096, ceiling=None)
    assert rates._endpoint_memo(model) == (8192, None)
    assert rates._endpoint_memo(renamed) == (4096, None)

    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "provider": "ollama_chat",
                    "modelOverrides": {"raven-override-a-model": {"model": renamed}},
                }
            },
            "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.name == "ollama_chat"
    assert cold.api_base is None, "cold: a matched override may rename the request"

    built = make_provider(config)
    assert built.model_overrides, "the built adapter carries the section's overrides"
    assert built.window_api_base(model) is None, "built: the same verdict"

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "no unconfirmed id's memo may size the turn"

    lazy._built()
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "and the built turn keeps the placeholder"
    assert rates._endpoint_memo(model) == (8192, None), "the binding id's figure exists"
    assert rates._endpoint_memo(renamed) == (4096, None), "and so does the sent id's"
    assert hits == ["/api/show"], "neither read asked a daemon"


def test_a_shorter_routing_override_does_not_veto_the_daemons_window(monkeypatch):
    """Only the longest matching entry is in effect on both send paths.

    The shorter entry names another model and another address; the longer one
    carries a body-only temperature. The LiteLLM chat and streaming builders
    both apply the longer entry alone, so the request still asks the same id at
    the same address -- and the cold declaration, the built adapter and one
    binding before and after its build keep the daemon's figure.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.base import GenerationSettings
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route
    from raven.providers.lazy import LazyProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-overlap-model"
    renamed = "ollama/raven-overlap-other"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-overlap-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    overrides = {
        "raven-overlap": {"model": renamed, "base_url": "http://127.0.0.1:9/v1"},
        "raven-overlap-model": {"temperature": 0.2},
    }
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "provider": "ollama_chat",
                    "modelOverrides": overrides,
                }
            },
            "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.name == "ollama_chat"
    assert cold.api_base == base, "cold: the shorter entry does not win"
    assert cold.identity_unconfirmed is False

    built = make_provider(config)
    assert built.window_api_base(model) == base, "built: the same address"
    assert built.window_identity_confirmed(model) is True

    seen = _capture_chat(monkeypatch)
    asyncio.run(built.chat(messages=[{"role": "user", "content": "hi"}]))
    assert seen[0]["model"] == built.wire_model_id(model), "the winning entry leaves the id alone"
    assert seen[0]["api_base"] == base, "and the address"
    assert "base_url" not in seen[0], "the shorter routing entry is not applied"
    assert seen[0]["temperature"] == 0.2

    streamed = _capture_stream(monkeypatch)

    async def read_one():
        stream = built.chat_stream(messages=[{"role": "user", "content": "hi"}])
        await stream.__anext__()
        await stream.aclose()

    asyncio.run(read_one())
    assert streamed[0]["model"] == built.wire_model_id(model)
    assert streamed[0]["api_base"] == base
    assert "base_url" not in streamed[0]
    assert streamed[0]["temperature"] == 0.2

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)
    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "the daemon's figure sizes the cold turn"

    lazy._built()
    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "and the built turn, on the same binding"
    assert hits == ["/api/show"], "neither state asked the daemon again"


def test_the_longest_routing_override_makes_the_route_provisional(monkeypatch):
    """The winner renames the request, so nothing resolved from the stored id is kept.

    Negative of the overlap above: the shorter entry is body-only and the
    longer one replaces the model id. The request path sends the renamed id, and
    the window read treats the stored id's route as unconfirmed even though the
    daemon's figure exists.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.base import GenerationSettings
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route
    from raven.providers.lazy import LazyProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-overlap-model"
    renamed = "ollama/raven-overlap-other"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-overlap-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    overrides = {
        "raven-overlap": {"temperature": 0.2},
        "raven-overlap-model": {"model": renamed},
    }
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "provider": "ollama_chat",
                    "modelOverrides": overrides,
                }
            },
            "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.name == "ollama_chat"
    assert cold.api_base is None, "cold: the winning entry may rename the request"
    assert cold.identity_unconfirmed is True

    built = make_provider(config)
    assert built.window_api_base(model) is None, "built: the same verdict"
    assert built.window_identity_confirmed(model) is False

    seen = _capture_chat(monkeypatch)
    asyncio.run(built.chat(messages=[{"role": "user", "content": "hi"}]))
    assert seen[0]["model"] == renamed, "the request path still sends what the winner names"

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "no unconfirmed id's memo may size the turn"

    lazy._built()
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "and the built turn keeps the placeholder"
    assert hits == ["/api/show"], "neither read asked a daemon"


def test_a_renaming_override_does_not_retain_the_stored_ids_documented_window(monkeypatch):
    """A documented row of the pre-override model is not a confirmed window.

    The direct MiniMax binding documents 1,000,000 tokens. A winning override
    renames the request, so the read may size this operation from the id-keyed
    rows but must not keep the stored id's figure; a later turn resolves again
    instead of treating the old row as the renamed request's window.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.base import GenerationSettings
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import request_route
    from raven.providers.lazy import LazyProvider
    from raven.providers.litellm_provider import LiteLLMProvider

    model = "minimax/MiniMax-M3.1-Flash"
    renamed = "minimax/raven-override-smaller"
    assert rates.documented_context_window(model) == 1_000_000

    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "provider": "minimax",
                    "modelOverrides": {"MiniMax-M3.1-Flash": {"model": renamed}},
                }
            },
            "providers": {"minimax": {"apiKey": "test"}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is None
    assert cold.identity_unconfirmed is True

    built = LiteLLMProvider(
        api_key="test",
        api_base="https://api.minimax.io/v1",
        default_model=model,
        provider_name="custom",
        model_overrides={"MiniMax-M3.1-Flash": {"model": renamed}},
    )
    assert built.window_identity_confirmed(model) is False
    assert built.window_route(model) == (None, None)

    answer = rates.resolve_binding_context_window(model, built)
    assert answer[1] is False, "the documented row is not a retained answer"
    assert answer[2] is None, "and the stored id's route is not the request's"

    lazy = LazyProvider(
        lambda: built,
        default_model=model,
        generation=GenerationSettings(),
        route=cold,
    )
    binding = ModelBinding(lazy, model)
    asyncio.run(binding.ensure_context_window())
    assert "_context_window" not in binding.__dict__, "the cold read keeps nothing"
    assert binding.__dict__.get("_context_window_route") is None

    lazy._built()
    asyncio.run(binding.ensure_context_window())
    assert "_context_window" not in binding.__dict__, "and neither does the built read"
    assert binding.__dict__.get("_context_window_route") is None


def test_a_native_route_asks_every_match_for_identity():
    """The native Responses and Messages builders apply every matching entry.

    A shorter routing entry still reaches a request whose longest entry is
    neutral, so the cold route and the built native client must both mark the
    identity unconfirmed. The LiteLLM winner rule would read this as confirmed
    and retain the stored id's row for a request that asks another model.
    """
    from raven.config.schema import Config
    from raven.providers.factory import request_route
    from raven.providers.openai_responses_provider import OpenAIResponsesProvider

    model = "openai/raven-native-overlap"
    overrides = {
        "raven-native": {"model": "openai/raven-native-renamed"},
        "raven-native-overlap": {"temperature": 0.2},
    }
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "provider": "openai",
                    "modelOverrides": overrides,
                }
            },
            "providers": {
                "openai": {
                    "apiKey": "test",
                    "apiBase": "https://api.openai.com/v1",
                    "protocol": "responses",
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None
    assert cold.identity_unconfirmed is True

    built = OpenAIResponsesProvider(
        api_key="test",
        api_base="https://api.openai.com/v1",
        default_model=model,
        provider_name="openai",
        model_overrides=overrides,
    )
    assert built.window_identity_confirmed(model) is False
    assert built.window_route(model) == (None, None)


def test_the_gateway_resolver_forwards_the_picked_adapter_route(monkeypatch):
    """The gateway's resolver must ask one adapter for one window route.

    ``make_resolving_provider`` is what ``raven gateway`` builds. Its window
    read used to compose ``wire_route`` and ``window_api_base`` separately, so
    the picked ``LazyProvider``'s ``identity_unconfirmed`` declaration -- and
    the built adapter's own gate -- never reached the caller. A renaming
    override on a documented model then retained the stored id's 1,000,000 for
    a request that asks another model. This walks one binding from cold to warm
    through that production entry and pins the parameters actually sent.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_resolving_provider

    model = "minimax/MiniMax-M3.1-Flash"
    renamed = "minimax/raven-gateway-renamed"
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "modelOverrides": {"minimax/": {"model": renamed}},
                }
            },
            "providers": {
                "minimax": {
                    "apiKey": "test",
                    "apiBase": "https://api.minimax.io/v1",
                    "protocol": "chat",
                }
            },
        }
    )
    assert rates.documented_context_window(model) == 1_000_000

    resolver = make_resolving_provider(config, allow_unconfigured=True)
    assert resolver.window_route(model) == (None, None), "cold: one picked adapter, one answer"

    binding = ModelBinding(resolver, model)
    asyncio.run(binding.ensure_context_window())
    assert "_context_window" not in binding.__dict__, "the cold read keeps nothing"
    assert binding.__dict__.get("_context_window_route") is None

    picked = resolver._pick(model)
    picked._built()
    assert resolver.window_route(model) == (None, None), "warm: the built adapter is still asked once"
    asyncio.run(binding.ensure_context_window())
    assert "_context_window" not in binding.__dict__, "and neither does the warm read"
    assert binding.__dict__.get("_context_window_route") is None

    seen = _capture_chat(monkeypatch)
    asyncio.run(resolver.chat(messages=[{"role": "user", "content": "hi"}]))
    assert seen[0]["model"] == renamed, "the resolver sends what the winner names"


@pytest.mark.parametrize("protocol", ["responses", "anthropic"], ids=["responses", "anthropic"])
def test_a_prefixed_native_override_uses_the_id_its_builder_reads(protocol):
    """Both native bodies match overrides on the stored id, prefix included.

    ``minimax/MiniMax-M3.1-Flash`` is posted as ``MiniMax-M3.1-Flash`` by both
    native clients, but their merge reads the stored id. A ``minimax/`` entry
    therefore renames the request; a window read keyed by the stripped id used
    to miss it and retain the documented 1,000,000 for the old model. The cold
    declaration and the built adapter have to reach the same verdict.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.anthropic_messages_provider import AnthropicMessagesProvider
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route
    from raven.providers.openai_responses_provider import OpenAIResponsesProvider

    classes = {"responses": OpenAIResponsesProvider, "anthropic": AnthropicMessagesProvider}
    model = "minimax/MiniMax-M3.1-Flash"
    renamed = "minimax/raven-native-renamed"
    overrides = {"minimax/": {"model": renamed}}
    assert rates.documented_context_window(model) == 1_000_000

    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "provider": "minimax",
                    "modelOverrides": overrides,
                }
            },
            "providers": {
                "minimax": {
                    "apiKey": "test",
                    "apiBase": "https://api.minimax.io/v1",
                    "protocol": protocol,
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None
    assert cold.identity_unconfirmed is True, "cold: the stored prefix is what the builder reads"

    built = make_provider(config)
    assert isinstance(built, classes[protocol])
    assert built.wire_model_id(model) == "MiniMax-M3.1-Flash", "the body drops the prefix"
    assert built.window_identity_confirmed(model) is False, "the merge still reads it"
    assert built.window_route(model) == (None, None)

    if protocol == "responses":
        body = built._build_request([{"role": "user", "content": "hi"}], None, model, None, 0.7, None, None)[1]
    else:
        body = built._body(
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            model=model,
            max_tokens=1_024,
            temperature=0.7,
            reasoning_effort=None,
            tool_choice=None,
            stream=False,
        )
    assert body["model"] == renamed, "the send path applies the prefixed entry"

    binding = ModelBinding(built, model)
    asyncio.run(binding.ensure_context_window())
    assert "_context_window" not in binding.__dict__, "the old model's documented figure is not kept"
    assert binding.__dict__.get("_context_window_route") is None
    window, retain, key = rates.resolve_binding_context_window(model, built)
    assert retain is False, "the resolver itself refuses to retain it"
    assert key is None, "and names no route to retain it under"

    pinned = ModelBinding(built, model, configured_window=8_192)
    assert asyncio.run(pinned.ensure_context_window()) == 8_192, "an explicit pin still wins"


@pytest.mark.parametrize("protocol", ["responses", "anthropic"], ids=["responses", "anthropic"])
def test_a_native_route_with_a_neutral_override_keeps_its_documented_window(protocol):
    """A body-only entry leaves the identity confirmed, so the documented row stays."""
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    model = "minimax/MiniMax-M3.1-Flash"
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "model": model,
                    "provider": "minimax",
                    "modelOverrides": {"minimax/": {"temperature": 0.2}},
                }
            },
            "providers": {
                "minimax": {
                    "apiKey": "test",
                    "apiBase": "https://api.minimax.io/v1",
                    "protocol": protocol,
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None
    assert cold.identity_unconfirmed is False

    built = make_provider(config)
    assert built.window_identity_confirmed(model) is True
    binding = ModelBinding(built, model)
    assert asyncio.run(binding.ensure_context_window()) == 1_000_000
    assert binding.__dict__.get("_context_window") == 1_000_000


def test_a_hosted_vllm_section_does_not_take_the_ollama_daemons_window(monkeypatch):
    """A stored ``ollama/<model>`` id does not make the request the probe's.

    The section's spec is ``hosted_vllm``, so LiteLLM sends
    ``hosted_vllm/ollama/...`` and not the ``ollama_chat/...`` the window probe
    travelled. The stored id alone is therefore not proof of the driver: even
    at the exact address the probe answered, the cold declaration, the built
    adapter and the turn's own read keep the 200,000 placeholder, and the memo
    stays on hand unread.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-hosted-vllm-model"
    monkeypatch.setenv("HOSTED_VLLM_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-hosted-vllm-model", allow_fetch=True) == 8192
    assert rates._endpoint_memo(model) == (8192, None), "the memo holds that id's figure"
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "hosted_vllm"}},
            "providers": {"hosted_vllm": {"apiBase": base, "apiKey": "sk-local-vllm", "models": [model]}},
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.name == "hosted_vllm", "the driver the wire id is prefixed with"
    assert cold.api_base is None, "cold: not the driver the probe travelled"

    provider = make_provider(config)
    assert provider.wire_model_id(model) == f"hosted_vllm/{model}"
    assert provider.window_api_base(model) is None, "built: the same verdict"

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "another driver's figure is not a turn window"
    assert rates._endpoint_memo(model) == (8192, None), "the figure exists and was not read"
    assert hits == ["/api/show"], "neither read asked a daemon"


def test_a_hosted_vllm_rotor_does_not_take_the_ollama_daemons_window(monkeypatch):
    """The same rule over a section's several endpoints, one written two ways.

    ``<daemon>`` and ``<daemon>/api/chat`` are one server to the Ollama driver
    and two request paths to ``hosted_vllm``; either way the driver is not the
    one the memo's probe travelled, so the group names no address at all --
    cold, built, and through the turn's own read.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-hosted-rotor-model"
    monkeypatch.setenv("HOSTED_VLLM_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-hosted-rotor-model", allow_fetch=True) == 8192
    assert rates._endpoint_memo(model) == (8192, None)
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "hosted_vllm"}},
            "providers": {
                "hosted_vllm": {
                    "models": [model],
                    "endpoints": [
                        {"label": "bare", "apiBase": base, "apiKey": "vllm-one"},
                        {"label": "path", "apiBase": f"{base}/api/chat", "apiKey": "vllm-two"},
                    ],
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.gateway.name == "hosted_vllm"
    assert cold.api_base is None, "cold: the group is not the probe's driver"

    provider = make_provider(config)
    assert provider.wire_route(model) is not None, "one route for the whole rotor"
    assert provider.window_api_base(model) is None, "built: the cold verdict"

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "neither spelling sizes the turn"
    assert rates._endpoint_memo(model) == (8192, None), "the figure exists and was not read"
    assert hits == ["/api/show"], "the rotor asked no daemon"


def test_a_native_messages_section_does_not_take_the_ollama_daemons_window(monkeypatch):
    """The Messages client is its own driver at the daemon's bare address.

    ``protocol: anthropic`` builds ``AnthropicMessagesProvider`` even under an
    ``ollama_chat`` section; it posts ``/v1/messages`` to the base rather than
    the Ollama driver's ``/api/show`` route. The memo holds the daemon's figure
    for this id, and the turn still keeps the 200,000 placeholder.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_provider, request_route

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-native-messages-model"
    monkeypatch.setenv("OLLAMA_API_KEY", "")

    assert rates.resolve_context_window("ollama_chat/raven-native-messages-model", allow_fetch=True) == 8192
    assert rates._endpoint_memo(model) == (8192, None)
    assert hits == ["/api/show"]

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {
                "ollama_chat": {
                    "apiBase": base,
                    "protocol": "anthropic",
                    "models": [model],
                }
            },
        }
    )
    cold = request_route(config, model)
    assert cold is not None and cold.gateway is not None
    assert cold.api_base is None, "cold: not the driver the probe travelled"

    provider = make_provider(config)
    assert provider.api_protocol == "anthropic"
    assert provider.window_api_base(model) is None, "built: the Messages client answers no address"

    binding = ModelBinding(provider=provider, model=model)
    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in binding.__dict__, "another driver's figure is not a turn window"
    assert rates._endpoint_memo(model) == (8192, None), "the figure exists and was not read"
    assert hits == ["/api/show"], "neither read asked a daemon"


def test_a_window_read_leaves_the_router_alone(monkeypatch):
    """The window worker reads a route without adopting anything.

    The request path owns the router's adapters: it is what refreshes them from
    a moved ``providers`` section. A window resolution runs in a worker, so it
    must not refresh that state and must not cache the throwaway adapter it
    reads through. The route and the address come from one pick, and the memo
    is empty here, so the id-keyed tiers answer.
    """
    from raven.config.schema import Config
    from raven.providers.resolving_provider import ResolvingProvider

    model = "ollama/raven-one-pick-model"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {"ollama_chat": {"apiBase": "http://127.0.0.1:11435", "models": [model]}},
        }
    )
    refreshes: list[str] = []

    def supplier():
        refreshes.append("refresh")
        return config

    provider = ResolvingProvider(config, config_supplier=supplier)
    picks: list[str] = []
    original = provider._pick

    def counting_pick(asked, **kwargs):
        picks.append(asked or "")
        return original(asked, **kwargs)

    monkeypatch.setattr(provider, "_pick", counting_pick)
    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    seen: dict[str, object] = {}

    def metadata_tier(
        name,
        *,
        allow_import=True,
        allow_fetch=True,
        allow_endpoint_memo=True,
        endpoint_api_base=None,
    ):
        seen["allow_endpoint_memo"] = allow_endpoint_memo
        seen["endpoint_api_base"] = endpoint_api_base
        return None

    monkeypatch.setattr(rates, "_try_litellm_context_window", metadata_tier)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    window, retain, key = rates.resolve_binding_context_window(model, provider)

    assert window is None and retain is False
    assert key is not None, "the declared route was settled, so a retry keeps its identity"
    assert picks == [model], "the route and the address come from one read"
    assert refreshes == [], "a worker read must not refresh the request path's state"
    assert provider._by_vendor == {}, "a worker read must not fill the adapter cache"
    assert seen["allow_endpoint_memo"] is True, "the read named the address its request carries"
    assert seen["endpoint_api_base"] == "http://127.0.0.1:11435", "the section's own address, not a guess"


def test_a_per_model_wrapper_reads_the_route_without_adopting_a_config(monkeypatch):
    """The routing wrapper's fallback is the gateway resolver, and stays untouched.

    ``build_model_routing`` wraps the gateway's ``ResolvingProvider`` in a
    ``PerModelProvider`` for the models its routing table does not name. A
    window read for such a model reaches the resolver through the wrapper, so
    the wrapper must forward the route and no more: the read neither refreshes
    the resolver's adapters nor caches the throwaway adapter it reads through.
    The address it forwards is the fallback's own, which is the endpoint that
    would send; what that address is worth is the resolver's answer, not the
    wrapper's (see the adoption test above).
    """
    import asyncio

    from raven.config.schema import Config
    from raven.providers.binding import ModelBinding
    from raven.providers.per_model_provider import PerModelProvider
    from raven.providers.resolving_provider import ResolvingProvider

    model = "ollama/raven-routing-fallback-model"
    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {"ollama_chat": {"apiBase": "http://127.0.0.1:11435", "models": [model]}},
        }
    )
    refreshes: list[str] = []

    def supplier():
        refreshes.append("refresh")
        return config

    resolver = ResolvingProvider(config, config_supplier=supplier)
    wrapper = PerModelProvider([], fallback=resolver)
    binding = ModelBinding(wrapper, model)

    monkeypatch.setattr(rates, "relay_active", lambda: False)
    monkeypatch.setattr(rates, "_litellm_ready", lambda: True)
    monkeypatch.setattr(rates, "_try_litellm_context_window", lambda *args, **kwargs: None)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})

    assert asyncio.run(binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert refreshes == [], "the wrapper's read must not adopt a config through the resolver"
    assert resolver._by_vendor == {}, "the wrapper's read must not cache an adapter"
    assert binding.__dict__.get("_context_window_route") is None, "an unusable answer is not retained"


def test_a_routing_wrapper_keeps_the_fallback_daemons_window_for_its_own_models(monkeypatch):
    """KNN routing must not cost the default model the daemon it still reaches.

    ``build_model_routing`` wraps the gateway's resolver when the ``knn``
    backend is on, and a model the routing table does not name is still served
    by that resolver -- here the single-endpoint Ollama the probe answered. The
    wrapper carries no address of its own, so a read that stopped at the
    wrapper would answer 200,000 for a request that reaches the daemon whose
    8,192 is on hand. This is the assembled production wiring, not a stand-in:
    the routing table holds one real entry, and the fallback is the path that
    sends the default model.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.core.provider_stack import build_model_routing
    from raven.providers.binding import ModelBinding
    from raven.providers.factory import make_resolving_provider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-knn-fallback-model"
    routed = "openai/raven-knn-routed-model"

    config = Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
            "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
            "routing": {
                "enabled": True,
                "backend": "knn",
                "models": [{"model": routed, "apiBase": "http://127.0.0.1:11435/v1", "apiKey": "sk-routed"}],
            },
        }
    )
    assert rates.resolve_context_window("ollama_chat/raven-knn-fallback-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]

    _, provider = build_model_routing(config, make_resolving_provider(config))
    binding = ModelBinding(provider, model)

    assert asyncio.run(binding.ensure_context_window()) == 8192
    assert binding.__dict__.get("_context_window") == 8192, "the fallback's own daemon sizes the turn"
    assert hits == ["/api/show"], "the wrapper read asked no daemon"

    # The other pole: a model the table does name is served by its own custom
    # endpoint, so the Ollama daemon's figure is not its window even though the
    # memo holds one.
    routed_binding = ModelBinding(provider, routed)
    assert asyncio.run(routed_binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in routed_binding.__dict__, "a routed endpoint is not that daemon"
    assert rates._endpoint_memo(model) == (8192, None), "the daemon's answer exists and was not read here"


def test_a_routing_hit_on_a_gateway_does_not_read_that_models_daemon_window(monkeypatch):
    """The same model, the same learned figure, and only the serving provider differs.

    With the routing table naming another model, the Ollama model is served by
    the fallback and keeps the 8,192 its daemon reported. Name that very model
    in the table -- pointing at a custom gateway at the same address -- and the
    request now goes through a gateway, which re-files the id under its own row;
    the daemon's figure is no longer this request's window even though the memo
    still holds it for that id and the address compares equal. So 200,000 is the
    discriminator here, not a missing entry.
    """
    import asyncio

    from raven.config.schema import Config
    from raven.core.provider_stack import build_model_routing
    from raven.providers.binding import ModelBinding
    from raven.providers.resolving_provider import ResolvingProvider

    hits = _serve_ollama(monkeypatch, 8192)
    base = os.environ["OLLAMA_API_BASE"]
    model = "ollama/raven-knn-same-model"
    other = "openai/raven-knn-other-model"

    def routed_config(routed_model: str):
        return Config.model_validate(
            {
                "agents": {"defaults": {"model": model, "provider": "ollama_chat"}},
                "providers": {"ollama_chat": {"apiBase": base, "models": [model]}},
                "routing": {
                    "enabled": True,
                    "backend": "knn",
                    "models": [{"model": routed_model, "apiBase": base, "apiKey": "sk-same-address"}],
                },
            }
        )

    assert rates.resolve_context_window("ollama_chat/raven-knn-same-model", allow_fetch=True) == 8192
    assert hits == ["/api/show"]
    assert rates._endpoint_memo(model) == (8192, None), "the figure exists for this very id"

    # Not named by the table: the request goes to the Ollama daemon itself.
    fallback_config = routed_config(other)
    _, fallback_provider = build_model_routing(fallback_config, ResolvingProvider(fallback_config))
    fallback_binding = ModelBinding(fallback_provider, model)
    assert asyncio.run(fallback_binding.ensure_context_window()) == 8192
    assert hits == ["/api/show"], "the fallback's read asked no daemon"

    # Named by the table: the same id is now served by a custom gateway at that
    # same address, so a request never reaches the daemon as this model.
    hit_config = routed_config(model)
    monkeypatch.setattr(rates, "_cache_only_openrouter_models", lambda: {})
    _, hit_provider = build_model_routing(hit_config, ResolvingProvider(hit_config))
    hit_binding = ModelBinding(hit_provider, model)

    assert asyncio.run(hit_binding.ensure_context_window()) == rates.DEFAULT_CONTEXT_WINDOW_TOKENS
    assert "_context_window" not in hit_binding.__dict__, "a gateway is not that daemon"
    assert rates._endpoint_memo(model) == (8192, None), "the answer is still on hand and still unused"
    assert hits == ["/api/show"], "neither read asked a daemon"


@pytest.mark.parametrize(
    "tool_support,context,output,expected",
    [
        (True, 32768, 4096, (32768, 4096)),
        (True, 8192, 64000, (8192, 4096)),
        (False, 32768, 4096, None),
        (True, None, 4096, None),
        (True, 32768, None, None),
    ],
)
def test_tool_model_limits_require_runtime_tools_and_declared_budgets(
    monkeypatch, tool_support, context, output, expected
):
    monkeypatch.setattr(rates, "_candidates", lambda model: [model])
    monkeypatch.setattr(rates, "_table_entry", lambda model: {"supports_function_calling": tool_support})

    def window(model, *, allow_fetch):
        assert allow_fetch is False
        return context

    def limit(model, *, allow_fetch):
        assert allow_fetch is False
        return output

    monkeypatch.setattr(rates, "resolve_context_window", window)
    monkeypatch.setattr(rates, "declared_max_output_tokens", limit)
    assert rates.tool_model_limits("runtime-model") == expected
