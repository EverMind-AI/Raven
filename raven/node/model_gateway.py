"""Inert model gateway contracts shared by the Host and execution machine.

Only public records have a JSON representation. The authenticated SSH install
handler must decode the secret separately, before any logging or recording.
This module has no runtime dependencies outside the standard library.
"""

from __future__ import annotations

import re
from dataclasses import MISSING, asdict, dataclass, fields
from enum import StrEnum
from typing import Any, ClassVar, Literal, Self
from urllib.parse import urlsplit

from raven.node import protocol


class Refusal(StrEnum):
    INVALID_MESSAGE = "invalid_message"
    UNSUPPORTED_TRANSPORT = "unsupported_transport"
    GATEWAY_UNAVAILABLE = "gateway_unavailable"
    DEVICE_MISMATCH = "device_mismatch"
    DEVICE_UNAUTHORIZED = "device_unauthorized"
    UNSUPPORTED_BUILD = "unsupported_build"
    UNSUPPORTED_PROTOCOL = "unsupported_protocol"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    MODEL_UNAVAILABLE = "model_unavailable"
    ENDPOINT_DENIED = "endpoint_denied"
    STALE_REVISION = "stale_revision"
    DISPATCH_CONFLICT = "dispatch_conflict"
    GRANT_CONFLICT = "grant_conflict"
    GRANT_CLOSED = "grant_closed"
    KEY_UNAVAILABLE = "key_unavailable"
    AUTHENTICATION_FAILED = "authentication_failed"
    OPERATION_DENIED = "operation_denied"


class ContractError(ValueError):
    """A safe failure even when the rejected input contains a credential."""

    def __init__(self, code: Refusal = Refusal.INVALID_MESSAGE):
        self.code = code
        super().__init__(code.value)


def _require(valid: bool, code: Refusal = Refusal.INVALID_MESSAGE) -> None:
    if not valid:
        raise ContractError(code)


def _integer(value: int, minimum: int = 1) -> None:
    _require(type(value) is int and value >= minimum)


def _names(*values: str) -> None:
    _require(all(type(v) is str and v.isprintable() and v and not any(c.isspace() for c in v) for v in values))


def _task(value: str) -> None:
    _require(type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,119}", value) is not None)


class _Record:
    __slots__ = ()
    _nested: ClassVar[dict[str, Any]] = {}

    @classmethod
    def from_wire(cls, data: Any) -> Self:
        _require(type(data) is dict)
        names = {f.name for f in fields(cls)}
        required = {f.name for f in fields(cls) if f.default is MISSING}
        _require(required <= data.keys() <= names)
        return cls(**{k: cls._nested[k](v) if k in cls._nested else v for k, v in data.items()})

    def to_wire(self) -> dict[str, Any]:
        return asdict(self, dict_factory=lambda pairs: {k: list(v) if isinstance(v, tuple) else v for k, v in pairs})


def _array(items: Any) -> tuple:
    _require(type(items) in (list, tuple))
    return tuple(items)


@dataclass(frozen=True, slots=True)
class Device(_Record):
    """An authenticated Host and Machine installation. The registry name alone grants nothing."""

    authority_id: str
    installation_id: str
    machine: str

    def __post_init__(self) -> None:
        _names(self.authority_id, self.installation_id, self.machine)


def _endpoint(value: str) -> None:
    _names(value)
    _require(not any(c in value for c in "?#\\@"), Refusal.ENDPOINT_DENIED)
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        authority = f"[{host}]" if ":" in host else host
        if url.port is not None:
            authority += f":{url.port}"
    except ValueError:
        raise ContractError(Refusal.ENDPOINT_DENIED) from None
    _require(
        bool(host) and url.port != 0 and "%" not in host and url.netloc.lower() == authority, Refusal.ENDPOINT_DENIED
    )
    _require(
        url.scheme == "https" or (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")),
        Refusal.ENDPOINT_DENIED,
    )


type Protocol = Literal["chat", "responses", "anthropic"]


@dataclass(frozen=True, slots=True)
class RoutePlan(_Record):
    """A credential-free, immutable proposal. Validation does not approve a route or open a listener."""

    device: Device
    revision: int
    preset: str
    build: str
    transport: Literal["gateway"]
    provider: str
    stored_model: str
    wire_model: str
    client_model: str
    agent_protocol: Protocol
    upstream_protocol: Protocol
    endpoint: str
    operations: tuple[str, ...]
    capabilities: tuple[str, ...]
    context_window_tokens: int | None = None
    max_output_tokens: int | None = None
    _nested = {"device": Device.from_wire, "operations": _array, "capabilities": _array}

    def __post_init__(self) -> None:
        _require(type(self.device) is Device)
        _integer(self.revision)
        _names(self.preset, self.build, self.provider, self.stored_model, self.wire_model, self.client_model)
        _require(self.transport == "gateway", Refusal.UNSUPPORTED_TRANSPORT)
        for value in (self.agent_protocol, self.upstream_protocol):
            _require(value in ("chat", "responses", "anthropic"), Refusal.UNSUPPORTED_PROTOCOL)
        _endpoint(self.endpoint)
        for limit in (self.context_window_tokens, self.max_output_tokens):
            if limit is not None:
                _integer(limit)
        if self.context_window_tokens is not None and self.max_output_tokens is not None:
            _require(self.max_output_tokens <= self.context_window_tokens)
        for values in (self.operations, self.capabilities):
            _require(type(values) is tuple)
            _names(*values)
            _require(len(values) == len(set(values)))
        operation = "messages" if self.agent_protocol == "anthropic" else self.agent_protocol
        _require(
            operation in self.operations and set(self.operations) <= {operation, "models"}, Refusal.OPERATION_DENIED
        )
        _require(set(self.capabilities) <= {"tools", "parallel_tools", "streaming"}, Refusal.UNSUPPORTED_CAPABILITY)
        _require(
            "parallel_tools" not in self.capabilities or "tools" in self.capabilities, Refusal.UNSUPPORTED_CAPABILITY
        )


@dataclass(frozen=True, slots=True)
class ConfigApplied(_Record):
    device: Device
    revision: int
    _nested = {"device": Device.from_wire}

    def __post_init__(self) -> None:
        _require(type(self.device) is Device)
        _integer(self.revision)


@dataclass(frozen=True, slots=True)
class ConfigApply(ConfigApplied):
    plans: tuple[RoutePlan, ...]
    _nested = {
        "device": Device.from_wire,
        "plans": lambda values: tuple(RoutePlan.from_wire(p) for p in _array(values)),
    }

    def __post_init__(self) -> None:
        ConfigApplied.__post_init__(self)
        _require(type(self.plans) is tuple and all(type(p) is RoutePlan for p in self.plans))
        _require(all(p.device == self.device for p in self.plans), Refusal.DEVICE_MISMATCH)
        _require(all(p.revision == self.revision for p in self.plans), Refusal.STALE_REVISION)
        bindings = {(p.preset, p.build, p.provider, p.stored_model) for p in self.plans}
        _require(len(bindings) == len(self.plans))


@dataclass(frozen=True, slots=True)
class GrantTarget(_Record):
    device: Device
    dispatch_id: str
    grant_id: str
    _nested = {"device": Device.from_wire}

    def __post_init__(self) -> None:
        _require(type(self.device) is Device)
        _names(self.dispatch_id, self.grant_id)


@dataclass(frozen=True, slots=True)
class Grant(_Record):
    """Public binding for one dispatch. The task names its exclusive Agent process."""

    plan: RoutePlan
    dispatch_id: str
    task: str
    grant_id: str
    key_id: str
    key_version: int
    _nested = {"plan": RoutePlan.from_wire}

    def __post_init__(self) -> None:
        _require(type(self.plan) is RoutePlan)
        _names(self.dispatch_id, self.grant_id, self.key_id)
        _task(self.task)
        _integer(self.key_version)

    @property
    def target(self) -> GrantTarget:
        return GrantTarget(self.plan.device, self.dispatch_id, self.grant_id)


class _BoundSecret:
    """Memory only. No dataclass, instance dictionary, implicit conversion or pickle state."""

    __slots__ = ("_grant", "_value")

    def __init__(self, grant: Grant, value: str):
        _require(type(grant) is Grant)
        _names(value)
        self._grant = grant
        self._value = value

    @property
    def grant(self) -> Grant:
        return self._grant

    def __repr__(self) -> str:
        return f"{type(self).__name__}(<redacted>)"

    def __getstate__(self):
        raise TypeError("gateway credentials cannot be serialized")


class GrantInstall(_BoundSecret):
    """Dedicated authenticated SSH message, forwarded only by private IPC to the gateway."""

    __slots__ = ()

    @classmethod
    def from_sensitive_params(cls, params: Any, *, device: Device) -> Self:
        _require(type(params) is dict and "api_key" in params)
        grant = Grant.from_wire({k: v for k, v in params.items() if k != "api_key"})
        _require(grant.plan.device == device, Refusal.DEVICE_MISMATCH)
        return cls(grant, params["api_key"])

    def upstream_key(self) -> str:
        return self._value


class LocalToken(_BoundSecret):
    """Process-specific credential generated on the execution machine, never sent over SSH."""

    __slots__ = ()

    def agent_token(self) -> str:
        return self._value


@dataclass(frozen=True, slots=True)
class GrantReceipt(_Record):
    task: str
    grant_id: str
    key_version: int
    status: Literal["installed", "released"]

    def __post_init__(self) -> None:
        _task(self.task)
        _names(self.grant_id)
        _integer(self.key_version)
        _require(self.status in ("installed", "released"))


@dataclass(frozen=True, slots=True)
class DispatchStatus(_Record):
    target: GrantTarget
    task: str | None
    status: Literal["pending", "accepted", "completed", "failed", "cancelled", "interrupted", "unknown"]
    grant_status: Literal["pending", "installed", "released", "unknown"]
    _nested = {"target": GrantTarget.from_wire}

    def __post_init__(self) -> None:
        _require(type(self.target) is GrantTarget)
        if self.task is None:
            _require(self.status == "unknown")
        else:
            _task(self.task)
        _require(self.status in ("pending", "accepted", "completed", "failed", "cancelled", "interrupted", "unknown"))
        _require(self.grant_status in ("pending", "installed", "released", "unknown"))
        _require(self.status != "accepted" or self.grant_status == "installed")


@dataclass(frozen=True, slots=True)
class TokenUsage(_Record):
    input_tokens: int
    output_tokens: int

    def __post_init__(self) -> None:
        _integer(self.input_tokens, 0)
        _integer(self.output_tokens, 0)


@dataclass(frozen=True, slots=True)
class UsageEvent(_Record):
    """One terminal observation per request attempt. Missing provider usage stays unknown."""

    device: Device
    seq: int
    dispatch_id: str
    request_id: str
    attempt: int
    revision: int
    provider: str
    wire_model: str
    status: Literal["completed", "failed", "cancelled", "interrupted"]
    usage: TokenUsage | None
    grant_id: str | None = None
    key_id: str | None = None
    key_version: int | None = None
    _nested = {"device": Device.from_wire, "usage": lambda u: None if u is None else TokenUsage.from_wire(u)}

    def __post_init__(self) -> None:
        _require(type(self.device) is Device and (self.usage is None or type(self.usage) is TokenUsage))
        _integer(self.seq)
        _integer(self.attempt)
        _integer(self.revision)
        _names(self.dispatch_id, self.request_id, self.provider, self.wire_model)
        if self.grant_id is not None or self.key_id is not None or self.key_version is not None:
            if self.grant_id is None or self.key_id is None or self.key_version is None:
                raise ContractError()
            _names(self.grant_id, self.key_id)
            _integer(self.key_version)
        _require(self.status in ("completed", "failed", "cancelled", "interrupted"))


@dataclass(frozen=True, slots=True)
class UsagePull(_Record):
    device: Device
    after: int
    _nested = {"device": Device.from_wire}

    def __post_init__(self) -> None:
        _require(type(self.device) is Device)
        _integer(self.after, 0)


@dataclass(frozen=True, slots=True)
class UsageAck(_Record):
    device: Device
    through: int
    _nested = {"device": Device.from_wire}

    def __post_init__(self) -> None:
        _require(type(self.device) is Device)
        _integer(self.through, 0)


@dataclass(frozen=True, slots=True)
class UsageBatch(_Record):
    events: tuple[UsageEvent, ...]
    _nested = {"events": lambda values: tuple(UsageEvent.from_wire(e) for e in _array(values))}

    def __post_init__(self) -> None:
        _require(type(self.events) is tuple and all(type(e) is UsageEvent for e in self.events))

    def through(self, pull: UsagePull) -> int:
        """The highest contiguous sequence. ACK only after the Host transaction commits."""
        for seq, event in enumerate(self.events, start=pull.after + 1):
            _require(event.device == pull.device, Refusal.DEVICE_MISMATCH)
            _require(event.seq == seq)
        return pull.after + len(self.events)


def public_params(method: str, params: Any, *, device: Device) -> ConfigApply | GrantTarget | UsagePull | UsageAck:
    """Validate against the authenticated peer. Sensitive install has no ordinary decode path."""
    if method == protocol.MODEL_CONFIG_APPLY:
        request = ConfigApply.from_wire(params)
    elif method in (protocol.MODEL_GRANT_REVOKE, protocol.DISPATCH_STATUS):
        request = GrantTarget.from_wire(params)
    elif method == protocol.USAGE_PULL:
        request = UsagePull.from_wire(params)
    elif method == protocol.USAGE_ACK:
        request = UsageAck.from_wire(params)
    else:
        raise ContractError()
    _require(request.device == device, Refusal.DEVICE_MISMATCH)
    return request
