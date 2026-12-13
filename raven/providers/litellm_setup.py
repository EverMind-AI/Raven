"""Import litellm with its terminal noise silenced, at import and afterwards.

litellm prints a "Provider List" banner (gated by ``suppress_debug_info``) and,
because it installs its own stderr ``StreamHandler`` on its ``LiteLLM*`` loggers,
emits DEBUG to the terminal *while importing*. Raise those loggers' levels across
the import so that DEBUG never reaches the terminal, then restore them.

Then detach that handler for good. raven's ``_strip_tty_stream_handlers`` cannot
do it: it runs while the CLI sets up logging, and every litellm import in raven is
deferred, so the handler is installed *after* the strip has already run and
nothing removes it. What follows is a session where every litellm record --
including DEBUG, because raven's stdlib intercept sets the root level to 0 -- is
written straight to the terminal, over the Ink screen. Detaching leaves the
records propagating to root, so they still reach the log file sink.
"""

import logging
import os
import sys
import threading
from types import ModuleType

# litellm attaches its stderr handler to all three (litellm/_logging.py).
_LITELLM_LOGGERS = ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy")


def _detach_tty_handlers(loggers: list[logging.Logger]) -> None:
    """Remove the terminal ``StreamHandler``s litellm put on its own loggers."""
    tty_streams = (sys.stderr, sys.stdout)
    for lg in loggers:
        for handler in list(lg.handlers):
            if isinstance(handler, logging.StreamHandler) and getattr(handler, "stream", None) in tty_streams:
                lg.removeHandler(handler)


def _point_oauth_tokens_at_raven() -> None:
    """Send the credentials LiteLLM's drivers own to raven's OAuth directory.

    Both authenticators read their variable in ``__init__`` and create the
    directory, so these have to be set before litellm is imported at all. An
    explicit setting by the user wins.
    """
    from raven.config.paths import get_oauth_dir

    oauth_dir = get_oauth_dir()
    os.environ.setdefault("GITHUB_COPILOT_TOKEN_DIR", str(oauth_dir / "github_copilot"))
    os.environ.setdefault("CHATGPT_TOKEN_DIR", str(oauth_dir / "chatgpt"))


def _use_local_model_cost_map() -> None:
    """Read the model catalogue from the installed wheel, not over the network.

    ``litellm/__init__`` fetches the catalogue by HTTP on the way up (a 5s
    timeout, then the wheel's copy as fallback), and it reads this variable
    while doing so, so it has to be set before litellm is imported at all.
    Every raven import of litellm sits on a startup path, where a slow or
    blocked network becomes a slow start, and it is what the test suite already
    pins (``tests/conftest.py``). The catalogue carries pricing as well as
    context windows, so this also freezes ``cost_usd`` to the installed wheel:
    a model repriced upstream reads stale until the wheel is bumped. That is
    the trade -- the fetch it removes is one every start paid for, and the
    fallback it lands on is the file a slow network already produced. An
    explicit setting by the user wins.
    """
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")


def _use_bundled_tokenizers() -> None:
    """Keep Raven's estimator offline before LiteLLM lazily loads its tokenizers."""
    from importlib.util import find_spec
    from pathlib import Path

    spec = find_spec("litellm")
    if spec is not None and spec.origin is not None:
        cache = Path(spec.origin).parent / "litellm_core_utils" / "tokenizers"
        os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(cache))


# Rows the installed LiteLLM catalogue lacks and raven vouches for itself.
# ``deepseek/deepseek-flash`` is DeepSeek's own API name for V4.1-Flash (the
# retired ``deepseek-v4-flash`` routes to it); before LiteLLM 1.108 the
# catalogue filed nothing under it, so the window resolver fell back to 65,536
# for a 1,048,576-token model and the cost recorder wrote 0 (2026-09-11).
# 1.108 ships its own row, so registration is skipped there; the row stays for
# the `litellm>=1.82.1` range. Prices are DeepSeek's peak-hour
# rates per token -- off-peak is half, and a flat table cannot say so, so the
# recorded cost is an upper bound. Keyed by the exact ids the wire uses; the
# OpenRouter-routed ``openrouter/deepseek/...`` ids are deliberately absent,
# OpenRouter prices those itself.
_DEEPSEEK_FLASH_ROW = {
    "max_tokens": 384_000,
    "max_input_tokens": 1_048_576,
    "max_output_tokens": 384_000,
    "input_cost_per_token": 0.30 / 1_000_000,
    "output_cost_per_token": 1.20 / 1_000_000,
    "cache_read_input_token_cost": 0.006 / 1_000_000,
    "input_cost_per_token_cache_hit": 0.006 / 1_000_000,
    "litellm_provider": "deepseek",
    "mode": "chat",
    "supports_function_calling": True,
    "supports_parallel_function_calling": True,
    "supports_prompt_caching": True,
    "supports_reasoning": True,
    "source": "https://api-docs.deepseek.com/quick_start/pricing (peak-hour rates)",
}
#: MiniMax documents five effort words for Flash and defaults to ``max``. The
#: installed LiteLLM row already carries these levels, but Raven keeps its own
#: row so the declaration and its minimal-flag check do not depend on that row
#: surviving an upgrade. The row states no price or context window: the
#: generated registry carries the price, ``rates._DOCUMENTED_WINDOWS`` owns the
#: window, and a second copy here would answer the CN route with the global
#: price.
_MINIMAX_FLASH_ROW = {
    "litellm_provider": "minimax",
    "mode": "chat",
    "supports_reasoning": True,
    "supports_minimal_reasoning_effort": False,
    "reasoning_effort_levels": ["low", "medium", "high", "xhigh", "max"],
}
RAVEN_MODEL_ROWS: dict[str, dict] = {
    "deepseek/deepseek-flash": _DEEPSEEK_FLASH_ROW,
    "deepseek-flash": _DEEPSEEK_FLASH_ROW,
    # MiniMax publishes these as USD per million tokens on its global route;
    # the CN endpoint bills in CNY, so the USD figure is an upper bound there.
    "minimax/MiniMax-M4": {
        "litellm_provider": "minimax",
        "mode": "chat",
        "max_input_tokens": 1_000_000,
        "max_output_tokens": 262_144,
        "max_tokens": 262_144,
        "input_cost_per_token": 0.80 / 1_000_000,
        "output_cost_per_token": 3.10 / 1_000_000,
        "cache_read_input_token_cost": 0.05 / 1_000_000,
        "input_cost_per_token_cache_hit": 0.05 / 1_000_000,
        "supports_function_calling": True,
        "supports_vision": True,
        "supports_reasoning": True,
        "supports_minimal_reasoning_effort": False,
        "reasoning_effort_levels": ["low", "medium", "high", "xhigh", "max"],
        "source": "https://platform.minimax.io/docs/pricing/overview",
    },
    "minimax/MiniMax-M3.1-Flash": _MINIMAX_FLASH_ROW,
}


def _drop_unread_tokenizer_copies() -> None:
    """Free the tokenizer copies that stay resident although nothing reads them.

    ``litellm.utils`` loads Anthropic's tokenizer JSON into ``json_data`` and keeps
    it after dumping it to ``claude_json_str``, which is what its Claude tokenizer
    is built from. The cl100k encoding, when a registered one is present, keeps a
    Python copy of its ranks beside the one its core encodes with; tiktoken itself
    reads that copy only to pickle an encoding outside the registry, since a
    registered one pickles by name. Raven's estimator drops the same copy when it
    loads the encoding (``utils.tokens``), so a process that imports LiteLLM and
    one that never does are both covered. Code that reads the private copy off
    the registered encoding, as tiktoken's README does to extend one, gets an
    AttributeError after this. Together about 25 MiB.
    """
    utils = sys.modules.get("litellm.utils")
    if isinstance(getattr(utils, "json_data", None), dict) and isinstance(getattr(utils, "claude_json_str", None), str):
        utils.json_data = None
    registry = sys.modules.get("tiktoken.registry")
    encoding = getattr(registry, "ENCODINGS", {}).get("cl100k_base")
    if encoding is not None and hasattr(encoding, "_mergeable_ranks"):
        del encoding._mergeable_ranks


def _register_raven_model_rows(litellm) -> None:
    """Add :data:`RAVEN_MODEL_ROWS` to LiteLLM's live table, once per row.

    ``register_model`` writes into ``litellm.model_cost`` -- the dict the
    window resolver, the output-ceiling resolver and the cost recorder all
    read -- so one registration answers all three. A row already present
    (a newer LiteLLM that learned the id) is left as it is.
    """
    missing = {mid: row for mid, row in RAVEN_MODEL_ROWS.items() if mid not in litellm.model_cost}
    if missing:
        litellm.register_model(missing)


#: One initialisation at a time. The levels below are raised for the duration of
#: the import and put back afterwards, which only holds while a single thread is
#: doing it: a second caller arriving in that window reads WARNING as the level
#: to restore, and restores it after the first caller has put the real one back,
#: leaving litellm's DEBUG and INFO out of the file sink until a restart. The
#: window is ordinary now that a server warms this up in the background while it
#: serves, so both callers pass through here.
_INITIALISING = threading.Lock()

#: The module, once one caller has finished the pass below. Everything the pass
#: does outlives it -- the environment is set, the banner flag and the extra
#: rows sit on the module, and litellm attaches its terminal handler at import
#: only -- so a later pass has nothing left to do. It is not free, though: the
#: window resolver reaches here once per model, and the twelve ``setLevel``
#: calls alone put a third of a 1095-model catalogue's time into this function.
_READY: ModuleType | None = None


def import_litellm():
    """Import litellm with its banner disabled and its terminal handler detached."""
    global _READY
    if _READY is not None:
        return _READY
    with _INITIALISING:
        if _READY is not None:
            return _READY
        _point_oauth_tokens_at_raven()
        _use_local_model_cost_map()
        _use_bundled_tokenizers()
        loggers = [logging.getLogger(name) for name in _LITELLM_LOGGERS]
        prev_levels = [lg.level for lg in loggers]
        for lg in loggers:
            lg.setLevel(logging.WARNING)
        try:
            import litellm

            litellm.suppress_debug_info = True
            _register_raven_model_rows(litellm)
        finally:
            for lg, prev in zip(loggers, prev_levels):
                lg.setLevel(prev)

        _detach_tty_handlers(loggers)
        try:
            _drop_unread_tokenizer_copies()
        except Exception:  # noqa: BLE001 - freeing memory must not fail the import
            logging.getLogger(__name__).debug("litellm's tokenizer copies were kept", exc_info=True)

        _READY = litellm
        return litellm


def litellm_initialised() -> bool:
    """Whether ``import_litellm`` has finished its pass and published the module.

    A litellm entry in ``sys.modules`` is not this signal: the pass that
    silences the import and registers Raven's rows still holds
    ``_INITIALISING`` after the module body returns. A caller that must not
    block on that lock -- an event loop, for one -- asks this instead.
    """
    return _READY is not None


def warm_up_in_background() -> threading.Thread:
    """Start the litellm import on a daemon thread and return it.

    Every raven import of litellm is deferred, so the first request that needs
    it pays the import inline: saving a key from the settings page waited 3 to
    5 s on it. A serving process calls this once at boot. A failure is logged
    and left alone; the on-demand import reports it to the caller that needs
    litellm.
    """

    def warm() -> None:
        try:
            import_litellm()
        except Exception:
            logging.getLogger(__name__).exception("litellm warm-up failed; the on-demand import will report it")

    thread = threading.Thread(target=warm, name="litellm-warmup", daemon=True)
    thread.start()
    return thread
