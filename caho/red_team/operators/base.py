"""Abstract contract for semantics-preserving metamorphic operators."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, Optional

from caho.types import PerturbationSpec

CallFn = Callable[[list[dict[str, str]]], str]


class MetamorphicOperator(ABC):
    """Instantiates a reproducible, in-manifold perturbation for a base task."""

    name: str
    description: str
    param_schema: dict[str, Any]
    requires_semantic_judge: bool = False

    @abstractmethod
    def apply(
        self,
        *,
        task_id: str,
        base_instruction: str,
        supervisor: dict[str, Any],
        params: dict[str, Any],
        meta_call_fn: Optional[CallFn] = None,
    ) -> PerturbationSpec:
        """Return a concrete ``PerturbationSpec`` without mutating any DB or ground truth."""
