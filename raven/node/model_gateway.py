"""Decode public Node controls and expose the shared gateway records on the Node API."""

from typing import Any

from raven.node import protocol
from raven.utils.model_gateway import (
    ConfigApplied,
    ConfigApply,
    ContractError,
    Device,
    DispatchStatus,
    Grant,
    GrantInstall,
    GrantReceipt,
    GrantTarget,
    LocalToken,
    Protocol,
    Refusal,
    RoutePlan,
    TokenUsage,
    UsageAck,
    UsageBatch,
    UsageEvent,
    UsagePull,
    _require,
)

__all__ = [
    "ConfigApplied",
    "ConfigApply",
    "ContractError",
    "Device",
    "DispatchStatus",
    "Grant",
    "GrantInstall",
    "GrantReceipt",
    "GrantTarget",
    "LocalToken",
    "Protocol",
    "Refusal",
    "RoutePlan",
    "TokenUsage",
    "UsageAck",
    "UsageBatch",
    "UsageEvent",
    "UsagePull",
    "public_params",
]


def public_params(method: str, params: Any, *, device: Device) -> ConfigApply | GrantTarget | UsagePull | UsageAck:
    """Validate against the authenticated peer. Sensitive install has no ordinary decode path."""
    if method == protocol.MODEL_CONFIG_APPLY:
        request = ConfigApply.from_wire(params)
    elif method in (protocol.MODEL_GRANT_REVOKE, protocol.DISPATCH_STATUS, protocol.DISPATCH_RECONCILE):
        request = GrantTarget.from_wire(params)
    elif method == protocol.USAGE_PULL:
        request = UsagePull.from_wire(params)
    elif method == protocol.USAGE_ACK:
        request = UsageAck.from_wire(params)
    else:
        raise ContractError()
    _require(request.device == device, Refusal.DEVICE_MISMATCH)
    return request
