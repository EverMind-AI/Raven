"""Unit tests for the account catalogue that answers what Codex models exist."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from raven.providers import codex_catalog


@pytest.fixture(autouse=True)
def _no_cached_catalogue():
    codex_catalog.reset_cache()
    yield
    codex_catalog.reset_cache()


@pytest.fixture
def signed_in(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "raven.providers.chatgpt_token.access_token_and_account",
        lambda: ("token", "acct"),
    )


def _serve(monkeypatch: pytest.MonkeyPatch, payload: Any, *, status: int = 200) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)

        return httpx.Response(status, json=payload)

    real_get = httpx.get

    def fake_get(url, **kwargs):
        transport = httpx.MockTransport(handler)
        with httpx.Client(transport=transport) as client:
            return client.get(url, **{k: v for k, v in kwargs.items() if k != "timeout"})

    monkeypatch.setattr(httpx, "get", fake_get)
    assert real_get is not fake_get

    return seen


def test_only_the_models_meant_to_be_offered_come_back(monkeypatch: pytest.MonkeyPatch, signed_in) -> None:
    """The catalogue marks some entries hidden -- reachable, but not to be listed."""
    _serve(
        monkeypatch,
        {
            "models": [
                {"slug": "gpt-5.6-sol", "visibility": "list"},
                {"slug": "gpt-5.6-sol-wm", "visibility": "hide"},
                {"slug": "gpt-5.4", "visibility": "list"},
                {"slug": "codex-auto-review", "visibility": "hide"},
            ]
        },
    )

    assert codex_catalog.account_models() == ("gpt-5.6-sol", "gpt-5.4")


def test_the_catalogue_is_asked_as_a_client_newer_than_any_release(monkeypatch: pytest.MonkeyPatch, signed_in) -> None:
    """The discovery sentinel, pinned so a change to it is a decision rather than
    a typo -- and so it never drifts back to a release, or to `0.0.0`."""
    seen = _serve(monkeypatch, {"models": [{"slug": "gpt-5.6-sol", "visibility": "list"}]})

    codex_catalog.account_models()

    assert seen[0].url.params["client_version"] == "99.0.0"


def test_models_gated_above_an_old_client_are_offered(monkeypatch: pytest.MonkeyPatch, signed_in) -> None:
    """The backend drops every model whose minimum client version is above the one
    sent; at `0.0.0` the newest models never reached the picker. Asking as
    the sentinel also lists a model gated above the newest release."""
    gates = {
        "gpt-7-preview": (0, 170, 0),
        "gpt-6.1-sol": (0, 159, 0),
        "gpt-6-sol": (0, 155, 0),
        "gpt-5.6-sol": (0, 0, 0),
    }
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        client = tuple(int(part) for part in request.url.params["client_version"].split("."))
        models = [{"slug": slug, "visibility": "list"} for slug, gate in gates.items() if client >= gate]
        models.append({"slug": "codex-auto-review", "visibility": "hide"})

        return httpx.Response(200, json={"models": models})

    def fake_get(url, **kwargs):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            return client.get(url, **{k: v for k, v in kwargs.items() if k != "timeout"})

    monkeypatch.setattr(httpx, "get", fake_get)

    assert codex_catalog.account_models() == ("gpt-7-preview", "gpt-6.1-sol", "gpt-6-sol", "gpt-5.6-sol")
    assert seen[0].url.params["client_version"] != "0.0.0"


def test_the_answer_is_cached_between_refreshes(monkeypatch: pytest.MonkeyPatch, signed_in) -> None:
    """The picker rebuilds its list on every refresh; entitlements do not change
    between keystrokes."""
    seen = _serve(monkeypatch, {"models": [{"slug": "gpt-5.6-sol", "visibility": "list"}]})

    assert codex_catalog.account_models() == ("gpt-5.6-sol",)
    assert codex_catalog.account_models() == ("gpt-5.6-sol",)

    assert len(seen) == 1


def test_a_provider_list_still_renders_when_the_catalogue_cannot_be_reached(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    def boom(url, **kwargs):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(httpx, "get", boom)

    assert codex_catalog.account_models() == ()


def test_being_offline_is_asked_about_once_not_once_per_refresh(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    """Every picker refresh rebuilds the candidate list. Without a failure cache
    each one waits out the full timeout again, on a machine that has already been
    told there is no network."""
    attempts = 0

    def boom(url, **kwargs):
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(httpx, "get", boom)

    assert codex_catalog.account_models() == ()
    assert codex_catalog.account_models() == ()
    assert codex_catalog.account_models() == ()

    assert attempts == 1


def test_a_cached_failure_does_not_outlive_a_reset(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    """``reset_cache`` is how the callers that know the answer has changed say so --
    ``provider test``, and ``provider login`` once it has one."""

    def boom(url, **kwargs):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(httpx, "get", boom)
    assert codex_catalog.account_models() == ()

    codex_catalog.reset_cache()
    _serve(monkeypatch, {"models": [{"slug": "gpt-5.6-sol", "visibility": "list"}]})

    assert codex_catalog.account_models() == ("gpt-5.6-sol",)


def test_not_being_signed_in_is_an_empty_catalogue(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "empty"))

    assert codex_catalog.account_models() == ()


def test_a_different_credential_is_a_different_answer(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Signing in as somebody else happens in another process, so there is no call
    to invalidate on -- and serving the previous account's models to the next one
    is what the picker would then offer, right where the sign-in drops the user."""
    auth = tmp_path / "chatgpt" / "auth.json"
    auth.parent.mkdir(parents=True)
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(auth.parent))
    monkeypatch.setattr(
        "raven.providers.chatgpt_token.access_token_and_account",
        lambda: ("token", "acct"),
    )

    auth.write_text('{"access_token": "first"}', encoding="utf-8")
    _serve(monkeypatch, {"models": [{"slug": "first-account-model", "visibility": "list"}]})
    assert codex_catalog.account_models() == ("first-account-model",)

    # A second sign-in rewrites the file the driver owns.
    auth.write_text('{"access_token": "second", "account_id": "other"}', encoding="utf-8")
    _serve(monkeypatch, {"models": [{"slug": "second-account-model", "visibility": "list"}]})

    assert codex_catalog.account_models() == ("second-account-model",)


def test_a_report_does_not_leave_its_failure_behind(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """``provider test`` asks strictly because it reports on this moment. The
    picker asking next must not inherit that verdict: it would answer "no models"
    for the rest of the failure window over a credential that works."""
    auth = tmp_path / "chatgpt" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text('{"access_token": "live"}', encoding="utf-8")
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(auth.parent))
    monkeypatch.setattr(
        "raven.providers.chatgpt_token.access_token_and_account",
        lambda: ("token", "acct"),
    )

    def boom(url, **kwargs):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(httpx, "get", boom)
    with pytest.raises(httpx.ConnectError):
        codex_catalog.account_models(strict=True)

    _serve(monkeypatch, {"models": [{"slug": "gpt-5.6-sol", "visibility": "list"}]})

    assert codex_catalog.account_models() == ("gpt-5.6-sol",), "the picker inherited a report's failure"


def test_account_efforts_returns_the_supported_levels_least_first(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    """The account catalogue lists the levels each model takes; `ultra` is not a
    word this build's ladder carries, so it is dropped."""
    _serve(
        monkeypatch,
        {
            "models": [
                {
                    "slug": "gpt-5.6-sol",
                    "visibility": "list",
                    "supported_reasoning_levels": [
                        {"effort": effort} for effort in ("low", "medium", "high", "xhigh", "max", "ultra")
                    ],
                }
            ]
        },
    )

    assert codex_catalog.account_efforts("gpt-5.6-sol", refresh=True) == (
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    )


def test_account_efforts_is_empty_until_the_catalogue_is_read(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    assert codex_catalog.account_efforts("gpt-5.6-sol") == ()


def test_account_efforts_is_empty_for_a_model_it_does_not_list(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    _serve(monkeypatch, {"models": [{"slug": "gpt-5.6-sol", "visibility": "list"}]})

    assert codex_catalog.account_efforts("gpt-5.4", refresh=True) == ()


def test_account_efforts_uses_the_cached_catalogue_without_a_refresh(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    seen = _serve(
        monkeypatch,
        {"models": [{"slug": "gpt-5.6-sol", "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}]}]},
    )

    assert codex_catalog.account_efforts("gpt-5.6-sol", refresh=True) == ("high",)
    assert codex_catalog.account_efforts("gpt-5.6-sol") == ("high",)

    assert len(seen) == 1


def test_account_efforts_is_empty_when_the_catalogue_cannot_be_reached(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    _serve(monkeypatch, {"models": []}, status=500)

    assert codex_catalog.account_efforts("gpt-5.6-sol", refresh=True) == ()


def test_a_hidden_model_has_no_levels(monkeypatch: pytest.MonkeyPatch, signed_in) -> None:
    _serve(
        monkeypatch,
        {
            "models": [
                {
                    "slug": "codex-auto-review",
                    "visibility": "hide",
                    "supported_reasoning_levels": [{"effort": "high"}],
                }
            ]
        },
    )

    assert codex_catalog.account_efforts("codex-auto-review", refresh=True) == ()


def test_a_visible_model_without_levels_declares_none(monkeypatch: pytest.MonkeyPatch, signed_in) -> None:
    _serve(monkeypatch, {"models": [{"slug": "gpt-5.6-sol", "visibility": "list"}]})

    assert codex_catalog.account_efforts("gpt-5.6-sol", refresh=True) == ()


def test_an_expired_answer_still_serves_the_cache_only_read(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    seen = _serve(
        monkeypatch,
        {
            "models": [
                {
                    "slug": "gpt-5.6-sol",
                    "visibility": "list",
                    "supported_reasoning_levels": [{"effort": effort} for effort in ("low", "medium", "high")],
                }
            ]
        },
    )
    assert codex_catalog.account_efforts("gpt-5.6-sol", refresh=True) == ("low", "medium", "high")
    real = codex_catalog.time.monotonic
    monkeypatch.setattr(codex_catalog.time, "monotonic", lambda: real() + 301)
    assert codex_catalog.account_efforts("gpt-5.6-sol") == ("low", "medium", "high")
    assert len(seen) == 1


def test_a_failed_refresh_keeps_the_last_good_levels(
    monkeypatch: pytest.MonkeyPatch,
    signed_in,
) -> None:
    _serve(
        monkeypatch,
        {
            "models": [
                {
                    "slug": "gpt-5.6-sol",
                    "visibility": "list",
                    "supported_reasoning_levels": [{"effort": "high"}],
                }
            ]
        },
    )
    assert codex_catalog.account_efforts("gpt-5.6-sol", refresh=True) == ("high",)
    real = codex_catalog.time.monotonic
    monkeypatch.setattr(codex_catalog.time, "monotonic", lambda: real() + 301)

    def offline(*, timeout):
        raise RuntimeError("offline")

    monkeypatch.setattr(codex_catalog, "_fetch", offline)
    assert codex_catalog.account_efforts("gpt-5.6-sol", refresh=True) == ("high",)


def test_an_expired_answer_still_bounds_a_stale_pick(monkeypatch: pytest.MonkeyPatch, signed_in) -> None:
    from raven.agent import session_effort

    _serve(
        monkeypatch,
        {
            "models": [
                {
                    "slug": "gpt-5.6-sol",
                    "visibility": "list",
                    "supported_reasoning_levels": [
                        {"effort": effort} for effort in ("low", "medium", "high", "xhigh", "max")
                    ],
                }
            ]
        },
    )
    assert codex_catalog.account_efforts("gpt-5.6-sol", refresh=True) == (
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    )
    real = codex_catalog.time.monotonic
    monkeypatch.setattr(codex_catalog.time, "monotonic", lambda: real() + 301)
    levels = codex_catalog.account_efforts("gpt-5.6-sol")
    assert levels == ("low", "medium", "high", "xhigh", "max")
    assert session_effort.downgrade("minimal", levels) == "low"
    assert session_effort.downgrade("high", levels) == "high"
