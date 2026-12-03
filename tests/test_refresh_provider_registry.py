"""Contract tests for the bundled-catalogue refresh script.

``scripts/refresh_provider_registry.py`` turns an upstream catalogue into the
three shipped data files. One of its behaviours is load-bearing and otherwise
unobserved by the generated output: the ``canonical_model_id`` fallback, without
which every reseller's copy of a model becomes its own canonical row -- 958 rows
silently grew to 2784 the last time it was dropped, with the whole suite green.
"""

from __future__ import annotations

import json

from scripts import refresh_provider_registry as refresh


def _api_payload() -> dict:
    """A minimal ``api.json``: one vendor row and two resellers pointing at it."""
    return {
        "anthropic": {
            "name": "Anthropic",
            "models": {
                "claude-opus-5-5": {
                    "name": "Claude Opus 5.5",
                    "tool_call": True,
                    "cost": {"input": 5, "output": 25},
                }
            },
        },
        "reseller_a": {
            "name": "Reseller A",
            "models": {
                "claude-opus-5-5": {
                    "canonical_model_id": "anthropic/claude-opus-5-5",
                    "cost": {"input": 6, "output": 30},
                }
            },
        },
        "reseller_b": {
            "name": "Reseller B",
            "models": {
                "claude-opus-5-5": {
                    "canonical_model_id": "anthropic/claude-opus-5-5",
                }
            },
        },
    }


def _build(payload: dict):
    providers, canonical = refresh.read_api_json(json.dumps(payload).encode("utf-8"))
    wanted = set(providers)
    rows, used = refresh.build_provider_models(providers, canonical, wanted=wanted)
    models = refresh.build_models(providers, canonical, used)
    return rows, used, models


def test_canonical_model_id_folds_reseller_rows_onto_the_vendor() -> None:
    """Two reseller entries with one ``canonical_model_id`` are one model.

    The count is pinned rather than asserted "at least one": dropping the
    fallback files each reseller under its own ref and yields three model rows,
    which is exactly the quiet tripling this test exists to catch.
    """
    rows, used, models = _build(_api_payload())

    assert set(used) == {"anthropic/claude-opus-5-5"}
    assert [row["id"] for row in models] == ["anthropic/claude-opus-5-5"]
    assert len(models) == 1
    assert len(rows) == 3
    assert models[0]["pricing"]["input"] == {"currency": "USD", "perMillionTokens": 5}
