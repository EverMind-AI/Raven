"""Reply headroom -- the one prompt bound every history strategy obeys.

Two halves. The arithmetic (a flat floor, clamped to the window) is asserted
across the eight tabulated window sizes, because the defect it replaces
was window-dependent: reserving the model's output ceiling costs a share that
grows as the window shrinks, so the table is where a regression would show.
The learning half is asserted against the refusal shapes a provider can
produce, because that is what pays for the flat floor.
"""

from __future__ import annotations

import pytest

from raven.config.raven import ContextCompactionConfig
from raven.context_engine.headroom import (
    DEFAULT_MIN_REPLY_HEADROOM_TOKENS,
    DEFAULT_OVERFLOW_BACKOFF_TOKENS,
    learn_from_overflow,
    max_prompt_tokens,
    reply_headroom,
    required_headroom,
    reset,
)

# The compaction trigger's upper ratio. Read from the config the trigger
# itself reads, not written out here: the load-time invariant relates it to
# this module's floor, and a copy of the number would go on asserting the old
# crossover after the band moved.
R_MAX = ContextCompactionConfig().trigger_ratio_max

# Every window the trigger table covers, 32K to 2M.
WINDOWS = (32_768, 65_536, 128_000, 200_000, 262_144, 512_000, 1_000_000, 2_000_000)

# Below this the static floor is larger than the slack the adaptive ratio would
# have left, so the floor decides the bound and the ratio never binds:
# 4096 / (1 - 0.90) = 40960.
FLOOR_GOVERNS_BELOW = int(DEFAULT_MIN_REPLY_HEADROOM_TOKENS / (1 - R_MAX))


@pytest.fixture(autouse=True)
def _forget_learned_headroom():
    reset()
    yield
    reset()


# ---------------------------------------------------------------------------
# The policy arithmetic, across the plan's windows
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("window", WINDOWS)
def test_the_reservation_is_flat_and_the_bound_is_the_rest(window: int) -> None:
    """The whole point: the reservation does not scale with the window, so a
    small window keeps the same absolute room for its reply as a large one and
    spends everything else on history."""
    assert reply_headroom("m", window=window) == DEFAULT_MIN_REPLY_HEADROOM_TOKENS
    assert max_prompt_tokens("m", window=window) == window - DEFAULT_MIN_REPLY_HEADROOM_TOKENS


@pytest.mark.parametrize("window", WINDOWS)
def test_the_bound_is_a_larger_share_of_a_smaller_window(window: int) -> None:
    """The inversion this replaces, stated as a monotonicity: reserving the
    ceiling made the prompt's share of the window *fall* as the window fell
    (50% of 32768 against a 16384 ceiling, 87.5% of 128000). Here the share
    only rises as the window grows, and never below 87%."""
    share = max_prompt_tokens("m", window=window) / window
    assert share >= 0.87
    assert share >= max_prompt_tokens("m", window=WINDOWS[0]) / WINDOWS[0]


@pytest.mark.parametrize("window", WINDOWS)
def test_which_of_the_floor_and_the_adaptive_ratio_governs(window: int) -> None:
    """The load-time invariant ``min_reply_headroom_tokens < W * (1 - r_max)``
    holds exactly when the adaptive trigger binds before the static floor.

    It does **not** hold at every tabulated window. At 32768 the slack above
    a 0.90 ratio is 3276 tokens, less than the 4096 floor, so the floor
    decides and the ratio is inert. The crossover is 40960.
    """
    invariant_holds = DEFAULT_MIN_REPLY_HEADROOM_TOKENS < window * (1 - R_MAX)
    adaptive_bound = int(R_MAX * window)
    floor_bound = max_prompt_tokens("m", window=window)

    assert invariant_holds == (adaptive_bound < floor_bound)
    assert invariant_holds == (window > FLOOR_GOVERNS_BELOW)


def test_a_window_below_the_floor_is_clamped_not_negative() -> None:
    assert reply_headroom("m", window=2_048) == 2_048
    assert max_prompt_tokens("m", window=2_048) == 1
    assert reply_headroom("m", window=0) == 0


def test_an_explicit_minimum_overrides_the_default() -> None:
    assert reply_headroom("m", window=128_000, minimum=32_000) == 32_000


# ---------------------------------------------------------------------------
# Learning from a refusal
# ---------------------------------------------------------------------------


def test_nothing_is_required_until_a_refusal_lands() -> None:
    assert required_headroom("m") == 0
    assert required_headroom("") == 0


def test_a_refusal_backs_off_past_the_room_that_was_tried() -> None:
    learned = learn_from_overflow("m", window=131_072, prompt_tokens=110_000)

    assert learned == 21_072 + DEFAULT_OVERFLOW_BACKOFF_TOKENS
    assert reply_headroom("m", window=131_072) == learned


def test_a_required_limit_is_reached_in_one_refusal() -> None:
    """A protocol that always sends ``max_tokens`` explains its own refusal: the
    request could not fit beside that limit whatever the prompt, so one refusal
    teaches the whole reservation instead of walking up by the backoff step."""
    learned = learn_from_overflow("m", window=200_000, prompt_tokens=190_000, required_limit=64_000)

    assert learned == 64_000
    assert reply_headroom("m", window=200_000) == 64_000


def test_a_required_limit_still_leaves_the_half_window_cap() -> None:
    learned = learn_from_overflow("m", window=100_000, prompt_tokens=90_000, required_limit=64_000)

    assert learned == 50_000


def test_a_second_refusal_always_moves() -> None:
    """Otherwise a provider that keeps refusing would settle on one number and
    the retry budget would burn on identical prompts."""
    first = learn_from_overflow("m", window=131_072, prompt_tokens=120_000)

    second = learn_from_overflow("m", window=131_072, prompt_tokens=118_000)

    assert second >= first + DEFAULT_OVERFLOW_BACKOFF_TOKENS


def test_the_reservation_never_takes_more_than_half_the_window() -> None:
    """Past that the cure costs more history than the overflow did, and a
    model needing more than half its own window for a reply is one this loop
    cannot serve anyway."""

    assert learn_from_overflow("m", window=32_768, prompt_tokens=18_000) == 16_384
    assert reply_headroom("m", window=32_768) == 16_384


def test_learning_is_per_model() -> None:
    learn_from_overflow("strict", window=131_072, prompt_tokens=120_000)

    assert required_headroom("strict") == 11_072 + DEFAULT_OVERFLOW_BACKOFF_TOKENS
    assert required_headroom("lenient") == 0


def test_an_explicit_minimum_still_wins_when_it_is_larger() -> None:
    learn_from_overflow("m", window=131_072, prompt_tokens=130_000)

    assert required_headroom("m") == 1_072 + DEFAULT_OVERFLOW_BACKOFF_TOKENS
    assert reply_headroom("m", window=131_072, minimum=32_000) == 32_000


def test_reset_forgets_everything() -> None:
    learn_from_overflow("m", window=131_072, prompt_tokens=120_000)

    reset()

    assert required_headroom("m") == 0


def test_a_prompt_that_alone_fills_the_window_teaches_nothing_about_the_reply() -> None:
    reset()
    assert learn_from_overflow("m", window=32_000, prompt_tokens=40_000, step=8_192) == 0
    assert required_headroom("m") == 0
