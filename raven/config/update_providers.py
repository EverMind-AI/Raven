"""Atomic operations for LLM provider config sections.

This module is the ONLY write path for provider configuration. All entry
points (CLI commands, future wizard, future REPL slash) must call
functions defined here. Direct ``load_config`` / ``save_config`` on the
providers section is forbidden.

OAuth providers have a separate auth path via
``provider_commands._LOGIN_HANDLERS`` and keep their credentials in files under
``~/.raven/oauth``, not in ``config.json``. ``set_provider_fields`` refuses to
write ``api_key`` for those providers; callers must invoke ``provider login`` for
that. ``reset_provider`` handles both cases: schema-default rewrite for config
fields, plus deleting the credential files when the provider has
``is_oauth=True``.
"""

from __future__ import annotations

import json
import os
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Union
from urllib.parse import urlparse

import httpx
from loguru import logger
from pydantic import BaseModel, ValidationError
from pydantic.alias_generators import to_camel
from pydantic.fields import PydanticUndefined

from raven.config.loader import get_config_path, read_raw_or_raise
from raven.config.schema import ProviderConfig, ProviderEndpoint, ProvidersConfig
from raven.providers.endpoints import (
    provider_endpoints,
    provider_endpoints_for_request,
    resolve_api_key_env,
    uses_flat_key,
)
from raven.providers.errors import MissingCredentialsError
from raven.providers.registry import (
    SHAPE_LOCAL,
    ProviderSpec,
    auth_shape,
    canonical_provider_name,
    endpoints_unsupported_reason,
    find_by_name,
    names_same_provider,
    normalize_provider_name,
    split_model_id,
)
from raven.security.tls import is_untrusted_certificate
from raven.utils.atomic_io import atomic_update


def _overlay(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Merge two spellings of one section, letting a set value beat an unset one.

    Blindly preferring the later spelling let an empty `apiKey` from a
    placeholder section erase the key the user had actually written under the
    other spelling.
    """
    merged = dict(base)
    merged.update({k: v for k, v in overlay.items() if v not in ("", None, [], {})})
    return merged


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _unwrap_optional(annotation: Any) -> Any:
    """Strip ``Optional[X]`` / ``X | None`` down to ``X``."""
    import types as _types

    origin = typing.get_origin(annotation)
    if origin is Union or origin is getattr(_types, "UnionType", None):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return annotation


def _is_model_class(ann: Any) -> bool:
    return isinstance(ann, type) and issubclass(ann, BaseModel)


def _provider_names() -> list[str]:
    """Return provider field names declared on ``ProvidersConfig``."""
    out: list[str] = []
    for fname, finfo in ProvidersConfig.model_fields.items():
        ann = _unwrap_optional(finfo.annotation)
        if _is_model_class(ann):
            out.append(fname)
    return out


def _listable_provider_names(data: dict[str, Any]) -> list[str]:
    """Declared providers, plus any others the config actually holds.

    A vendor configured by name alone would otherwise be invisible to callers of
    ``list_providers`` -- ``provider list`` and the startup gate that decides
    whether the wizard has to run -- while the runtime routes to it happily.
    Reporting it as unconfigured is what sends a user who has set it up straight
    back into a wizard that declines to configure it.

    """
    declared = _provider_names()
    # Sections are stored camelCase ("azureOpenai"), so compare on the snake form
    # or every declared provider looks like an unknown extra.
    known = {n for name in declared for n in (name, to_camel(name))}
    stored = data.get("providers") or {}
    extra = [
        name
        for name, section in stored.items()
        if isinstance(section, dict)
        and name not in known
        and canonical_provider_name(name) not in known
        and normalize_provider_name(name) not in known
    ]
    return declared + sorted(extra)


def _litellm_knows(name: str, *, authoritative: bool = True) -> bool | None:
    """Whether LiteLLM speaks to this vendor, or None when it cannot be asked.

    Three states, not two. Answering False when LiteLLM is merely unavailable
    would tell the user their provider name is wrong when it may well be right.
    Raising instead was worse: only one of the five call sites caught it, so the
    rest turned an unavailable dependency into a bare traceback. None makes
    every caller confront the third case at the point it has to decide.

    A snapshot of LiteLLM's names answers the common case for free. Importing
    LiteLLM costs about two seconds, which a command that is about to call a
    model pays anyway and a command that only reports configuration should not.
    So ``authoritative=False`` stops at the snapshot -- suitable where a wrong
    answer means one row missing from a report -- while the default falls
    through to LiteLLM itself when the snapshot has no entry, so a vendor added
    in a newer LiteLLM than the snapshot can still be configured.

    Comparison is normalized on both sides: LiteLLM hyphenates a few vendors
    ("nano-gpt") while config sections and model-id prefixes are underscored, so
    an exact match rejects the very spelling this function tells users to write.
    """
    from raven.providers.litellm_provider_names import LITELLM_PROVIDER_NAMES

    normalized = normalize_provider_name(name)
    if normalized in {normalize_provider_name(n) for n in LITELLM_PROVIDER_NAMES}:
        return True
    if not authoritative:
        return False

    from raven.providers.litellm_setup import import_litellm

    try:
        litellm = import_litellm()
        providers = litellm.provider_list
    except Exception:
        return None
    known = {normalize_provider_name(str(getattr(p, "value", p))) for p in providers}
    return normalized in known


def _provider_schema_cls(name: str, *, authoritative: bool = True) -> type[BaseModel]:
    """Look up the Pydantic class for a provider, e.g. ``'gemini' -> GeminiProviderConfig``.

    ``authoritative=False`` keeps the lookup off the LiteLLM import path; see
    ``_litellm_knows``. Only reporting may pass it.
    """
    field = ProvidersConfig.model_fields.get(name)
    if field is None:
        # A vendor with no spec of ours is still configurable when LiteLLM knows
        # it -- the plain section is all it needs. Anything LiteLLM has never
        # heard of is a typo, and saying so beats writing a section that will
        # never be read.
        if _litellm_knows(name, authoritative=authoritative) is not False:
            # Includes "cannot say": refusing a name we failed to verify would
            # block a valid provider, while accepting one at worst writes a
            # section nothing reads. The lesser harm is to accept.
            return ProviderConfig
        raise KeyError(
            f"Unknown provider '{name}'. Available providers: {sorted(_provider_names())}. "
            "Many more vendors are supported -- try the name the vendor uses for itself."
        )
    ann = _unwrap_optional(field.annotation)
    if not _is_model_class(ann):
        raise KeyError(f"'{name}' is not a provider section. Available providers: {sorted(_provider_names())}")
    return ann


def ensure_routable_provider(name: str) -> None:
    """Raise ``KeyError`` unless something routes to ``name``.

    The test ``provider set`` already applies before writing a section, exposed
    so a command that writes ``agents.defaults.provider`` can refuse a typo
    *before* touching the file. Accepts a vendor we carry no spec for as long as
    LiteLLM knows the name -- mistral and xai are supported that way -- and
    accepts a name it could not verify, since refusing on a failed check would
    block a working provider.
    """
    _provider_schema_cls(name)


def _provider_spec(name: str) -> ProviderSpec | None:
    """Look up ``ProviderSpec``, or None for a vendor we carry no spec for."""
    return find_by_name(name)


def _provider_aliases(name: str) -> tuple[str, ...]:
    """Former names of ``name`` as they may still appear in config.json."""
    spec = find_by_name(name)
    return spec.name_aliases if spec else ()


def _raw_section(data: dict[str, Any], name: str) -> dict[str, Any]:
    """Read a provider's raw section, folding in any pre-rename section.

    Both names can hold half the settings; taking whichever is non-empty would
    drop the other's fields on the next write. Current name wins per field.
    """
    providers = data.get("providers") or {}
    section: dict[str, Any] = {}
    # Spelling-insensitive, exactly like `ProvidersConfig.get`: a section written
    # as LiteLLM spells it ("nano-gpt") or as this model serializes it
    # ("nanoGpt") is the same section, and the management surface reading only
    # the underscored key is how a key the runtime happily uses became
    # invisible to `provider get/set`.
    for want in (*_provider_aliases(name), name):
        for key, older in providers.items():
            if names_same_provider(key, want) and isinstance(older, dict):
                section = _overlay(section, older)
    return section


def _write_raw_section(data: dict[str, Any], name: str, section: dict[str, Any]) -> None:
    """Write a provider's section under its current name, retiring older keys.

    Retires every key that names the same provider, not just declared aliases:
    `_raw_section` folds spellings together on read, so leaving the old spelling
    behind would produce two sections for one provider -- the next read merges
    them and the loser's fields reappear after being removed.
    """
    providers = data.setdefault("providers", {})
    wanted = (*_provider_aliases(name), name)
    for key in [k for k in providers if any(names_same_provider(k, w) for w in wanted)]:
        providers.pop(key, None)
    providers[name] = section


def _annotation_str(ann: Any) -> str:
    """Compact type string for the ``show`` command."""
    ann = _unwrap_optional(ann)
    origin = typing.get_origin(ann)
    if origin is typing.Literal:
        return "Literal"
    if origin is list:
        args = typing.get_args(ann)
        return f"list[{_annotation_str(args[0])}]" if args else "list"
    if origin is dict:
        args = typing.get_args(ann)
        if args and len(args) == 2:
            return f"dict[{_annotation_str(args[0])}, {_annotation_str(args[1])}]"
        return "dict"
    if hasattr(ann, "__name__"):
        return ann.__name__
    return str(ann)


_SECRET_EXACT = {"token", "secret", "password", "api_key"}
_SECRET_SUFFIXES = ("_token", "_secret", "_key", "_password")

# Names that should be redacted but neither match _SECRET_EXACT nor end in a
# secret suffix. Today this only covers Gemini's ``api_key_list`` (suffix is
# ``_list``, not ``_key``). Delete entries here as schema.py grows the
# ``json_schema_extra={"secret": True}`` marker on the underlying fields.
_KNOWN_SECRET_FIELDS: set[str] = {"api_key_list"}


def _is_secret_field(field_name: str, field_info: Any) -> bool:
    """Detect secret fields, in priority order:

    1. Explicit: ``field_info.json_schema_extra.get('secret') is True``
    2. Patch set: ``_KNOWN_SECRET_FIELDS`` (workaround for fields the
       suffix heuristic misses, e.g. Gemini's ``api_key_list``).
    3. Exact match (``token`` / ``secret`` / ``password`` / ``api_key``).
    4. Suffix match (``_token`` / ``_secret`` / ``_key`` / ``_password``).
    """
    extra = getattr(field_info, "json_schema_extra", None)
    if isinstance(extra, dict) and extra.get("secret") is True:
        return True
    if field_name in _KNOWN_SECRET_FIELDS:
        return True
    if field_name in _SECRET_EXACT:
        return True
    return any(field_name.endswith(suf) for suf in _SECRET_SUFFIXES)


def _coerce_value(value: Any, annotation: Any) -> Any:
    """Pre-Pydantic coercion for CLI string inputs.

    Identical behavior to ``update_channels._coerce_value`` — handles bool /
    int / float / list / dict surfaces so the same ``--flag value`` UX works
    for both groups.
    """
    if not isinstance(value, str):
        return value

    base = _unwrap_optional(annotation)

    if base is bool:
        v = value.strip().lower()
        if v in ("true", "1", "yes", "on"):
            return True
        if v in ("false", "0", "no", "off"):
            return False
        return value

    if base is int:
        try:
            return int(value)
        except ValueError:
            return value

    if base is float:
        try:
            return float(value)
        except ValueError:
            return value

    origin = typing.get_origin(base)
    if origin is list:
        v = value.strip()
        if v.startswith("[") and v.endswith("]"):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                pass
        return [item.strip() for item in value.split(",") if item.strip()]

    if origin is dict:
        v = value.strip()
        if v.startswith("{") and v.endswith("}"):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                pass
        return value

    return value


def _field_default(field_info: Any) -> Any:
    """Resolve a Pydantic FieldInfo's effective default (call factory if any)."""
    if field_info.default_factory is not None:
        try:
            return field_info.default_factory()
        except Exception:
            return None
    if field_info.default is PydanticUndefined:
        return None
    return field_info.default


def _flatten_fields(cls: type[BaseModel], prefix: str = "") -> dict[str, dict[str, Any]]:
    """Flatten provider schema fields to ``path -> spec`` (no nesting today, but
    kept consistent with ``update_channels`` so the same CLI parser works)."""
    out: dict[str, dict[str, Any]] = {}
    for fname, finfo in cls.model_fields.items():
        ann = _unwrap_optional(finfo.annotation)
        path = f"{prefix}{fname}"
        if _is_model_class(ann):
            out.update(_flatten_fields(ann, prefix=f"{path}."))
            continue
        description = finfo.description or ""
        origin = typing.get_origin(ann)
        if origin is typing.Literal and not description:
            choices = ", ".join(str(a) for a in typing.get_args(ann))
            description = f"Choices: {choices}"
        out[path] = {
            "type": _annotation_str(ann),
            "default": _field_default(finfo),
            "is_secret": _is_secret_field(fname, finfo),
            "description": description,
        }
    return out


def _flatten_instance(instance: BaseModel, prefix: str = "") -> dict[str, Any]:
    """Flatten a Pydantic instance to ``path -> value``."""
    out: dict[str, Any] = {}
    for fname in type(instance).model_fields:
        val = getattr(instance, fname)
        path = f"{prefix}{fname}"
        if isinstance(val, BaseModel):
            out.update(_flatten_instance(val, prefix=f"{path}."))
        else:
            out[path] = val
    return out


def _walk_nested_path(model_cls: type[BaseModel], dotted_key: str) -> tuple[type[BaseModel], str]:
    """Walk ``a.b.c`` through nested ``BaseModel`` classes."""
    segs = dotted_key.split(".")
    cls: type[BaseModel] = model_cls
    for seg in segs[:-1]:
        finfo = cls.model_fields.get(seg)
        if finfo is None:
            raise KeyError(f"Unknown nested field '{seg}' in {cls.__name__}")
        ann = _unwrap_optional(finfo.annotation)
        if not _is_model_class(ann):
            raise KeyError(f"Field '{seg}' in {cls.__name__} is not a nested model")
        cls = ann
    leaf = segs[-1]
    if leaf not in cls.model_fields:
        raise KeyError(f"Unknown field '{leaf}' in {cls.__name__}")
    return cls, leaf


def _set_nested(dotted_key: str, value: Any, target: dict[str, Any]) -> Any:
    """Set ``target[a][b][...][leaf] = value``; return previous value."""
    segs = dotted_key.split(".")
    cursor = target
    for seg in segs[:-1]:
        nxt = cursor.get(seg)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[seg] = nxt
        cursor = nxt
    prev = cursor.get(segs[-1])
    cursor[segs[-1]] = value
    return prev


def _redact(value: Any) -> Any:
    """Redact a single value, list of values, or dict of values (per value,
    keys left visible -- see ``_redact_headers``)."""
    if value in (None, "", [], {}):
        return "(empty)"
    if isinstance(value, list):
        return ["****set****" for _ in value]
    if isinstance(value, dict):
        return _redact_headers(value)
    return "****set****"


def _redact_headers(headers: dict[str, str] | None) -> dict[str, str] | None:
    """Redact each header's value, keeping the key names visible.

    ``extra_headers`` can carry a secret (an auth header some gateways need
    alongside the key) -- masking the whole dict as one ``****set****`` string
    would also hide which headers are configured, so each value is redacted on
    its own, the same rule every other secret field follows.
    """
    if headers is None:
        return None
    return {key: _redact(value) for key, value in headers.items()}


def _redact_nested_model(instance: BaseModel) -> BaseModel:
    """Redact this model's own secret fields, by the same rule as the flat ones.

    ``_flatten_instance`` only recurses into ``BaseModel`` fields, not into a
    ``list[BaseModel]`` field like ``ProviderConfig.endpoints`` -- so a caller
    that walks ``specs`` (field-name keyed) never sees a per-endpoint field and
    can't redact it. This is applied to each list element instead.

    ``extra_headers`` gets its own rule rather than ``_is_secret_field``'s: it
    is a dict of values, not one, and masking the whole thing would also hide
    which headers are configured -- see ``_redact_headers``.
    """
    updates = {
        fname: _redact(getattr(instance, fname))
        for fname, finfo in type(instance).model_fields.items()
        if _is_secret_field(fname, finfo)
    }
    if "extra_headers" in type(instance).model_fields:
        updates["extra_headers"] = _redact_headers(getattr(instance, "extra_headers", None))
    return instance.model_copy(update=updates) if updates else instance


#: Copilot's credentials are two files LiteLLM owns, not one: the device-flow
#: access token and the short-lived API key it is exchanged for.
COPILOT_TOKEN_FILES = ("access-token", "api-key.json")


def _oauth_token_path(provider_name: str) -> Path:
    """Resolve where this provider's credential lives under Raven's own directory.

    Every family is asked of the module that writes it, so this cannot drift from
    what a login leaves behind. Deriving it a second time here is what wrote
    ``openai_codex`` under one name and read it under another -- and each family
    has a way to override its directory, so a second derivation is wrong exactly
    when a user has taken one.
    """
    from raven.providers.auth import credential_files

    return credential_files(provider_name)[0]


def copilot_token_dir() -> Path:
    """The directory LiteLLM's Copilot authenticator reads and writes.

    ``import_litellm`` points ``GITHUB_COPILOT_TOKEN_DIR`` at Raven's own
    directory before LiteLLM is imported; reading the same variable here keeps
    one answer even when a user has set it themselves.
    """
    from raven.config.paths import get_oauth_dir

    token_dir = os.environ.get("GITHUB_COPILOT_TOKEN_DIR")
    return Path(token_dir).expanduser() if token_dir else get_oauth_dir() / "github_copilot"


def oauth_credentials_present(provider_name: str) -> bool:
    """Are this provider's credentials on disk and readable as credentials?

    A file at the right path is not evidence: a truncated write passes
    ``exists()`` and fails on the first request. What each family's own reader
    accepts is the answer.

    Expiry is not part of it -- an expired token with a refresh token is usable.
    Nor is acceptance, which takes a request: that is ``provider test``.
    """
    if provider_name in {"minimax_global", "minimax_cn"}:
        from raven.providers.minimax_oauth import load_token

        return load_token("global" if provider_name == "minimax_global" else "cn") is not None

    if provider_name == "openai_codex":
        from raven.providers.chatgpt_token import stored_credentials

        return stored_credentials() is not None

    if provider_name == "github_copilot":
        # LiteLLM decodes the device token with json.detect_encoding, so a
        # UTF-16 file is a credential. Only bytes that encoding cannot decode
        # are absent. UnicodeDecodeError is a ValueError, not an OSError.
        try:
            raw = _oauth_token_path(provider_name).read_bytes()
            return bool(raw.decode(json.detect_encoding(raw)).strip())
        except (OSError, ValueError):
            return False

    return _oauth_token_path(provider_name).exists()


def oauth_credential_files(provider_name: str) -> list[Path]:
    """Every file a sign-in for this provider can leave behind.

    Every caller, one list. Disconnect has to clear all of them -- Copilot's API key
    outlives the access token it came from, so deleting the token alone leaves a
    working credential -- and a sign-in has to restrict all of them, for the same
    reason in the other direction.
    """
    from raven.providers.auth import credential_files

    return credential_files(provider_name)


# ---------------------------------------------------------------------------
# Public API: reflection
# ---------------------------------------------------------------------------


def provider_field_specs(name: str) -> dict[str, dict[str, Any]]:
    """Reflect a provider schema into a flat ``path -> spec`` map.

    Each entry has keys: ``type``, ``default``, ``is_secret``, ``description``.
    Used by CLI parsers, the ``provider show`` command, and ``get_provider_config``
    to know which fields exist and which to redact.
    """
    name = canonical_provider_name(name)
    cls = _provider_schema_cls(name)
    return _flatten_fields(cls)


# ---------------------------------------------------------------------------
# Public API: read
# ---------------------------------------------------------------------------


def list_providers(*, config_path: Path | None = None) -> list[dict[str, Any]]:
    """Reflect every provider declared on ``ProvidersConfig`` + current status.

    Returns one dict per provider:

    - ``name``               registry / config field name
    - ``display_name``       human-readable label from the registry
    - ``is_oauth`` / ``is_local`` / ``is_gateway``  registry flags
    - ``configured``         True iff key set (or token file present for OAuth,
                             or api_base set for local)
    - ``has_key``            whether an empty key field may be submitted and
                             have the save keep the key already stored: the
                             flat ``api_key``, a non-empty ``api_key_list``
                             entry, or a named ``api_key_env`` is set, and the
                             section has no ``endpoints`` -- the exact thing
                             `model.save_key`'s kept-key lookup reads. The
                             picker asks it before refusing an empty key
                             field: an address can be corrected without
                             retyping a key that is already saved. Endpoint
                             keys are not keepable that way and are reported
                             in ``api_key_redacted`` instead
    - ``api_key_redacted``   ``****set****`` / ``(empty)`` / ``(not needed for local)``
    - ``api_base``           current value (or ``None`` if untouched)
    """
    path = config_path or get_config_path()
    data = read_raw_or_raise(path)

    out: list[dict[str, Any]] = []
    for fname in _listable_provider_names(data):
        try:
            # Reporting: a stale snapshot costs one row here, whereas importing
            # LiteLLM to render a table costs every caller two seconds.
            cls = _provider_schema_cls(fname, authoritative=False)
        except (KeyError, RuntimeError):
            # A key we cannot resolve to a provider is a typo, and listing is a
            # read-only report: skipping it keeps `provider list` and the startup
            # gate working, where raising would leave the user unable to start
            # Raven or even reach the wizard that would fix the file. RuntimeError
            # covers "LiteLLM unavailable, so we cannot say" -- reporting is not
            # the place to fail on that either.
            continue
        # Through _raw_section, so a provider still stored under its pre-rename
        # key reads as configured here and not just at runtime.
        section = _raw_section(data, fname)
        try:
            instance = cls.model_validate(section)
        except ValidationError:
            instance = cls()

        spec = find_by_name(fname)
        is_oauth = bool(spec and spec.is_oauth)
        is_local = bool(spec and spec.is_local)
        is_gateway = bool(spec and spec.is_gateway)
        display_name = spec.label if spec else fname.replace("_", " ").title()

        api_key = getattr(instance, "api_key", "") or ""
        api_base = getattr(instance, "api_base", None)
        api_key_list = list(getattr(instance, "api_key_list", []) or [])
        api_key_env = getattr(instance, "api_key_env", "") or ""
        endpoints = list(getattr(instance, "endpoints", []) or [])
        # Is a key actually in the field -- or named as living outside it?
        # Not `bool(api_key_list)`: a Gemini section can carry `[""]` -- an
        # empty entry left by a hand-edit or an older writer -- which is a
        # non-empty list and was read as a stored key here while
        # `credential_status`, the gate every other caller uses, and `_present`
        # in `providers.auth` (which asks `any(bool(v))`) both called the
        # section unconfigured. A named `apiKeyEnv` counts without being
        # resolved: that same gate treats the name as the key source, and only
        # the connectivity probe reports an unset variable.
        has_any_key = bool(api_key) or any(bool(k) for k in api_key_list) or bool(api_key_env)

        # One rule for every gate: credential_status decides.
        from raven.providers.auth import credential_status

        configured = credential_status(fname, instance, spec=spec, include_external=True).ok
        if is_oauth:
            api_key_redacted = "OAuth token" if configured else "(empty)"
        # Mirrors the reader's own precedence (endpoints > api_key_list > flat,
        # see `provider_endpoints`): a stale flat key left behind by an
        # `endpoints` migration must not display as "****set****" while
        # `configured` -- decided the same way `credential_status` decides it,
        # off the endpoints list -- says otherwise. Checked before the flat/list
        # branch below, which used to run first and made this branch, and the
        # "(N endpoints)" it reports, unreachable whenever a flat key lingered.
        # Local deployments reach here too: keyless endpoints are their normal
        # shape, so the count must not read as a misconfiguration.
        elif endpoints:
            suffix = f"({len(endpoints)} endpoints)"
            if is_local:
                api_key_redacted = f"(not needed for local) {suffix}"
            elif any(ep.api_key for ep in endpoints):
                api_key_redacted = f"****set**** {suffix}"
            else:
                api_key_redacted = f"(empty) {suffix}"
        elif is_local:
            api_key_redacted = "(not needed for local)" if not api_key else "****set****"
        elif has_any_key:
            api_key_redacted = "****set****"
        else:
            api_key_redacted = "(empty)"

        # Whether the picker may send an empty key field and have the save keep
        # a key that is already stored. That is exactly what `model.save_key`'s
        # kept-key lookup reads -- `_stored_key`: a non-empty `api_key_list`
        # entry, a named `api_key_env`, then the flat `api_key`, on a section
        # with no endpoints -- so this answers the same question and must not
        # answer it differently. A section with endpoints keeps its keys there,
        # which the lookup does not reach, so `true` here would let the picker
        # through only for the handler to refuse the submission on
        # `field=api_key`; the endpoint keys are reported by the "(N
        # endpoints)" column instead. Reported before this rule as the
        # reader's precedence instead (`azure_openai` with one endpoint key
        # said `true` while its address-only save failed).
        has_key = has_any_key and not endpoints

        out.append(
            {
                "name": fname,
                "display_name": display_name,
                "is_oauth": is_oauth,
                "is_local": is_local,
                "is_gateway": is_gateway,
                "configured": configured,
                "has_key": has_key,
                "api_key_redacted": api_key_redacted,
                "api_base": api_base,
            }
        )
    return out


def get_provider_config(
    name: str,
    *,
    redact_secrets: bool = True,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Return one provider's configuration as a flat ``path -> value`` dict.

    Secret fields render as ``'****set****'`` / ``'(empty)'`` by default. Pass
    ``redact_secrets=False`` to get plaintext (used by ``test_provider`` to
    actually call the provider's ``/v1/models`` endpoint).
    """
    name = canonical_provider_name(name)
    cls = _provider_schema_cls(name)
    path = config_path or get_config_path()
    data = read_raw_or_raise(path)
    raw_section = _raw_section(data, name)

    try:
        instance = cls.model_validate(raw_section)
    except ValidationError:
        instance = cls()

    specs = provider_field_specs(name)
    flat = _flatten_instance(instance)
    out: dict[str, Any] = {}
    for path_key, spec in specs.items():
        val = flat.get(path_key)
        if redact_secrets and spec["is_secret"]:
            out[path_key] = _redact(val)
        elif redact_secrets and isinstance(val, list) and val and isinstance(val[0], BaseModel):
            out[path_key] = [_redact_nested_model(item) for item in val]
        else:
            out[path_key] = val
    return out


# ---------------------------------------------------------------------------
# Public API: write
# ---------------------------------------------------------------------------


def set_provider_fields(
    name: str,
    fields: dict[str, Any],
    *,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Patch specific fields on a provider. Returns ``{path: previous_value}``.

    Raises:
        KeyError: unknown provider name or unknown field path.
        RuntimeError: attempting to set ``api_key`` / ``api_key_list`` on an
            OAuth provider — callers should use ``provider login`` instead.
        ValidationError: a field value violates the provider's Pydantic schema.
    """
    name = canonical_provider_name(name)
    if not fields:
        return {}

    cls = _provider_schema_cls(name)
    spec = _provider_spec(name)
    field_specs = provider_field_specs(name)

    unknown = [k for k in fields if k not in field_specs]
    if unknown:
        raise KeyError(
            f"Unknown field(s) {unknown} for provider '{name}'. Available fields: {sorted(field_specs.keys())}"
        )

    if spec and spec.is_oauth:
        # Credential fields only, per the docstring above -- not everything the
        # display faces redact: extra_headers is secret to *show* but is no
        # credential, and `provider login` would not write it anyway.
        forbidden = [k for k in fields if k in ("api_key", "api_key_list")]
        if forbidden:
            raise RuntimeError(
                f"Provider '{name}' uses OAuth — cannot set credential fields "
                f"{forbidden} directly. Run: raven provider login "
                f"{name.replace('_', '-')}"
            )

    path = config_path or get_config_path()

    def _apply(_text: str | None) -> tuple[str, dict[str, Any]]:
        data = read_raw_or_raise(path)
        raw_section = _raw_section(data, name)

        try:
            current = cls.model_validate(raw_section)
        except ValidationError:
            current = cls()

        working = current.model_dump()

        prev: dict[str, Any] = {}
        for path_key, raw_val in fields.items():
            leaf_cls, leaf_field = _walk_nested_path(cls, path_key)
            leaf_info = leaf_cls.model_fields[leaf_field]
            coerced = _coerce_value(raw_val, leaf_info.annotation)
            if path_key == "models" and isinstance(coerced, list):
                # The third way a model id gets written down, and the one that used
                # to skip the contract: `provider set --models x` stored a bare id
                # while the picker and the wizard stored a qualified one. Identity
                # still matched, so nothing broke -- which is exactly how the two
                # spellings coexisted last time, until a delete silently matched
                # neither.
                from raven.providers.wire import stored_model_id

                coerced = [stored_model_id(name, str(m)) for m in coerced]
            if path_key == "api_base" and spec is not None and spec.is_display_only(coerced):
                # The address a settings field shows in place of a default is
                # not one the section needs, and stored it reached the driver as
                # a per-call base: Gemini's takes it as the versioned root, so
                # every chat went to a path Google answers 404. Writing it is
                # writing none, which also clears a proxy the section held.
                coerced = None
            prev[path_key] = _set_nested(path_key, coerced, working)

        # apiKey and apiKeyEnv are mutually exclusive (ProviderConfig._one_key_source).
        # Naming both in one call is a mistake, not a precedence to guess at:
        # applying the two supersede rules in turn cleared the literal key and
        # then the environment reference, deleting the credential the section
        # already held. One source supersedes the other.
        if fields.get("api_key") and fields.get("api_key_env"):
            raise ValueError("set apiKey or apiKeyEnv, not both")
        if fields.get("api_key") and working.get("api_key_env"):
            prev.setdefault("api_key_env", working["api_key_env"])
            working["api_key_env"] = None
        if fields.get("api_key_env") and working.get("api_key"):
            prev.setdefault("api_key", working["api_key"])
            working["api_key"] = ""

        validated = cls.model_validate(working)

        # Unset fields are absent, not nulls: every `provider set` used to
        # write `apiKeyEnv: null` into sections that never named a variable.
        _write_raw_section(data, name, validated.model_dump(by_alias=True, exclude_none=True))
        return json.dumps(data, indent=2, ensure_ascii=False), prev

    return atomic_update(path, _apply)


def serves_default_model(name: str, *, config_path: Path | None = None) -> bool:
    """Is this provider the one that answers the configured default model?

    Resetting it clears the credential and leaves the model id behind, so the
    config still names a provider that can no longer answer -- and the startup
    gate reads that as "not set up" and runs the wizard. Both doors that reset a
    provider ask this so they can say so before it happens.
    """
    from raven.config.loader import load_config

    try:
        config = load_config(config_path) if config_path else load_config()
        model = config.agents.defaults.model
        return bool(model) and config.get_provider_name(str(model)) == canonical_provider_name(name)
    except Exception:
        # A config that cannot be resolved has no default worth protecting, and
        # this is a warning path: it must never be the reason a reset fails.
        return False


def reset_provider(
    name: str,
    *,
    config_path: Path | None = None,
) -> None:
    """Restore a provider to schema defaults. Key preserved; values reset.

    Two cleanup paths run automatically, dispatched on ``ProviderSpec.is_oauth``:

    1. **Config fields** — always rewritten to whatever a fresh Pydantic
       instance produces (``api_key=""``, ``api_base=None``,
       ``api_key_list=[]`` for Gemini, etc.). For OAuth providers those are
       already at defaults, so the write is a no-op for them but harmless.

    2. **OAuth credential files** (``is_oauth=True``) — removed from disk so the
       user is effectively logged out. Every file a sign-in can leave behind
       goes, Copilot's API key and the ChatGPT replacement copy (``auth.json.tmp``)
       a failed replace can leave beside it included. A read-only file is cleared
       with the same short retry a sign-in uses, so a Windows attribute does not
       leave the credential behind. Each owned file is attempted independently; if
       one cannot be removed the rest still are, and ``RuntimeError`` names the
       ones left behind so callers report the incomplete sign-out. Idempotent:
       ``missing_ok`` treats an already-absent file as removed.

    Callers don't need to know which case applies — one mental model covers
    both API-key and OAuth providers.
    """
    name = canonical_provider_name(name)
    cls = _provider_schema_cls(name)
    spec = _provider_spec(name)

    path = config_path or get_config_path()

    def _apply(_text: str | None) -> tuple[str, None]:
        data = read_raw_or_raise(path)
        _write_raw_section(data, name, cls().model_dump(by_alias=True))
        return json.dumps(data, indent=2, ensure_ascii=False), None

    atomic_update(path, _apply)

    if spec and spec.is_oauth:
        failures: list[str] = []
        if name in {"minimax_global", "minimax_cn"}:
            from portalocker.exceptions import LockException

            from raven.providers.minimax_oauth import delete_token, token_path

            region = "global" if name == "minimax_global" else "cn"
            try:
                delete_token(region)
            except (OSError, RuntimeError, LockException) as exc:
                failures.append(f"{token_path(region)} ({exc})")
        else:
            from raven.providers.chatgpt_token import auth_tmp_file
            from raven.providers.credential_file import change_credential_file

            owned = list(oauth_credential_files(name))
            if name == "openai_codex":
                owned.append(auth_tmp_file())
            for stale in owned:
                try:
                    change_credential_file(stale, lambda path=stale: path.unlink(missing_ok=True))
                except (OSError, RuntimeError) as exc:
                    failures.append(str(exc))

        if failures:
            raise RuntimeError(f"could not clear OAuth credentials for {name}: {'; '.join(failures)}")

    logger.info("update_providers: {} reset to defaults", name)


def _load_provider_models(name: str, data: dict[str, Any]) -> tuple[type, list[str]]:
    cls = _provider_schema_cls(name)
    section = _raw_section(data, name)
    try:
        instance = cls.model_validate(section)
    except ValidationError:
        instance = cls()
    return cls, list(getattr(instance, "models", []) or [])


def provider_extra_headers(name: str, *, config_path: Path | None = None) -> dict[str, str]:
    """The provider's custom headers as stored, values included.

    For a writer that merges a patch into them; every reading face redacts
    the values (``_redact_headers``), which is why this is not one of those.
    """
    name = canonical_provider_name(name)
    data = read_raw_or_raise(config_path or get_config_path())
    section = _raw_section(data, name)
    headers = section.get("extraHeaders") or section.get("extra_headers") or {}
    return {str(k): str(v) for k, v in headers.items()} if isinstance(headers, dict) else {}


def add_provider_models(
    name: str,
    models: list[str],
    *,
    config_path: Path | None = None,
) -> list[str]:
    """Append several model ids to a provider's curated list in one write.

    Ids already present (by identity, not spelling) are skipped. Returns the
    new model list. Raises KeyError for an unknown provider.
    """
    from raven.providers.wire import merge_key

    name = canonical_provider_name(name)
    path = config_path or get_config_path()

    def _apply(_text: str | None) -> tuple[str | None, list[str]]:
        data = read_raw_or_raise(path)
        cls, current = _load_provider_models(name, data)
        known = {merge_key(name, m) for m in current}
        added = False
        for model in models:
            key = merge_key(name, model)
            if key in known:
                continue
            known.add(key)
            current.append(model)
            added = True
        if not added:
            return None, current
        section = _raw_section(data, name)
        section["models"] = current
        validated = cls.model_validate(section)
        _write_raw_section(data, name, validated.model_dump(by_alias=True))
        return json.dumps(data, indent=2, ensure_ascii=False), current

    return atomic_update(path, _apply)


def add_provider_model(
    name: str,
    model: str,
    *,
    overlay: dict[str, Any] | None = None,
    config_path: Path | None = None,
) -> list[str]:
    """Append ``model`` to a provider's curated ``models`` list (idempotent).

    ``overlay`` is what the person stated about the model as they added it -- a
    name, and the tags the pickers draw. Written in the same edit as the list
    entry rather than by a second call: a model that landed in the list while
    its description failed to would show as a bare id with no way to tell that
    anything was lost.

    An overlay for a model already in the list still applies. Adding is
    idempotent on the list, not on what is known about the row: re-adding is how
    a person corrects a tag they got wrong the first time.

    Returns the new model list. Raises KeyError for an unknown provider.
    """
    from raven.providers.wire import merge_key

    name = canonical_provider_name(name)
    path = config_path or get_config_path()

    def _apply(_text: str | None) -> tuple[str | None, list[str]]:
        data = read_raw_or_raise(path)
        cls, models = _load_provider_models(name, data)
        # By identity, not by string: the same model written two ways used to land
        # in the list twice, and neither entry could then be removed by the other's
        # spelling.
        fresh = merge_key(name, model) not in {merge_key(name, m) for m in models}
        if not fresh and not overlay:
            return None, models
        if fresh:
            models.append(model)
        section = _raw_section(data, name)
        section["models"] = models
        if overlay:
            overlays = dict(section.get("modelOverlay") or section.get("model_overlay") or {})
            # Merged, not replaced. The caller states only what it was told --
            # `_stated_overlay` builds a partial dict precisely so an untouched
            # field is not overwritten with an empty one -- and `description`
            # has no parameter to be restated with at all, so a wholesale write
            # loses it every time. Re-adding corrects the tags it names and
            # leaves the rest of the row alone.
            previous = {}
            target = merge_key(name, model)
            for stored in list(overlays):
                if merge_key(name, stored) == target:
                    # Match the reader's last-row precedence for existing aliases.
                    previous = overlays.pop(stored) or {}
            merged = {**previous, **overlay}
            # An empty string is how a caller clears a field it can otherwise
            # only restate; None would be "unstated" and leave it alone.
            merged = {k: v for k, v in merged.items() if v != ""}
            # A row with no name, no description and no tags says nothing;
            # dropping it keeps the file from filling with empty rows.
            if any(v for v in merged.values()):
                overlays[model] = merged
            else:
                overlays.pop(model, None)
            section["modelOverlay"] = overlays
            section.pop("model_overlay", None)
        validated = cls.model_validate(section)
        _write_raw_section(data, name, validated.model_dump(by_alias=True))
        return json.dumps(data, indent=2, ensure_ascii=False), models

    return atomic_update(path, _apply)


def remove_provider_model(
    name: str,
    model: str,
    *,
    config_path: Path | None = None,
) -> list[str]:
    """Remove ``model`` from a provider's curated ``models`` list (no-op if absent).

    Returns the new model list. Raises KeyError for an unknown provider.
    """
    from raven.providers.wire import merge_key

    name = canonical_provider_name(name)
    path = config_path or get_config_path()

    def _apply(_text: str | None) -> tuple[str | None, list[str]]:
        data = read_raw_or_raise(path)
        cls, models = _load_provider_models(name, data)
        # Whatever spelling the caller holds removes every spelling of that model:
        # the write paths used to disagree, so a list could hold one model twice.
        target = merge_key(name, model)
        if target in {merge_key(name, m) for m in models}:
            remaining = [m for m in models if merge_key(name, m) != target]
            section = _raw_section(data, name)
            section["models"] = remaining
            validated = cls.model_validate(section)
            _write_raw_section(data, name, validated.model_dump(by_alias=True))
            return json.dumps(data, indent=2, ensure_ascii=False), remaining
        return None, models

    return atomic_update(path, _apply)


def _load_provider_endpoints(name: str, data: dict[str, Any]) -> tuple[type, list[ProviderEndpoint]]:
    """Deliberately lets ValidationError out instead of falling back to ``cls()``.

    A section that no longer validates (say, a hand-edited duplicate label)
    already stops ``Config.model_validate`` -- Raven will not start on it. The
    endpoint commands are the user's likeliest self-rescue there, and a swallow
    here made them see an empty list and then *write it back*, wiping every
    real endpoint in the section. A loud error names the problem instead.
    """
    cls = _provider_schema_cls(name)
    section = _raw_section(data, name)
    instance = cls.model_validate(section)
    return cls, list(getattr(instance, "endpoints", []) or [])


def add_provider_endpoint(
    name: str,
    *,
    label: str,
    api_key: str = "",
    api_base: str | None = None,
    extra_headers: dict[str, str] | None = None,
    config_path: Path | None = None,
) -> list[ProviderEndpoint]:
    """Add or replace one entry in a provider's ``endpoints`` list, keyed by ``label``.

    ``label`` is the idempotency key ``ProviderEndpoint`` declares it as: an
    existing entry with that label is replaced wholesale, not merged field by
    field, so re-running this with a rotated ``api_key`` is how the rotation
    gets written. A new label appends.

    Returns the new endpoint list. Raises KeyError for an unknown provider,
    RuntimeError for one that ``endpoints_unsupported_reason`` rejects (Codex,
    MiniMax OAuth, Azure, or any OAuth section) -- the same rejection
    ``make_provider`` applies at build time, applied here before the write
    rather than left for that later failure to catch. Also RuntimeError for an
    empty ``api_key`` on a provider whose credential shape needs one --
    derived from the registry (``auth_shape``), not a hardcoded vendor
    list, so a local/keyless deployment (``hosted_vllm``, ``ollama_chat``, ...)
    keeps writing a keyless endpoint while every key-based provider gets the
    same rejection the CLI and the TUI picker both need.
    """
    name = canonical_provider_name(name)
    reason = endpoints_unsupported_reason(name)
    if reason:
        raise RuntimeError(reason)
    if not api_key and auth_shape(name) != SHAPE_LOCAL:
        raise RuntimeError(
            f"{name} needs an api_key -- only a local, keyless deployment can add an endpoint without one"
        )
    path = config_path or get_config_path()

    def _apply(_text: str | None) -> tuple[str, list[ProviderEndpoint]]:
        data = read_raw_or_raise(path)
        cls, endpoints = _load_provider_endpoints(name, data)

        new_endpoint = ProviderEndpoint(label=label, api_key=api_key, api_base=api_base, extra_headers=extra_headers)
        updated = [new_endpoint if ep.label == label else ep for ep in endpoints]
        if not any(ep.label == label for ep in endpoints):
            updated.append(new_endpoint)

        section = _raw_section(data, name)
        section["endpoints"] = [ep.model_dump(by_alias=True) for ep in updated]
        validated = cls.model_validate(section)
        _write_raw_section(data, name, validated.model_dump(by_alias=True))
        return json.dumps(data, indent=2, ensure_ascii=False), updated

    return atomic_update(path, _apply)


def remove_provider_endpoint(
    name: str,
    label: str,
    *,
    config_path: Path | None = None,
) -> list[ProviderEndpoint]:
    """Remove one endpoint by ``label`` (no-op if absent, mirrors ``remove_provider_model``).

    Returns the new endpoint list. Raises KeyError for an unknown provider.
    """
    name = canonical_provider_name(name)
    path = config_path or get_config_path()

    def _apply(_text: str | None) -> tuple[str | None, list[ProviderEndpoint]]:
        data = read_raw_or_raise(path)
        cls, endpoints = _load_provider_endpoints(name, data)

        remaining = [ep for ep in endpoints if ep.label != label]
        if len(remaining) == len(endpoints):
            return None, remaining
        section = _raw_section(data, name)
        section["endpoints"] = [ep.model_dump(by_alias=True) for ep in remaining]
        validated = cls.model_validate(section)
        _write_raw_section(data, name, validated.model_dump(by_alias=True))
        return json.dumps(data, indent=2, ensure_ascii=False), remaining

    return atomic_update(path, _apply)


def list_provider_endpoints(name: str, *, config_path: Path | None = None) -> list[dict[str, Any]]:
    """List a provider's ``endpoints``, secrets redacted for display.

    Returns one dict per endpoint: ``label``, ``api_key`` (``****set****`` /
    ``(empty)``, same rule as every other secret field), ``api_base``,
    ``extra_headers`` (values redacted the same way, keys left visible -- see
    ``_redact_headers``). ``api_base``/``extra_headers`` are the resolved
    values each request would actually use -- an entry that names none of its
    own shows the section's flat value it inherits (see
    ``provider_endpoints``), not an empty field the user reads as "did not
    take". Raises KeyError for an unknown provider.
    """
    name = canonical_provider_name(name)
    path = config_path or get_config_path()
    data = read_raw_or_raise(path)
    cls, endpoints = _load_provider_endpoints(name, data)
    if not endpoints:
        return []
    section = cls.model_validate(_raw_section(data, name))
    return [
        {
            "label": ep.label,
            "api_key": _redact(ep.api_key),
            "api_base": ep.api_base,
            "extra_headers": _redact_headers(ep.extra_headers),
        }
        for ep in provider_endpoints(section)
    ]


# ---------------------------------------------------------------------------
# Public API: credential health check
# ---------------------------------------------------------------------------


def _with_override(raw_section: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """``raw_section`` with ``override``'s fields in place of the stored ones.

    The stored spelling is dropped as well as the schema's: the section model
    reads both, and when both are present the serialized one (``apiKey``) wins
    over the field name (``api_key``) -- so laying ``api_key`` over a section
    that already holds ``apiKey`` would have judged the stored key, not the one
    being tried. A ``None`` leaves the stored value alone, the way a form that
    draws no field for it does.
    """
    merged = dict(raw_section)
    for field, value in override.items():
        if value is None:
            continue
        merged.pop(field, None)
        merged.pop(to_camel(field), None)
        merged[field] = value
    return merged


def credential_refused(result: Mapping[str, Any]) -> bool:
    """Whether the vendor itself refused the credential this probe carried.

    The one verdict that may hold a key back from being stored. A check can be
    wrong in every other way -- a public catalogue answers anyone, a proxy or a
    vendor that is down answers nothing -- and none of those is the key's
    fault, so none of them refuses it. 401 is the vendor's own word for "not
    this credential", and the 400 that `_refuses_the_key` reads is the vendor
    naming the key. 403 is left out on purpose: vendors answer it for a
    region, a plan or a permission as well, and a proxy answers it for
    anything, so a key refused on 403 is reported and stored, not withheld.
    """
    return result.get("status") == "invalid_key" and result.get("http_status") in (400, 401)


# Maps HTTP status → user-facing status keyword used by the CLI hint table.
_HTTP_STATUS_MAP: dict[int, str] = {
    200: "valid",
    401: "invalid_key",
    402: "no_credits",
    403: "invalid_key",
    429: "rate_limited",
}


# Fallback OpenAI-compatible base URLs for providers whose registry
# ``default_api_base`` is empty (they rely on the SDK's built-in default, which
# a bare OpenAI client doesn't know). A bare client needs an explicit base_url.
# groq and zai are here for the same reason and from the same place: the
# registry already states each address as ``shown_api_base`` (registry.py), and
# this copies it into the table this file reads. Not ``display_api_base`` --
# that one is the settings pane's value, and ``usable_default_api_base`` is
# empty for both on purpose, so that neither sends its own base to the router.
# The question here is the other one: what a bare OpenAI client must be told.
_PROVIDER_BASE_URL_FALLBACK = {
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "zai": "https://api.z.ai/api/paas/v4",
}


def provider_serving_at(base_url: str, *, api_key: str | None = None, config_path: Path | None = None) -> str | None:
    """Which configured provider answers at ``base_url``, if any.

    The migrations' one hard part: a retired block stored an address, the block
    replacing it names a provider, and only the configured providers can say
    which of them is that address.

    Three levels, because one is not enough:

    1. the full address, trailing slash removed -- both spellings are the same
       endpoint and a config may hold either;
    2. the **host**, which exists for DeepInfra: its rerank section deliberately
       holds ``/v1/inference`` while chat is served from ``/v1/openai``, so a
       full-address comparison misses a vendor that is plainly the same one;
    3. the **key**, when one is offered. A section whose address was hand-edited
       to a proxy still carries the credential the vendor issued, and that names
       the vendor more surely than the address does.

    Earlier levels win outright: a host two configured providers share must not
    overturn an exact address match.
    """
    rows: list[tuple[str, str, str]] = []
    for row in list_providers(config_path=config_path):
        name = str(row.get("name") or "")
        if not name:
            continue
        try:
            resolved = resolve_provider_credentials(name, config_path=config_path)
        except Exception:  # noqa: BLE001 - one unusable provider must not stop the search
            continue
        if resolved:
            rows.append((name, resolved[0].rstrip("/"), resolved[1]))

    want = base_url.rstrip("/")
    for name, address, _key in rows:
        if address == want:
            return name

    want_host = urlparse(want).netloc
    if want_host:
        for name, address, _key in rows:
            if urlparse(address).netloc == want_host:
                return name

    if api_key:
        for name, _address, key in rows:
            if key and key == api_key:
                return name
    return None


def resolve_provider_credentials(name: str, *, config_path: Path | None = None) -> tuple[str, str] | None:
    """The address and key a request to ``name`` would actually go out on.

    Unredacted, unlike ``list_provider_endpoints``: this answers for a caller
    that is about to make the call, not for a screen. The selection is the one
    ``test_provider`` makes -- the first endpoint holding a key, falling back to
    the first endpoint's address and then to the spec's default -- so a caller
    reaching a provider through here reaches the address the runtime would.

    ``None`` for a provider whose credential is not a key in the config: an
    OAuth seat's token is fetched and refreshed by the flow that owns it, and
    handing out a stale one would be worse than saying nothing. ``None`` too
    when no key is configured, which reads as "not set up" rather than as an
    anonymous request to somebody's paid endpoint.
    """
    section = _validated_provider_section(name, config_path=config_path)
    if section is None:
        return None
    api_base, api_key, _ = provider_connection(name, section)
    if not api_key or not api_base:
        return None
    return api_base, api_key


def _validated_provider_section(name: str, *, config_path: Path | None = None) -> Any | None:
    """The section a request to ``name`` would be built from, validated.

    ``None`` for an OAuth seat, whose credential is not a key in the config, and
    for a config that cannot be read. A section that does not validate falls
    back to the schema's defaults, the same way the request path does.
    """
    name = canonical_provider_name(name)
    spec = _provider_spec(name)
    if spec is not None and spec.is_oauth:
        return None
    path = config_path or get_config_path()
    try:
        data = read_raw_or_raise(path)
    except Exception:
        return None
    try:
        cls, _ = _load_provider_endpoints(name, data)
        return cls.model_validate(_raw_section(data, name))
    except ValidationError:
        # A hand-edited section with a wrong type is not a reason to raise at a
        # caller that only asked about it. Both calls are inside the guard: the
        # loader validates the section too, so catching only the second let the
        # same bad config raise from one line higher.
        return _provider_schema_cls(name)()


def resolve_provider_tls_verify(name: str, *, config_path: Path | None = None) -> bool:
    """Whether a request to ``name`` checks the endpoint's certificate.

    Read off the same validated section :func:`resolve_provider_credentials`
    reads, so the verdict and the address it applies to come from one place.
    ``True`` when there is no section to read -- an OAuth seat, a provider the
    config does not name, an unreadable file: verification is the default every
    section has always had, and a caller with no credential to send has nothing
    for an opt-out to apply to.
    """
    section = _validated_provider_section(name, config_path=config_path)
    return True if section is None else bool(getattr(section, "tls_verify", True))


def provider_connection(name: str, section: Any) -> tuple[str, str, dict[str, str]]:
    """The address, key and headers a request to ``name`` goes out on, read off ``section``.

    The selection :func:`resolve_provider_credentials` makes, for a caller already
    holding the validated section (or ``None`` for none): the first endpoint with a
    key, else the first endpoint's address, then the spec's default. The headers
    are that same endpoint's, the section's flat ones included where it names
    none -- a url/key/header group is reachable only whole. Any part may come back
    empty -- an OAuth seat hands out no key, a vendor nothing here knows an
    address for has none, and a named-but-unset ``apiKeyEnv`` reads the same way
    -- and what an empty part means is the caller's to say. Reading the variable
    here rather than refusing lets config assembly (the media tools, the web
    borrow) keep working; the build is what names an unset one.
    """
    from raven.providers.auth import MissingCredentialsError

    name = canonical_provider_name(name)
    spec = _provider_spec(name)
    if spec is not None and spec.is_oauth:
        return "", "", {}
    try:
        endpoints = provider_endpoints_for_request(section) if section is not None else []
    except MissingCredentialsError:
        endpoints = []
    endpoint = next((ep for ep in endpoints if ep.api_key), endpoints[0] if endpoints else None)
    api_key = endpoint.api_key if endpoint else ""
    api_base = (
        (endpoint.api_base if endpoint else None)
        or (spec.default_api_base if spec else "")
        # A vendor whose registry entry names no address is not a vendor with
        # no address: OpenAI and DeepSeek rely on their SDK's built-in default,
        # which a bare client does not know. Without this, a caller holding a
        # real key for the most common embedding provider of all was told the
        # provider had no usable credential.
        or _PROVIDER_BASE_URL_FALLBACK.get(name, "")
    )
    headers = dict(endpoint.extra_headers or {}) if endpoint else {}
    return str(api_base or "").rstrip("/"), str(api_key or ""), headers


def test_provider(
    name: str,
    *,
    timeout_s: int = 10,
    config_path: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    full_catalogue: bool = False,
    check_credential: bool = False,
    section_override: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify a provider's credentials via a free GET request to ``/v1/models``.

    ``section_override`` lays the given fields (schema spellings: ``api_key``,
    ``api_base``) over the stored section before anything is read off it, so a
    credential a form holds and has not saved yet is judged exactly as the
    stored one would be -- same address, same relay headers. A read either
    way: nothing is written.

    ``full_catalogue`` asks for everything the provider serves rather than just
    enough to check the credential: some file their embedding and image models
    at sibling endpoints (``_CATALOGUE_EXTRAS``), and a list that omits them is
    missing whole classes of model. Off by default, because the credential check
    is answered by the first response and a probe should not cost three
    requests to say the same thing.

    Why ``/v1/models`` rather than a chat completion (same rationale as
    hermes-agent's ``doctor._probe_apikey_provider``):

    - Zero token cost — metadata endpoint, not LLM-generated content.
    - No charge to the user, doesn't burn inference quota.
    - Supported by virtually every OpenAI-compatible provider (the 18 we
      ship today).
    - No "which test model?" maintenance burden.

    Behavior:

    1. Look up the provider's ``api_key`` or provider-specific OAuth access
       token and ``api_base``
       (falling back to ``ProviderSpec.default_api_base`` when unset).
    2. ``GET {api_base}/v1/models`` with ``Authorization: Bearer {key}`` --
       except a vendor in ``_CATALOGUE_SHAPES``, asked at its own catalogue
       with its own header unless the section names an address other than
       the vendor's own.
    3. Map status code → keyword (see ``_HTTP_STATUS_MAP``), with a 400 that
       names the key invalid read as ``invalid_key``. Unknown codes
       render as ``http_{code}``. Network errors → ``network_error``, with
       two named apart: a server certificate that fails verification →
       ``certificate_untrusted``, and a proxy from the environment that
       cannot be reached → ``proxy_unreachable``. The certificate is named
       on every path whose failure still carries the handshake's error,
       OAuth token renewal included; LiteLLM's Copilot token exchange and
       ChatGPT renewal drop that error, so those still read as the
       credential.

    Returns a dict, never raises. ``transport`` is injectable so unit tests
    can mount an ``httpx.MockTransport`` without touching real network.
    """
    name = canonical_provider_name(name)

    try:
        spec = _provider_spec(name)
        cls = _provider_schema_cls(name)
    except KeyError as exc:
        return {
            "ok": False,
            "status": "unknown_provider",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": str(exc),
        }

    path = config_path or get_config_path()
    data = read_raw_or_raise(path)
    raw_section = _raw_section(data, name)
    if section_override:
        raw_section = _with_override(raw_section, section_override)
    try:
        instance = cls.model_validate(raw_section)
    except ValidationError:
        instance = cls()

    # Same source as the request path (`provider_endpoints`), not a second
    # read of the flat fields -- an endpoints-only or `api_key_list` section
    # has no usable flat `api_key`, and reading that field here reported
    # `not_configured` on a section the runtime could already serve. The first
    # endpoint that actually holds a key is the one a request would use; none
    # holding one falls back to the first endpoint's address, matching what a
    # section with no endpoints at all (a single resolved entry echoing the
    # flat fields) already gave local/keyless providers.
    endpoints = provider_endpoints(instance)
    endpoint = next((ep for ep in endpoints if ep.api_key), endpoints[0] if endpoints else None)
    api_key = endpoint.api_key if endpoint else ""
    api_base = (endpoint.api_base if endpoint else None) or (spec.default_api_base if spec else "") or ""
    # From the same resolved endpoint as the key and the address, because a
    # relay that needs a header of its own refuses a request without it -- and
    # the request path already sends them (`providers/factory.py` hands each
    # endpoint's headers to its provider). A probe that dropped them reported a
    # working section as `invalid_key`.
    extra_headers = dict(endpoint.extra_headers or {}) if endpoint else {}
    # Read from the same instance the request path reads (`tls_verify` on the
    # section): a section that accepts its gateway's self-signed certificate
    # must not have its settings dialog report a working one as untrusted. The
    # flag rides only when it turns the knob -- the existing calls keep the
    # exact shape the probe's fakes were written against.
    tls_verify = getattr(instance, "tls_verify", True)
    probe_tls = {} if tls_verify else {"verify": False}
    derived_api_base = False

    # Before the token fetch below, which asks a question this backend does not
    # answer: its catalogue is the credential check.
    if spec and spec.name == "openai_codex":
        return _probe_codex_catalog(timeout_s=timeout_s)

    if spec and spec.name == "github_copilot":
        return _probe_copilot_seat(timeout_s=timeout_s, transport=transport)

    if spec and spec.is_oauth:
        try:
            if spec.name in {"minimax_global", "minimax_cn"}:
                from raven.providers.minimax_oauth import get_token

                token = get_token("global" if spec.name == "minimax_global" else "cn")
                oauth_access = token.access
                api_base = token.resource_url
            else:
                # A new family must add its own branch: defaulting to another
                # family's reads the wrong credential and can start its device flow.
                raise RuntimeError(f"{spec.label} has no credential check here yet")
        except ImportError:
            return {
                "ok": False,
                "status": "oauth_token_missing",
                "elapsed_ms": 0,
                "http_status": None,
                "models_count": None,
                "model_ids": None,
                "error": "OAuth support is not installed",
            }
        except Exception as exc:
            return {
                "ok": False,
                # A renewal refused at the handshake is not a missing token:
                # signing in again meets the same certificate.
                "status": "certificate_untrusted" if is_untrusted_certificate(exc) else "oauth_token_missing",
                "elapsed_ms": 0,
                "http_status": None,
                "models_count": None,
                "model_ids": None,
                "error": str(exc),
            }
        if not oauth_access:
            return {
                "ok": False,
                "status": "oauth_token_missing",
                "elapsed_ms": 0,
                "http_status": None,
                "models_count": None,
                "model_ids": None,
                "error": "no OAuth token stored",
            }
        api_key = oauth_access

    # The probe reports on the credential a request would carry, so a flat
    # `apiKeyEnv` is resolved here. An unset variable gets its own verdict:
    # the section is configured -- it names the source -- and the fix is to
    # export the variable, which `not_configured` does not say.
    if not api_key and uses_flat_key(instance):
        from raven.providers.auth import MissingCredentialsError

        try:
            api_key = resolve_api_key_env(instance, provider=name)
        except MissingCredentialsError as exc:
            return {
                "ok": False,
                "status": "missing_env",
                "elapsed_ms": 0,
                "http_status": None,
                "models_count": None,
                "model_ids": None,
                "error": f"{exc.summary} {exc.remedy}".strip(),
            }

    if not api_key and not (spec and spec.is_local):
        return {
            "ok": False,
            "status": "not_configured",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": "api_key is empty",
        }

    if api_key and not api_key.isascii():
        # A header carries ASCII only, so such a key can never be sent: it is
        # text pasted from the wrong place, and httpx raising on it surfaced as
        # an internal error instead of a verdict on the key.
        return {
            "ok": False,
            "status": "invalid_key",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": "api_key contains non-ASCII characters",
        }

    extras = _CATALOGUE_EXTRAS.get(spec.name, ()) if (spec and full_catalogue) else ()
    shape = _CATALOGUE_SHAPES.get(spec.name) if spec else None
    native = shape(api_key) if shape and api_key else None
    own = _own_addresses(spec.name, native[0]) if spec and native else ()
    if native and (not api_base or api_base.rstrip("/") in own):
        # The vendor's own catalogue, for the vendors in `_CATALOGUE_SHAPES`,
        # whose catalogue neither a stored nor a derived address reaches. Asked
        # before the derivation below, which answers "" for most of them and
        # leaves the guard after it reporting `no_probe_endpoint` for a working key.
        #
        # Only when nothing else supplied an address, or the one supplied is the
        # vendor's own (`_own_addresses`): any other is somebody's proxy or a typo,
        # and the generic path asks it where it points. A proxy speaks the OpenAI
        # shape that path sends -- answering it with Google's header would break a
        # probe that works today. The vendor's own address speaks only its own
        # shape: Google's native routes read a bearer token as an OAuth token and
        # refuse it with 401 whatever the key, which the settings dialog reported
        # as a refused key.
        url, shaped = native
        # The vendor's own auth header wins over a configured one, for the same
        # reason `Authorization` does below: this probe reports on the credential
        # it resolved, not on one the section names beside it.
        return _probe_models_endpoint(
            url,
            _with_authoritative(extra_headers, shaped),
            timeout_s=timeout_s,
            transport=transport,
            **probe_tls,
            extras=extras,
        )

    if not api_base:
        # Asked here and not above: the branches in between return for the
        # families whose credential check is not an HTTP ping, and one of them
        # is Copilot -- whose driver starts a GitHub device flow when LiteLLM is
        # asked to resolve it. Deriving eagerly put that flow before the branch
        # that avoids it and hung `provider test github-copilot` on that login.
        # Derived rather than declared, and tracked as such: a 404 from an
        # address we guessed says the vendor has no models route there, while a
        # 404 from one the user typed is a typo they need to see.
        api_base = _litellm_api_base(spec)
        derived_api_base = bool(api_base)

    if not api_base:
        # No address, and for most of these there is nothing the user could have
        # supplied: the endpoint is compiled into the vendor's SDK, so there is
        # no `/models` to ping. Reporting `not_configured` told seven correctly
        # configured providers they were not set up, and pointed at a key they
        # had already set. Say what is true instead -- the credential is present
        # and this probe cannot reach the vendor.
        needs_user_address = bool(spec and (spec.is_local or spec.name == "azure_openai"))
        return {
            "ok": False,
            "status": "not_configured" if needs_user_address else "no_probe_endpoint",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": (
                "api_base is empty and provider has no default"
                if needs_user_address
                else "credential present; this vendor publishes no models endpoint to ping"
            ),
        }

    url = api_base.rstrip("/") + "/models"
    if "/v1" not in api_base:
        url = api_base.rstrip("/") + "/v1/models"

    headers = _with_authoritative(extra_headers, {"Authorization": f"Bearer {api_key}"} if api_key else {})
    if spec and spec.name in {"minimax_global", "minimax_cn"} and api_key:
        headers = _with_authoritative(headers, {"x-api-key": api_key})

    result = _probe_models_endpoint(url, headers, timeout_s=timeout_s, transport=transport, **probe_tls, extras=extras)
    if check_credential and api_key and result.get("status") == "valid":
        result = _confirm_credential(
            spec, api_base, url, headers, result, timeout_s=timeout_s, transport=transport, **probe_tls
        )
    if derived_api_base and result.get("status") == "http_404":
        # The address LiteLLM sends completions to is not always where the
        # catalogue lives -- DeepSeek's `/beta` lists no models, which is why
        # DeepSeek's catalogue is now filed in `_CATALOGUE_SHAPES` and no longer
        # reaches this. A 404 never says anything about the credential, so
        # reporting a failure here would be the same lie in a new spelling.
        return {
            **result,
            "ok": False,
            "status": "no_probe_endpoint",
            "error": "credential present; this vendor publishes no models endpoint to ping",
        }
    return result


def _litellm_api_base(spec: Any) -> str:
    """The endpoint LiteLLM would send this vendor's request to, or "".

    Asked rather than tabulated: LiteLLM already knows, because it is the thing
    that does the sending, and a second copy of these addresses is a second thing
    to keep current. It answers for four of the ten providers that ship no
    default; the rest compile the address into the vendor SDK and there is
    nothing to return.
    """
    if spec is None:
        return ""
    if spec.is_oauth:
        # Asked before the id is built, because building it can hide the answer:
        # `wire_model` strips the provider name entirely for the codex and azure
        # shapes, so the guard below would be handed a bare "probe-model" and see
        # nothing to object to. An OAuth provider's credential check is its own
        # flow, never a models ping, so there is nothing here for it either way.
        return ""

    from raven.providers.rates import may_prompt
    from raven.providers.wire import stored_model_id, wire_model

    # Asked of the stored form, not the wire form, for the same reason.
    stored = stored_model_id(spec.name, "probe-model")
    if may_prompt(stored):
        # Resolving one of these resolves its credentials on the way, and with no
        # token file that prints a device code and blocks. One answer to "can this
        # be handed to LiteLLM" for every caller -- see providers.rates.
        return ""
    try:
        from raven.providers.litellm_setup import import_litellm

        _, _, _, base = import_litellm().get_llm_provider(model=wire_model(stored, spec=spec))
    except Exception:
        return ""
    return base or ""


#: Sibling catalogue endpoints a provider serves beside its main one: the path
#: replacing the last segment of the probed URL, and what being listed there
#: proves about a model.
#:
#: OpenRouter files its embedding and image models away from ``/models``, which
#: is why a key that works listed 428 of the 511 models it serves and none of
#: the embedders. The endpoint is better evidence than the name is: nothing in
#: ``voyageai/voyage-code-4`` says embedding, and being served from
#: ``/embeddings/models`` says it outright.
#:
#: Only fetched for a full catalogue -- a credential probe is one request, and
#: three would make ``raven provider test`` three times as slow to answer the
#: same question.
_CATALOGUE_EXTRAS: dict[str, tuple[tuple[str, str], ...]] = {
    "openrouter": (("embeddings/models", "embedding"), ("images/models", "image-generation")),
}

#: The vendors whose catalogue the probe cannot find from an address alone.
#: Keyed by provider name; each entry answers "where, and with which headers"
#: for a key already in hand, and is consulted when the section names no
#: ``api_base`` of its own or the vendor's own address -- see the call site.
#:
#: None ships a ``default_api_base``. LiteLLM keeps Anthropic's, Google's and
#: OpenAI's address inside its SDK, so before this table the probe had nowhere to
#: ask and answered ``no_probe_endpoint`` for a perfectly good key; it sends
#: DeepSeek's completions to ``/beta``, which lists no models. Everything else
#: either speaks the OpenAI shape at an address the probe can derive or arrives
#: through its own probe (``_probe_codex_catalog``, ``_probe_copilot_seat``).
_CATALOGUE_SHAPES: dict[str, Any] = {
    "anthropic": lambda key: (
        "https://api.anthropic.com/v1/models?limit=1000",
        {"x-api-key": key, "anthropic-version": "2023-06-01"},
    ),
    # Google keys the request by header rather than by bearer token, and files
    # its catalogue under v1beta -- the ids come back as "models/gemini-...",
    # which `_probe_models_endpoint` strips.
    "gemini": lambda key: (
        "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
        {"x-goog-api-key": key},
    ),
    # These two take the bearer token. Their address is only shown in the
    # settings dialog, never stored, so a section rarely names one.
    "openai": lambda key: ("https://api.openai.com/v1/models", {"Authorization": f"Bearer {key}"}),
    "deepseek": lambda key: ("https://api.deepseek.com/v1/models", {"Authorization": f"Bearer {key}"}),
}


#: Where a vendor whose catalogue is public checks a key: a path under its
#: api_base that answers 401 to a key it does not know.
_CREDENTIAL_CHECKS: dict[str, str] = {
    "openrouter": "/key",
}

#: Sent in place of the real key to learn whether an endpoint looks at keys at
#: all. Shaped like no vendor's key, so no vendor can accept it.
_DECOY_KEY = "raven-credential-check-not-a-key"


def _confirm_credential(
    spec: Any,
    api_base: str,
    url: str,
    headers: dict[str, str],
    result: dict[str, Any],
    *,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
    verify: bool = True,
) -> dict[str, Any]:
    """Whether a 200 from a models endpoint says anything about the key.

    Some catalogues are public -- OpenRouter's answers anyone, with any key or
    none -- so a key of "111" read as verified. The same request with a key no
    vendor could accept tells the two apart: refused, and the first answer was
    about the key; answered too, and it was not. A vendor with a path that does
    check keys is asked there instead; any other is reported as unchecked
    rather than as verified.
    """
    decoy = {name: (f"Bearer {_DECOY_KEY}" if name.lower() == "authorization" else _DECOY_KEY) for name in headers}
    probe_kwargs = {} if verify else {"verify": False}
    control = _probe_models_endpoint(url, decoy, timeout_s=timeout_s, transport=transport, **probe_kwargs)
    if control.get("status") != "valid":
        return result
    check = _CREDENTIAL_CHECKS.get(spec.name) if spec else None
    if check:
        verdict = _probe_models_endpoint(
            api_base.rstrip("/") + check, headers, timeout_s=timeout_s, transport=transport, **probe_kwargs
        )
        if verdict.get("status") == "valid":
            return result
        if verdict.get("status") == "invalid_key":
            return {**result, "ok": False, "status": "invalid_key", "http_status": verdict.get("http_status")}
    return {
        **result,
        "ok": False,
        "status": "key_unchecked",
        "error": "this vendor's models endpoint answers without checking the key",
    }


def _env_proxy_for(url: str) -> str | None:
    """The proxy httpx takes from the environment for ``url``, or None.

    Verbatim, credentials included: only for matching against error text and
    for ``_without_userinfo`` -- never for a result that leaves this module.
    """
    import urllib.request
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        # Asked after the request already failed: an address that does not
        # parse is reported as that failure, not raised past it.
        return None
    if not parts.hostname or urllib.request.proxy_bypass(parts.hostname):
        return None
    proxies = urllib.request.getproxies()
    return proxies.get(parts.scheme) or proxies.get("all") or None


#: Addresses a section can hold for a vendor in `_CATALOGUE_SHAPES` besides the
#: two `_own_addresses` reads off its catalogue. DeepSeek's settings field showed
#: `/beta` before it showed the root, and stored it, so sections saved then
#: still hold it.
_MORE_OWN_ADDRESSES: dict[str, tuple[str, ...]] = {
    "deepseek": ("https://api.deepseek.com/beta",),
}


def _own_addresses(vendor: str, catalogue: str) -> tuple[str, ...]:
    """The addresses a section can hold and still name ``vendor`` itself: its
    bare host and the root its ``catalogue`` hangs from, plus any in
    `_MORE_OWN_ADDRESSES`.

    A section's address is matched against these as written, not by host.
    Only the vendor serves its own host, but a path or a port it does not
    answer at is a typo or somebody's proxy, and taken for the vendor it was
    answered from the vendor's catalogue, so a typo read as a verified key.
    Asked where it points, it gets that address's own answer -- for a typo,
    the 404 the user needs to see.
    """
    root = catalogue.split("?", 1)[0].removesuffix("/models")
    parts = urlparse(root)
    return (f"{parts.scheme}://{parts.netloc}", root, *_MORE_OWN_ADDRESSES.get(vendor, ()))


def _without_userinfo(url: str) -> str:
    """``url`` with any ``user:password@`` dropped.

    A proxy is commonly configured as ``http://user:password@host:port``, and a
    probe's error travels to the browser, where it is shown as a tooltip.
    httpx also takes one with no scheme (``user:password@host:port``, read as
    http://), which ``urlsplit`` files under the path, so that form is split by
    hand.
    """
    from urllib.parse import urlsplit, urlunsplit

    if "://" not in url:
        authority, sep, rest = url.partition("/")
        return authority.rsplit("@", 1)[-1] + sep + rest
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))


def _with_authoritative(configured: dict[str, str], authoritative: dict[str, str]) -> dict[str, str]:
    """``configured`` headers with ``authoritative`` ones laid over them.

    Overlaid by NAME, not by key: an HTTP header name means the same thing
    whichever way it is capitalized and a Python dict does not, so a section
    spelling the probe's own header differently would otherwise keep its entry
    and the request would carry both values -- a relay requiring one bearer
    reads that as neither, and the probe would report a working key as refused.

    The authoritative headers are what the probe resolves itself (its bearer,
    and a vendor's shaped auth header); a configured one is the section's, and
    the probe reports on the credential it resolved.
    """
    lowered = {name.lower() for name in authoritative}
    return {**{k: v for k, v in configured.items() if k.lower() not in lowered}, **authoritative}


def _probe_models_endpoint(
    url: str,
    headers: dict[str, str],
    *,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
    verify: bool = True,
    extras: tuple[str, ...] = (),
) -> dict[str, Any]:
    """GET a models endpoint and report the result in the probe's vocabulary.

    What to ask and what to send is the caller's answer. A vendor that refuses the
    request every other one accepts is the reason there is more than one caller;
    how the answer is reported is the same for all of them. ``verify=False``
    accepts a certificate whose chain the machine holds no root for -- a
    self-signed gateway, an internal CA -- reading the section's ``tls_verify``.

    ``extras`` are sibling catalogues to fold into the same answer -- see
    ``_CATALOGUE_EXTRAS``. They are additions only: one of them refusing, or
    going away entirely, must not turn a good main list into a failed probe,
    because the credential it would be reporting on is plainly working.
    """
    import time

    start = time.monotonic()
    client_kwargs: dict[str, Any] = {"timeout": timeout_s}
    if transport is not None:
        client_kwargs["transport"] = transport
    else:
        client_kwargs["verify"] = verify

    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        # A proxy from the environment that is not listening fails as a plain
        # "connection refused", which reads as the vendor being down or the key
        # being wrong. Naming the proxy is the only thing that points the reader
        # at the real fault.
        raw_proxy = _env_proxy_for(url) if transport is None else None
        proxy = _without_userinfo(raw_proxy) if raw_proxy else None
        # Also covers httpx quoting a scheme-less proxy with the http:// it
        # assumed: the value as set is a substring of that.
        detail = str(exc).replace(raw_proxy, proxy) if raw_proxy and proxy else str(exc)
        # Ahead of the proxy: one that inspects TLS opens the tunnel and then
        # presents its own certificate, so a refused certificate behind a proxy
        # is not that proxy being unreachable.
        if is_untrusted_certificate(exc):
            return {
                "ok": False,
                "status": "certificate_untrusted",
                "elapsed_ms": int((time.monotonic() - start) * 1000),
                "http_status": None,
                "models_count": None,
                "model_ids": None,
                "error": detail,
            }
        if proxy and isinstance(exc, (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout)):
            return {
                "ok": False,
                "status": "proxy_unreachable",
                "elapsed_ms": int((time.monotonic() - start) * 1000),
                "http_status": None,
                "models_count": None,
                "model_ids": None,
                "error": f"proxy {proxy} is not reachable: {detail}",
                "proxy": proxy,
            }
        return {
            "ok": False,
            "status": "network_error",
            "elapsed_ms": int((time.monotonic() - start) * 1000),
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": detail,
        }

    elapsed_ms = int((time.monotonic() - start) * 1000)
    status_keyword = _HTTP_STATUS_MAP.get(resp.status_code, f"http_{resp.status_code}")
    if resp.status_code == 400 and _refuses_the_key(resp):
        status_keyword = "invalid_key"

    models_count: int | None = None
    model_ids: list[str] | None = None
    model_facts: dict[str, dict[str, list[str]]] = {}
    if resp.status_code == 200:
        try:
            payload = resp.json()
            model_ids = _ids_from_payload(payload)
            if model_ids is not None:
                models_count = len(model_ids)
                model_facts = _model_facts_from_payload(payload)
        except Exception:
            models_count = None
            model_ids = None
            model_facts = {}

    implied: dict[str, str] = {}
    if extras and resp.status_code == 200 and model_ids is not None:
        base = url.rsplit("/", 1)[0]
        known = set(model_ids)
        for path, capability in extras:
            for mid in _sibling_ids(f"{base}/{path}", headers, timeout_s=timeout_s, transport=transport):
                # What the endpoint proves holds whether or not the main list
                # named it first: a model can be in both, and being served from
                # `/embeddings/models` is the same fact either way.
                implied[mid] = capability
                if mid not in known:
                    known.add(mid)
                    model_ids.append(mid)
        models_count = len(model_ids)

    return {
        "implied_capabilities": implied,
        "model_facts": model_facts,
        "ok": resp.status_code == 200,
        "status": status_keyword,
        "elapsed_ms": elapsed_ms,
        "http_status": resp.status_code,
        "models_count": models_count,
        "model_ids": model_ids,
        "error": None if resp.status_code == 200 else f"HTTP {resp.status_code}",
    }


def _refuses_the_key(resp: httpx.Response) -> bool:
    """Whether a 400 names the key as what the vendor refused.

    Google answers a key it does not know with 400 rather than the 401 the status
    table maps: INVALID_ARGUMENT, carrying an ErrorInfo detail whose reason is
    ``API_KEY_INVALID``. Read by status alone that was ``http_400`` -- "couldn't
    verify" -- for a key the vendor had named as wrong.
    """
    try:
        details = resp.json()["error"]["details"]
    except (ValueError, KeyError, TypeError):
        return False
    return isinstance(details, list) and any(
        isinstance(detail, dict) and detail.get("reason") == "API_KEY_INVALID" for detail in details
    )


def _sibling_ids(
    url: str,
    headers: dict[str, str],
    *,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> list[str]:
    """Ids from one more catalogue endpoint, or none. Never raises.

    Quieter than the main probe on purpose: this one is not reporting on the
    credential, so anything other than a clean answer is simply nothing to add.
    """
    client_kwargs: dict[str, Any] = {"timeout": timeout_s}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.get(url, headers=headers)
        if resp.status_code != 200:
            return []
        payload = resp.json()
    except Exception:  # noqa: BLE001 - an extra list is an addition, not a verdict
        return []
    # `or []` is the whole promise of the signature: `_ids_from_payload` answers
    # None for a 200 whose body is not a catalogue at all, and the caller
    # iterates this straight. A sibling that says `{"error": "no such
    # collection"}` is nothing to add, exactly like a 500 -- not a reason to
    # lose the main list that already came back.
    return _ids_from_payload(payload) or []


def _catalogue_rows(payload: Any) -> list[Any] | None:
    """The per-model objects in a catalogue response, or None if it is not one.

    ``data`` is the OpenAI shape every compatible vendor answers with; ``models``
    is Google's and Ollama's. Reading only the first reported a 200 with no
    models at all for those two, which renders exactly like a vendor that serves
    nothing.
    """
    if isinstance(payload, dict):
        for key in ("data", "models"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return None


def _model_id(item: dict[str, Any]) -> str:
    mid = item.get("id") or item.get("name")
    # Google returns "models/gemini-3-pro"; the id a request carries is the
    # last segment.
    if isinstance(mid, str) and mid.startswith("models/"):
        mid = mid.split("/", 1)[1]
    return mid if isinstance(mid, str) else ""


def _ids_from_payload(payload: Any) -> list[str] | None:
    """The model ids in a catalogue response, or None if it is not one."""
    data = _catalogue_rows(payload)
    if data is None:
        return None
    return [mid for item in data if isinstance(item, dict) and (mid := _model_id(item))]


#: The endpoint types a model list may name, and the capability each proves.
#: new-api and the gateways built on it publish these per model.
_ENDPOINT_CAPABILITIES: dict[str, str] = {
    "image-generation": "image-generation",
    "embeddings": "embedding",
    "jina-rerank": "rerank",
    "openai-video": "video-generation",
}


#: Spellings a vendor uses for a modality the shared vocabulary calls something
#: else. OpenRouter spells an embedder's output ``"embeddings"``; the vocabulary
#: calls that ``"vector"``.
_OUTPUT_ALIASES: dict[str, str] = {"embeddings": "vector"}


def _output_modalities(item: dict[str, Any]) -> list[str]:
    """What this model says it writes, under either spelling a catalogue uses.

    OpenRouter files the field under ``architecture``; DeepSeek puts it at the
    top level. Both are the vendor's own statement about the deployment.
    """
    architecture = item.get("architecture")
    values = architecture.get("output_modalities") if isinstance(architecture, dict) else None
    if values is None:
        values = item.get("output_modalities")
    if not isinstance(values, list):
        return []
    return [_OUTPUT_ALIASES.get(value, value) for value in values if isinstance(value, str) and value]


def _endpoint_capabilities(item: dict[str, Any]) -> list[str]:
    values = item.get("supported_endpoint_types")
    if not isinstance(values, list):
        return []
    return [
        _ENDPOINT_CAPABILITIES[value] for value in values if isinstance(value, str) and value in _ENDPOINT_CAPABILITIES
    ]


def _model_facts_from_payload(payload: Any) -> dict[str, dict[str, list[str]]]:
    """What each row of a catalogue says about itself.

    Only rows carrying at least one fact are listed: an id alone says nothing a
    name does not already say.
    """
    data = _catalogue_rows(payload)
    if data is None:
        return {}
    facts: dict[str, dict[str, list[str]]] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        mid = _model_id(item)
        if not mid:
            continue
        outputs = _output_modalities(item)
        capabilities = _endpoint_capabilities(item)
        if outputs or capabilities:
            facts[mid] = {"capabilities": capabilities, "output_modalities": outputs}
    return facts


def _probe_copilot_seat(*, timeout_s: float, transport: httpx.BaseTransport | None) -> dict[str, Any]:
    """Verify a Copilot seat the way its backend accepts being asked.

    Nothing about this one fits the generic probe. The endpoint arrives with the
    credential rather than from the registry, so the generic path answered
    "api_base is empty and provider has no default" without ever asking. And the
    endpoint refuses a request carrying only an ``Authorization`` header: the
    driver sends a set of editor headers on every call, which is what tells the
    backend an editor is asking, so one header would report a working seat as a
    bad credential. Both come from the driver rather than from a guess here.
    """
    if not oauth_credentials_present("github_copilot"):
        return {
            "ok": False,
            "status": "oauth_token_missing",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": "no credentials found -- run `raven provider login github-copilot`",
        }

    from raven.providers.litellm_setup import import_litellm

    import_litellm()  # points the authenticator at raven's OAuth directory
    from litellm.llms.github_copilot.authenticator import Authenticator
    from litellm.llms.github_copilot.common_utils import get_copilot_default_headers

    try:
        authenticator = Authenticator()
        # Exchanges the stored device token for an API key when the cached one has
        # expired, so this is where a revoked seat surfaces.
        api_key = authenticator.get_api_key()
        api_base = authenticator.get_api_base()
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return {
            "ok": False,
            "status": "oauth_token_missing",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": str(exc),
        }

    if not api_key:
        return {
            "ok": False,
            "status": "oauth_token_missing",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": "no OAuth token stored",
        }

    if not api_base:
        return {
            "ok": False,
            "status": "oauth_token_missing",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": "the credential names no API endpoint -- run `raven provider login github-copilot`",
        }

    return _probe_models_endpoint(
        api_base.rstrip("/") + "/models",
        get_copilot_default_headers(api_key),
        timeout_s=timeout_s,
        transport=transport,
    )


def _probe_codex_catalog(*, timeout_s: float) -> dict[str, Any]:
    """Verify a Codex credential the way the backend will accept being asked.

    The generic probe requests ``{api_base}/v1/models``, which this backend does
    not serve: a valid OAuth credential came back refused, reading as a bad key.
    Its catalogue endpoint is both the credential check and the answer to what the
    account may use.
    """
    import time

    from raven.providers.chatgpt_token import stored_credentials
    from raven.providers.codex_catalog import account_models, reset_cache

    start = time.monotonic()
    reset_cache()  # a probe reports on now, not on what a picker asked minutes ago

    if stored_credentials() is None:
        return {
            "ok": False,
            "status": "oauth_token_missing",
            "elapsed_ms": 0,
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": "no credentials found -- run `raven provider login openai-codex`",
        }

    # Strict, so a failure is reported rather than flattened into an empty list --
    # and sorted into the one thing the user can do about it. The recovery menus
    # offer signing in again on one status and Retry on the other, so a credential
    # problem reported as a network one strands the user on a screen that cannot
    # fix it. Two ways to arrive at "sign in again": the token could not be
    # produced at all, and the endpoint refused the one that was.
    #
    # The split is not clean and does not claim to be -- the driver wraps a network
    # failure during refresh in the same error as a revoked token -- so it sorts by
    # which action has a chance of helping, and both messages name both causes.
    try:
        models = account_models(timeout=timeout_s, strict=True)
    except RuntimeError as exc:
        return {
            "ok": False,
            "status": "oauth_token_missing",
            "elapsed_ms": int((time.monotonic() - start) * 1000),
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": str(exc),
        }
    except httpx.HTTPStatusError as exc:
        refused = exc.response.status_code in (401, 403)
        return {
            "ok": False,
            "status": "oauth_token_missing" if refused else "network_error",
            "elapsed_ms": int((time.monotonic() - start) * 1000),
            "http_status": exc.response.status_code,
            "models_count": None,
            "model_ids": None,
            "error": (
                f"the account refused this credential ({exc.response.status_code}) -- "
                "run `raven provider login openai-codex`"
                if refused
                else str(exc)
            ),
        }
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        return {
            "ok": False,
            "status": "certificate_untrusted" if is_untrusted_certificate(exc) else "network_error",
            "elapsed_ms": int((time.monotonic() - start) * 1000),
            "http_status": None,
            "models_count": None,
            "model_ids": None,
            "error": str(exc),
        }

    elapsed_ms = int((time.monotonic() - start) * 1000)
    if not models:
        return {
            "ok": False,
            "status": "oauth_token_missing",
            "elapsed_ms": elapsed_ms,
            "http_status": None,
            "models_count": 0,
            "model_ids": [],
            "error": "the account offers no models -- the credential may have been revoked; "
            "run `raven provider login openai-codex`",
        }

    return {
        "ok": True,
        "status": "valid",
        "elapsed_ms": elapsed_ms,
        "http_status": 200,
        "models_count": len(models),
        "model_ids": list(models),
        "error": None,
    }


def lend_provider_credentials(provider: str) -> dict[str, str]:
    """The api_key and base_url of a provider raven is already connected to.

    Only a group this can hand over whole: see the header check below.

    Read through ``provider_endpoints_for_request``, which is the one place that
    knows the precedence a section can be written in -- ``endpoints`` first,
    then ``api_key_list``, then the flat pair -- and resolves a flat
    ``apiKeyEnv`` into the key the section actually holds. Reading ``api_key``
    off the section instead answers "" for both of the shapes that precedence
    exists for, so a provider serving traffic every day would be offered as a
    lender and then refuse to lend.

    This asks a narrower question than ``credential_status``, which owns "is
    this Provider usable": a provider can be perfectly usable and have nothing
    to lend, because an OAuth token file and a keyless local address both
    satisfy usability without a key that means anything anywhere else.

    Copied, not referenced. The alternative -- storing the provider's name and
    resolving it on every read -- would follow a later key change on its own,
    but this file is read by EverOS as well as by raven, and a field only raven
    resolves is a field EverOS reads as an endpoint it cannot reach. `provider`
    is also already taken there for EverOS's own meaning (`[rerank]` carries
    one). The CLI's onboarding already copies (see `_resolve_reuse_llm_creds`),
    so copying is the meaning the file already has.

    Raises:
        KeyError: no such provider is configured.
        ValueError: it is configured but has nothing that can be handed over
            whole -- no key to lend, a key held in an environment variable that
            is not set, or a group that authenticates with headers.
    """
    from raven.config import load_config

    # `ProvidersConfig.get`, never attribute access: a provider stored under a
    # hyphenated or camelCase key is invisible to the attribute, and the ones
    # raven carries no spec for are exactly the ones stored that way. It
    # canonicalises the name itself. Parsed rather than raw, because the file
    # spells its fields in camelCase and `provider_endpoints` reads the
    # schema's names.
    section = load_config().providers.get(provider)
    if section is None:
        raise KeyError(provider)

    # The first endpoint holding a key. A section can offer several, and any one
    # of them is a key that works against the same address. Read through the
    # request-side reader, so a section whose flat key is an environment
    # variable lends the variable's value rather than nothing.
    try:
        endpoints = provider_endpoints_for_request(section, provider=provider)
    except MissingCredentialsError as exc:
        raise ValueError(f"{provider} has no api key to lend: {exc.summary}") from exc
    lent = next((e for e in endpoints if e.api_key), None)
    if lent is None:
        raise ValueError(f"{provider} has no api key to lend")
    # A url/key/header group is reachable only whole. A borrowing section holds a
    # model, an api_key and a base_url and nothing else, so a group whose
    # requests only authenticate with a header cannot be expressed here.
    # Lending the pair without it hands over a credential that will be refused
    # at the far end and reports a provider serving traffic every day as
    # unreachable.
    if lent.extra_headers:
        raise ValueError(
            f"{provider} authenticates with headers ({', '.join(sorted(lent.extra_headers))}), "
            "and this lends an address and a key only"
        )

    spec = find_by_name(provider)
    # Always answered, empty included. A borrowing section is being pointed at
    # this provider, and what its `base_url` holds belongs to whoever it pointed
    # at before -- leaving the field out keeps that one. An EverOS role moved
    # from an OpenRouter model to a DeepSeek one ended up with DeepSeek's key at
    # OpenRouter's address, which the far end refuses.
    #
    # The same three steps `resolve_provider_credentials` reads, for the same
    # reason: a registry entry naming no address is not a vendor without one,
    # and the section this feeds is read by a bare client that has no built-in
    # default to fall back on. Answering "" for DeepSeek would trade a stale
    # address for a missing one, which EverOS refuses just as flatly.
    #
    # "" is left only for a vendor no table here knows an address for, and it
    # deletes the field rather than leaving it: what stands there was reached
    # with somebody else's key. That is the lesser of two wrongs, not a good
    # outcome -- the section's own readers (`role_configured_in`, and the LED
    # beside it) ask `model and api_key` and cannot tell a section with no
    # address from a working one, so nothing reports the gap until something
    # calls the role. Any vendor that turns up here wants an entry in the
    # table above rather than this branch.
    base_url = (
        str(lent.api_base or "")
        or str(getattr(spec, "default_api_base", "") or "")
        or _PROVIDER_BASE_URL_FALLBACK.get(canonical_provider_name(provider), "")
    )
    return {"api_key": lent.api_key, "base_url": base_url}


# Providers whose main model can be reused as a bare-OpenAI-client memory LLM:
# they speak the OpenAI chat-completions protocol. OAuth providers
# (github_copilot / openai_codex) and non-OpenAI wire protocols
# (anthropic / gemini) are excluded.
_OPENAI_COMPATIBLE_PROVIDERS = {"openrouter", "openai", "deepseek", "custom"}


def _resolve_model_provider(model: str) -> str | None:
    """Best-effort: which configured provider does ``model`` belong to?

    Prefixed models (``openrouter/...`` / ``openai/gpt-4o``) read off the head.
    A custom endpoint stores its model as a BARE id (e.g. ``qwen-max``) with no
    prefix, so an unrecognized head falls back to ``"custom"`` when a custom
    provider is actually configured with a key. Returns ``None`` when no match.
    """
    if not model:
        return None
    head, _ = split_model_id(model)
    if head:
        try:
            provider_field_specs(head)
            return head
        except KeyError:
            pass
    # No usable prefix -> could be a bare custom-endpoint model.
    from raven.config import load_config
    from raven.providers.auth import credential_status

    custom = load_config().providers.get("custom")
    if custom is not None and credential_status("custom", custom).ok:
        return "custom"
    # A bare id that still matches a known provider head (rare; e.g. a direct
    # provider's bare default before prefixing) -- accept the head if known.
    return head if head in _OPENAI_COMPATIBLE_PROVIDERS else None


def _bare_openai_settings(main_model: str) -> dict[str, str | None]:
    """Map a litellm-style main model to bare OpenAI-client settings.

    A bare client posts ``model`` to ``base_url`` with ``api_key``, so:
      - strip the provider's litellm prefix to the bare model id the upstream
        endpoint expects (``openrouter/anthropic/claude-x`` -> ``anthropic/claude-x``;
        a custom endpoint's bare id is used as-is);
      - resolve the provider's real ``base_url`` (configured ``apiBase`` ->
        registry ``default_api_base`` -> a known fallback);
      - carry the provider's stored api_key.
    """
    provider = _resolve_model_provider(main_model) or split_model_id(main_model)[0]
    spec = find_by_name(provider)
    # Through the ops library, so a section still stored under the provider's
    # pre-rename name is found -- a raw lookup by the resolved name is not.
    #
    # No `if spec` gate: LiteLLM-only vendors have no spec of ours yet their
    # section holds real credentials, and gating on the spec silently handed the
    # probe an empty api_key while the main model was working fine.
    try:
        _resolved = get_provider_config(provider, redact_secrets=False)
    except KeyError:
        _resolved = {}
    prov_cfg = {"apiKey": _resolved.get("api_key"), "apiBase": _resolved.get("api_base")} if _resolved else {}

    # Strip the routing prefix to the bare model id the upstream endpoint
    # expects: litellm consumes it, the raw OpenAI client must not see it. Only
    # a prefix naming this provider is stripped -- a custom endpoint stores a
    # bare id already, and anything else is part of the vendor's own model id.
    bare_model = main_model
    head, rest = split_model_id(main_model)
    known_prefixes = set(spec.route_names) if spec else {normalize_provider_name(provider)}
    if spec:
        known_prefixes.add(normalize_provider_name(spec.model_prefix))
    if head and head in known_prefixes:
        bare_model = rest

    base_url = (
        prov_cfg.get("apiBase")
        or (getattr(spec, "default_api_base", "") if spec else "")
        or _PROVIDER_BASE_URL_FALLBACK.get(provider)
    )
    return {
        "model": bare_model,
        "api_key": prov_cfg.get("apiKey"),
        "base_url": base_url,
    }


def resolve_main_model(main_model: str) -> dict[str, Any]:
    """What raven knows about the main chat model, for a plugin to reuse.

    Which provider owns the model, whether that provider speaks the OpenAI
    chat protocol (``openai_compatible`` -- the only kind a bare OpenAI client
    can talk to), and the bare ``model`` / ``api_key`` / ``base_url`` a client
    like that needs. One call rather than four, because a plugin asking any of
    these is asking about the provider registry, which is host knowledge: this
    is the whole of it an onboarding screen gets.

    ``provider`` is ``None`` for a model no configured provider claims, and the
    settings are then whatever the bare head resolves to -- best effort, same
    as before.
    """
    provider = _resolve_model_provider(main_model)
    out: dict[str, Any] = {
        "provider": provider,
        "openai_compatible": bool(main_model) and provider in _OPENAI_COMPATIBLE_PROVIDERS,
    }
    if main_model:
        out.update(_bare_openai_settings(main_model))
    return out


__all__ = [
    "lend_provider_credentials",
    "resolve_main_model",
    "provider_field_specs",
    "provider_serving_at",
    "resolve_provider_credentials",
    "resolve_provider_tls_verify",
    "list_providers",
    "get_provider_config",
    "set_provider_fields",
    "reset_provider",
    "add_provider_endpoint",
    "remove_provider_endpoint",
    "list_provider_endpoints",
    "test_provider",
    "oauth_credentials_present",
    "copilot_token_dir",
    "COPILOT_TOKEN_FILES",
]
