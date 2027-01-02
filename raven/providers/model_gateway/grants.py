"""Prepare a single sensitive install after Host preflight and connection lookup."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Literal

from raven.utils.model_gateway import ContractError, Device, GrantInstall, RoutePlan

if TYPE_CHECKING:
    from raven.config.schema import Config
    from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy


def prepare_grant(
    keys: GatewayKeys,
    plan: RoutePlan,
    *,
    config: Config,
    subject: str,
    device: Device,
    dispatch_id: str,
    task: str,
    purpose: Literal["dispatch", "test", "connect", "browse", "sync", "probe", "refresh", "warmup"] = "dispatch",
    requires_inference: bool = False,
    expected: ProviderKeyPolicy | None = None,
) -> GrantInstall | None:
    """Issue only for a new dispatch or an explicit inference check. Reconcile lost receipts by target."""
    if type(purpose) is not str or type(requires_inference) is not bool:
        raise ContractError()
    if purpose in ("browse", "sync", "probe", "refresh", "warmup"):
        return None
    if purpose in ("test", "connect"):
        if not requires_inference:
            return None
    elif purpose != "dispatch":
        raise ContractError()
    return keys.issue(
        plan,
        config=config,
        subject=subject,
        device=device,
        dispatch_id=dispatch_id,
        task=task,
        grant_id=secrets.token_urlsafe(24),
        expected=expected,
    )
