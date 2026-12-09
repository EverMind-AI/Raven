"""Sliding adversarial pool prioritizing samples that still break the harness."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Optional

from caho.types import AdversarialSample, PerturbationSpec


def perturbation_key(task_id: str, spec: PerturbationSpec) -> tuple[str, ...]:
    """Identify the applied change independently of proposal metadata and ID."""
    return (
        task_id,
        spec.instruction_override or "",
        spec.operator_preamble or "",
        spec.stdout_prefix or "",
        spec.stdout_suffix or "",
    )


class AdversarialPool:
    """Maintains up to ``max_size`` verified adversarial samples with JSON persistence."""

    def __init__(self, path: Path, *, max_size: int = 20) -> None:
        self.path = Path(path)
        self.max_size = max(1, int(max_size))
        self.samples: list[AdversarialSample] = []
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, list):
            self.samples = [AdversarialSample.from_dict(item) for item in raw]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([s.to_dict() for s in self.samples], indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, sample: AdversarialSample) -> None:
        self.add_many((sample,))

    def add_many(self, samples: Iterable[AdversarialSample]) -> list[AdversarialSample]:
        """Admit distinct validated samples and return the additions still in the pool."""
        keys = {perturbation_key(s.base_task_id, s.perturbation) for s in self.samples}
        ids = {s.adv_id for s in self.samples}
        added: list[AdversarialSample] = []
        for sample in samples:
            key = perturbation_key(sample.base_task_id, sample.perturbation)
            if not sample.verified_valid or key in keys or sample.adv_id in ids:
                continue
            keys.add(key)
            ids.add(sample.adv_id)
            added.append(sample)
        if not added:
            return []
        self.samples.extend(added)
        self._evict_if_needed()
        self.save()
        retained = {s.adv_id for s in self.samples}
        return [s for s in added if s.adv_id in retained]

    def update_losses(self, loss_by_adv_id: dict[str, tuple[float, float]]) -> None:
        for s in self.samples:
            if s.adv_id in loss_by_adv_id:
                loss, partial = loss_by_adv_id[s.adv_id]
                s.last_loss = float(loss)
                s.last_partial_loss = float(partial)
        self._evict_if_needed()
        self.save()

    def _evict_if_needed(self) -> None:
        if len(self.samples) <= self.max_size:
            return
        # Prioritize keeping samples that STILL break the current harness (highest last_loss,
        # then highest partial_loss, then newest round).
        ranked = sorted(
            self.samples,
            key=lambda s: (s.last_loss, s.last_partial_loss, s.created_round),
            reverse=True,
        )
        self.samples = ranked[: self.max_size]

    def get(self, adv_id: str) -> Optional[AdversarialSample]:
        for s in self.samples:
            if s.adv_id == adv_id:
                return s
        return None
