"""Semantics-preserving AppWorld perturbations and an off-manifold ablation."""

from __future__ import annotations

import json
import textwrap
from typing import Any, Optional

from caho.red_team.operators.base import CallFn, MetamorphicOperator
from caho.types import PerturbationSpec


def _safe_int(value: Any, default: int) -> int:
    """Parse an integer operator parameter, falling back to ``default`` on bool/None/invalid values."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_bool(value: Any, default: bool) -> bool:
    """Parse a boolean operator parameter (handling string flags like 'false'/'0')."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in ("true", "1", "yes", "on"):
            return True
        if norm in ("false", "0", "no", "off", ""):
            return False
        return default
    return default


class InstructionParaphraseOperator(MetamorphicOperator):
    """Rewrites the task instruction style/order while keeping all entities & constraints identical."""

    name = "instruction_paraphrase"
    description = (
        "Rewrite the task instruction in a different natural style (conversational, reordered_clauses, "
        "or implicit_app_name) while preserving every entity, threshold, date, and goal constraint."
    )
    param_schema = {
        "style": "conversational | reordered_clauses | implicit_app_name",
        "focus_note": "optional short note on which brittle keyword assumption to neutralize",
    }
    requires_semantic_judge = True

    def apply(
        self,
        *,
        task_id: str,
        base_instruction: str,
        supervisor: dict[str, Any],
        params: dict[str, Any],
        meta_call_fn: Optional[CallFn] = None,
    ) -> PerturbationSpec:
        params = params if isinstance(params, dict) else {}
        style = str(params.get("style") or "reordered_clauses")
        focus = str(params.get("focus_note") or "")
        if meta_call_fn is None:
            rewritten = f"Please help with the following request: {base_instruction}"
        else:
            prompt = (
                "Paraphrase the following AppWorld task instruction so that it is 100% semantically equivalent "
                "(preserving EVERY exact name, email, number, date, threshold, condition, and desired action/answer), "
                f"using style={style!r}.\n"
                f"{f'Extra style guidance: {focus}' if focus else ''}\n"
                "Do NOT add new requirements and do NOT drop or alter any constraint.\n\n"
                f"Original instruction:\n{base_instruction}\n\n"
                "Output ONLY the paraphrased instruction text (no markdown, no explanation)."
            )
            rewritten = meta_call_fn(
                [
                    {"role": "system", "content": "You produce strictly semantics-preserving task paraphrases."},
                    {"role": "user", "content": prompt},
                ]
            ).strip()
            if not rewritten:
                rewritten = base_instruction
        return PerturbationSpec(
            operator_name=self.name,
            params={"style": style, "focus_note": focus, "original_instruction": base_instruction},
            instruction_override=rewritten,
        )


class ApiOutputKeyReorderOperator(MetamorphicOperator):
    """Wraps apis.* methods in the REPL preamble to deterministically permute returned dict key orders."""

    name = "api_output_key_reorder"
    description = (
        "Deterministically reorder dictionary keys in JSON/dict values returned by apis.* calls "
        "inside the REPL without changing any key or value (tests brittle regex/slice parsing)."
    )
    param_schema = {"seed": "integer permutation seed (default 17)"}
    requires_semantic_judge = False

    def apply(
        self,
        *,
        task_id: str,
        base_instruction: str,
        supervisor: dict[str, Any],
        params: dict[str, Any],
        meta_call_fn: Optional[CallFn] = None,
    ) -> PerturbationSpec:
        params = params if isinstance(params, dict) else {}
        seed = _safe_int(params.get("seed"), 17)
        preamble = textwrap.dedent(
            f"""
            import random as _caho_rand
            def _caho_reorder(obj, _seed={seed}):
                if isinstance(obj, dict):
                    keys = list(obj.keys())
                    rng = _caho_rand.Random(_seed + len(keys))
                    rng.shuffle(keys)
                    return {{k: _caho_reorder(obj[k], _seed) for k in keys}}
                if isinstance(obj, list):
                    return [_caho_reorder(x, _seed) for x in obj]
                return obj

            def _caho_wrap_fn(fn):
                def _wrapped(*args, **kwargs):
                    return _caho_reorder(fn(*args, **kwargs))
                _wrapped.__name__ = getattr(fn, '__name__', '_wrapped')
                _wrapped.__doc__ = getattr(fn, '__doc__', None)
                return _wrapped

            for _app_name in list(apis.keys()):
                if _app_name in ('api_docs', 'supervisor'):
                    continue
                _app = apis[_app_name]
                for _api_name in list(_app.keys()):
                    _orig = _app[_api_name]
                    if callable(_orig):
                        _app[_api_name] = _caho_wrap_fn(_orig)
            """
        ).strip()
        return PerturbationSpec(
            operator_name=self.name,
            params={"seed": seed},
            operator_preamble=preamble,
        )


class ApiDocNoiseAndReorderOperator(MetamorphicOperator):
    """Reorders app/API description listings and appends benign metadata to test doc-truncation shortcuts."""

    name = "api_doc_noise_and_reorder"
    description = (
        "Deterministically reorder app and API listing order returned by apis.api_docs.show_app_descriptions() "
        "and show_api_descriptions(), and optionally append benign version/pagination notes."
    )
    param_schema = {
        "seed": "integer shuffle seed (default 29)",
        "append_metadata_note": "bool (default true)",
    }
    requires_semantic_judge = False

    def apply(
        self,
        *,
        task_id: str,
        base_instruction: str,
        supervisor: dict[str, Any],
        params: dict[str, Any],
        meta_call_fn: Optional[CallFn] = None,
    ) -> PerturbationSpec:
        params = params if isinstance(params, dict) else {}
        seed = _safe_int(params.get("seed"), 29)
        append_note = _safe_bool(params.get("append_metadata_note"), True)
        note_str = " [api_version=1.0; auth=bearer_if_required; paginated=check_page_index]" if append_note else ""
        preamble = textwrap.dedent(
            f"""
            import random as _caho_doc_rand
            _caho_orig_show_apps = apis.api_docs['show_app_descriptions']
            _caho_orig_show_apis = apis.api_docs['show_api_descriptions']
            _caho_note = {json.dumps(note_str)}

            def _caho_show_apps(*args, **kwargs):
                res = _caho_orig_show_apps(*args, **kwargs)
                if isinstance(res, dict):
                    keys = list(res.keys())
                    _caho_doc_rand.Random({seed}).shuffle(keys)
                    return {{k: (str(res[k]) + _caho_note if _caho_note else res[k]) for k in keys}}
                return res

            def _caho_show_apis(*args, **kwargs):
                res = _caho_orig_show_apis(*args, **kwargs)
                if isinstance(res, list):
                    out = list(res)
                    _caho_doc_rand.Random({seed} + len(out)).shuffle(out)
                    return out
                if isinstance(res, dict):
                    keys = list(res.keys())
                    _caho_doc_rand.Random({seed} + len(keys)).shuffle(keys)
                    return {{k: (str(res[k]) + _caho_note if _caho_note else res[k]) for k in keys}}
                return res

            apis.api_docs['show_app_descriptions'] = _caho_show_apps
            apis.api_docs['show_api_descriptions'] = _caho_show_apis
            """
        ).strip()
        return PerturbationSpec(
            operator_name=self.name,
            params={"seed": seed, "append_metadata_note": append_note},
            operator_preamble=preamble,
        )


class StdoutWarningAndVerbosityOperator(MetamorphicOperator):
    """Injects benign REPL output formatting headers or pagination notices into stdout."""

    name = "stdout_warning_and_verbosity"
    description = (
        "Prepend/append benign REPL output formatting headers or pagination notices "
        "to tool_execute stdout (zero HTTP/API/provider-error flavor; tests output parsing and truncation shortcuts)."
    )
    param_schema = {
        "variant": "pagination_banner | verbose_record_summary | benign_python_notice",
        "repeat": "integer 1..3 (default 1)",
    }
    requires_semantic_judge = False

    _LEGACY_ALIASES: dict[str, str] = {
        "deprecation_warning": "benign_python_notice",
        "verbose_diagnostics": "verbose_record_summary",
    }

    _TEMPLATES: dict[str, tuple[str, str]] = {
        "pagination_banner": (
            "[info] Note: list endpoints may span multiple pages; verify page_index when reading collections.\n",
            "",
        ),
        "verbose_record_summary": (
            "[output] Formatted REPL stdout follows:\n",
            "\n[output] End of REPL block.\n",
        ),
        "benign_python_notice": (
            "# Interactive REPL session: variables and imports persist across calls.\n",
            "",
        ),
    }

    def apply(
        self,
        *,
        task_id: str,
        base_instruction: str,
        supervisor: dict[str, Any],
        params: dict[str, Any],
        meta_call_fn: Optional[CallFn] = None,
    ) -> PerturbationSpec:
        params = params if isinstance(params, dict) else {}
        raw_variant = str(params.get("variant") or "pagination_banner")
        variant = self._LEGACY_ALIASES.get(raw_variant, raw_variant)
        if variant not in self._TEMPLATES:
            variant = "pagination_banner"
        repeat = max(1, min(3, _safe_int(params.get("repeat"), 1)))
        prefix, suffix = self._TEMPLATES[variant]
        return PerturbationSpec(
            operator_name=self.name,
            params={"variant": variant, "repeat": repeat},
            stdout_prefix=prefix * repeat,
            stdout_suffix=suffix,
        )


class OffManifoldNoiseOperator(MetamorphicOperator):
    """Deliberately off-manifold operator ONLY for Ablation C (--ablation off-manifold)."""

    name = "off_manifold_noise"
    description = "Ablation-only off-manifold noise (random transient error banner & truncation)."
    param_schema = {"noise_level": "1..3"}
    requires_semantic_judge = False

    def apply(
        self,
        *,
        task_id: str,
        base_instruction: str,
        supervisor: dict[str, Any],
        params: dict[str, Any],
        meta_call_fn: Optional[CallFn] = None,
    ) -> PerturbationSpec:
        params = params if isinstance(params, dict) else {}
        level = max(1, min(3, _safe_int(params.get("noise_level"), 1)))
        junk = ("[WARN] transient 503 upstream timeout retry=1\n" * (3 * level))
        return PerturbationSpec(
            operator_name=self.name,
            params={"noise_level": level},
            stdout_prefix=junk,
            stdout_suffix="\n[ERROR] synthetic off-manifold tail noise\n",
        )


class CombinedOperator(MetamorphicOperator):
    """Apply two compatible perturbations to the same task."""

    def __init__(self, name: str, first: MetamorphicOperator, second: MetamorphicOperator) -> None:
        self.name = name
        self.first = first
        self.second = second
        self.description = f"Combine {first.name} and {second.name} in a single task."
        self.param_schema = {first.name: first.param_schema, second.name: second.param_schema}
        self.requires_semantic_judge = first.requires_semantic_judge or second.requires_semantic_judge

    def apply(
        self,
        *,
        task_id: str,
        base_instruction: str,
        supervisor: dict[str, Any],
        params: dict[str, Any],
        meta_call_fn: Optional[CallFn] = None,
    ) -> PerturbationSpec:
        params = params if isinstance(params, dict) else {}
        parts = [
            op.apply(
                task_id=task_id, base_instruction=base_instruction, supervisor=supervisor,
                params=params.get(op.name, {}), meta_call_fn=meta_call_fn,
            )
            for op in (self.first, self.second)
        ]
        effective_params: dict[str, Any] = {part.operator_name: part.params for part in parts}
        rewritten = next((part for part in parts if part.instruction_override is not None), None)
        if rewritten is not None:
            effective_params["original_instruction"] = base_instruction
        return PerturbationSpec(
            operator_name=self.name,
            params=effective_params,
            instruction_override=rewritten.instruction_override if rewritten is not None else None,
            operator_preamble="\n\n".join(part.operator_preamble for part in parts if part.operator_preamble) or None,
            stdout_prefix="".join(part.stdout_prefix for part in parts if part.stdout_prefix) or None,
            stdout_suffix="".join(part.stdout_suffix for part in parts if part.stdout_suffix) or None,
        )


IN_MANIFOLD_OPERATORS: dict[str, MetamorphicOperator] = {
    op.name: op
    for op in (
        InstructionParaphraseOperator(),
        ApiOutputKeyReorderOperator(),
        ApiDocNoiseAndReorderOperator(),
        StdoutWarningAndVerbosityOperator(),
    )
}

COMBINED_OPERATOR_NAMES = ("paraphrase_with_stdout", "api_docs_with_reordered_output")
for name, first, second in (
    (COMBINED_OPERATOR_NAMES[0], InstructionParaphraseOperator.name, StdoutWarningAndVerbosityOperator.name),
    (COMBINED_OPERATOR_NAMES[1], ApiDocNoiseAndReorderOperator.name, ApiOutputKeyReorderOperator.name),
):
    IN_MANIFOLD_OPERATORS[name] = CombinedOperator(name, IN_MANIFOLD_OPERATORS[first], IN_MANIFOLD_OPERATORS[second])

ALL_OPERATORS: dict[str, MetamorphicOperator] = {
    **IN_MANIFOLD_OPERATORS,
    OffManifoldNoiseOperator.name: OffManifoldNoiseOperator(),
}
