"""Contract tests for the bundled-catalogue refresh script.

``scripts/refresh_provider_registry.py`` turns an upstream catalogue into the
three shipped data files. Three of its behaviours are load-bearing and otherwise
unobserved by the generated output:

* the ``canonical_model_id`` fallback, without which every reseller's copy of a
  model becomes its own canonical row -- 958 rows silently grew to 2784 the last
  time it was dropped, with the whole suite still green;
* the pre-write coverage floor, the only thing that stops a future schema the
  flat reader no longer understands from overwriting the catalogue with rows
  that carry no prices and no tags;
* the recorded source, which must name the revision the rows actually came from
  -- the commit for a tree, the content hash for the rendered fallback file.
"""

from __future__ import annotations

import hashlib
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


def test_coverage_floor_rejects_a_catalogue_missing_prices_or_tags() -> None:
    good = [{"id": f"m{i}", "pricing": {"input": {}}, "capabilities": ["reasoning"]} for i in range(10)]
    assert refresh.catalogue_coverage_error(good) is None
    assert refresh.catalogue_coverage_error([]) == "refusing to write: the built catalogue is empty"
    assert "pricing" in (refresh.catalogue_coverage_error([{**row, "pricing": None} for row in good]) or "")
    assert "capabilities" in (refresh.catalogue_coverage_error([{**row, "capabilities": None} for row in good]) or "")


def _coverage_rows(*, priced: int, tagged: int, total: int = 100) -> list[dict]:
    """``total`` rows, the first ``priced``/``tagged`` of which carry each field."""
    return [
        {
            "id": f"m{i}",
            "pricing": {"input": {}} if i < priced else None,
            "capabilities": ["reasoning"] if i < tagged else None,
        }
        for i in range(total)
    ]


def test_the_priced_floor_rejects_a_catalogue_just_below_it() -> None:
    """79% priced is refused, not only a catalogue with no prices at all.

    Without this, the floor could be lowered to any value and the suite stays
    green until a refresh ships rows a picker cannot price.
    """
    error = refresh.catalogue_coverage_error(_coverage_rows(priced=79, tagged=100))
    assert error is not None
    assert "pricing" in error


def test_the_priced_floor_accepts_a_catalogue_just_above_it() -> None:
    assert refresh.catalogue_coverage_error(_coverage_rows(priced=81, tagged=100)) is None


def test_the_tagged_floor_rejects_a_catalogue_just_below_it() -> None:
    """49% tagged is refused, not only a catalogue with no tags at all."""
    error = refresh.catalogue_coverage_error(_coverage_rows(priced=100, tagged=49))
    assert error is not None
    assert "capabilities" in error


def test_the_tagged_floor_accepts_a_catalogue_just_above_it() -> None:
    assert refresh.catalogue_coverage_error(_coverage_rows(priced=100, tagged=51)) is None


def test_main_refuses_to_write_a_catalogue_without_prices(monkeypatch, capsys) -> None:
    """Zero priced rows must abort before any file is touched."""
    providers = {
        "anthropic": {
            "name": "Anthropic",
            "models": {"claude-opus-5-5": {"name": "Claude Opus 5.5"}},
        }
    }
    monkeypatch.setattr(refresh, "resolve_sha", lambda: "0" * 40)
    monkeypatch.setattr(refresh, "_fetch", lambda url: b"")
    monkeypatch.setattr(refresh, "read_catalogue", lambda payload: (providers, {}))
    monkeypatch.setattr(refresh, "reachable_providers", lambda catalogue: {"anthropic"})
    monkeypatch.setattr(refresh, "read_curated", lambda path: [])

    writes: list[object] = []

    def fake_write(path, payload):
        writes.append(path)
        return 0.0

    monkeypatch.setattr(refresh, "_write", fake_write)

    assert refresh.main() == 1
    assert writes == []
    err = capsys.readouterr().err
    assert "refusing to write" in err
    assert "pricing" in err


def test_the_shipped_catalogue_clears_the_coverage_floor() -> None:
    """The floor must stay below what the bundled data actually carries.

    Raised above the real coverage, every refresh would refuse to write; this
    holds the thresholds to the data they are meant to protect.
    """
    models = json.loads(refresh.MODELS.read_text(encoding="utf-8"))["models"]
    assert refresh.catalogue_coverage_error(models) is None


def test_source_provenance_hashes_api_json_content_not_the_repo_commit() -> None:
    """``api.json`` is not the file the commit describes, so it is not what ``sha`` records.

    The commit names the tree the rendering came from; two renderings of that
    tree can differ, so recording it leaves a reader unable to say which
    catalogue these rows are. The content hash answers that, and ``sha_kind``
    keeps it from being mistaken for a commit.
    """
    payload = b'{"anthropic":{"models":{"claude-opus-5-5":{}}}}'
    source = refresh.source_provenance(ref="api.json", commit_sha="0" * 40, payload=payload)

    assert source["ref"] == "api.json"
    assert source["sha"] == "5e30045275faf18b46ed0b712588369da0eb66589f5b360e43f7c2bbeddd626f"
    assert len(source["sha"]) == 64
    assert source["sha_kind"] == "content"
    assert source["sha"] != "0" * 40


def test_source_provenance_keeps_the_commit_for_a_git_ref() -> None:
    source = refresh.source_provenance(ref=refresh.REF, commit_sha="a" * 40)

    assert source == {"repo": refresh.REPO, "ref": refresh.REF, "sha": "a" * 40, "sha_kind": "commit"}


def test_main_writes_the_api_json_content_hash_into_the_source(monkeypatch) -> None:
    """The generator must carry the content form out, not only the helper compute it."""
    api = json.dumps(
        {
            "anthropic": {
                "name": "Anthropic",
                "models": {
                    "claude-opus-5-5": {
                        "name": "Claude Opus 5.5",
                        "tool_call": True,
                        "cost": {"input": 5, "output": 25},
                    }
                },
            }
        }
    ).encode("utf-8")
    schema_two = {"anthropic": {"name": "Anthropic", "models": {"claude-opus-5-5": {"schema": 2}}}}
    monkeypatch.setattr(refresh, "resolve_sha", lambda: "0" * 40)
    monkeypatch.setattr(refresh, "_fetch", lambda url: api if url == refresh.API_JSON else b"")
    monkeypatch.setattr(refresh, "read_catalogue", lambda payload: (schema_two, {}))
    monkeypatch.setattr(refresh, "reachable_providers", lambda catalogue: {"anthropic"})
    monkeypatch.setattr(refresh, "read_curated", lambda path: [])

    writes: dict[object, dict] = {}

    def fake_write(path, payload):
        writes[path] = payload
        return 0.0

    monkeypatch.setattr(refresh, "_write", fake_write)

    assert refresh.main() == 0
    source = writes[refresh.MODELS]["_source"]
    assert source == {
        "repo": refresh.REPO,
        "ref": "api.json",
        "sha": hashlib.sha256(api).hexdigest(),
        "sha_kind": "content",
    }
    assert writes[refresh.MODELS]["version"] == source["sha"]
