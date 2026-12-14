"""The provider base every adapter subclasses: the paper's interface plus the shared machinery.

:mod:`raven.contracts.llm_provider` declares what a provider answers; this
module is how the answers get produced -- request sanitizing, error
classification, the retry ladder, the tool-image rejection recovery, tracing
-- and the error-string helpers the harness reads a swallowed failure with.
The paper's shapes are re-exported so one import path serves both.
"""

import asyncio
import json
import random
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

from loguru import logger

from raven.contracts.llm_provider import (  # noqa: F401
    CallRecord,
    ChatDelta,
    ErrorClassification,
    GenerationSettings,
    LLMResponse,
    ProviderHTTPError,
    RunMeta,
    ToolCallRequest,
    TruncationInfo,
)
from raven.contracts.llm_provider import LLMProvider as _LLMProviderPaper
from raven.observability import semconv
from raven.providers import call_record, usage_record
from raven.providers.call_timeout import CallTimeoutError
from raven.providers.first_byte import FirstByteTimeoutError, StreamIdleTimeoutError
from raven.tracing import trace

# Wordings providers use to reject list-type content in a tool message. Each is
# a real 400 body, not a guess: the first group was measured against
# OpenRouter -> OpenAI, the rest are the set Hermes accumulated across vendors
# (agent/error_classifier.py, MIT, see LICENSES/MIT-hermes-agent.txt).
#
# Some are ambiguous alone -- "text is not set" says nothing about images -- and
# that is safe here because the recovery is a no-op when no tool result actually
# carries one, so a false match costs nothing and never retries blind.
_TOOL_IMAGE_REJECTION_PATTERNS = (
    # OpenAI, measured: "Invalid 'messages[2]'. Image URLs are only allowed for
    # messages with role 'user', but this message with role 'tool' contains an
    # image URL."
    "only allowed for messages with role",
    # Xiaomi MiMo: {"code":"400","message":"Param Incorrect","param":"text is not set"}
    "text is not set",
    # Generic "tool message must be a string" shapes
    "tool message content must be a string",
    "tool content must be a string",
    "tool message must be a string",
    # OpenAI-compatible servers rejecting list content at schema validation.
    # The DeepInfra wording was measured on 2026-07-31 (422, not 400):
    # {"message":"Input should be a valid string","param":"messages.2.function..."}
    "expected string, got list",
    "expected string, got array",
    "input should be a valid string",
    # Alibaba / DashScope
    "tool_call.content must be string",
)


_EXC_NAME_PREFIX_RE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception))\s*:\s*")


_JSON_MESSAGE_RE = re.compile(r'"message"\s*:\s*"([^"]*)"')


_LLM_ERROR_CONTENT_RE = re.compile(
    r"^Error calling LLM \((?P<category>[a-z_]+)(?:@(?P<provider>[A-Za-z0-9._-]+))?\):\s*(?P<detail>.*)$",
    re.DOTALL,
)


#: How much of a provider's own account of a failure travels with the failure.
#: A vendor body runs to kilobytes -- a whole rejected prompt, an HTML error
#: page -- and the same sentence is read in a chat reply, a session marker, a
#: cron job record and a log line. The untouched body stays on the call record.
LLM_ERROR_DETAIL_MAX = 200

_ELLIPSIS = "..."

#: One clause per category ``LLMProvider._classify`` can return (which is where
#: ``tool_image_unsupported`` comes from too), plus ``upstream_transport_failure``,
#: which ``transport_failure_response`` attaches directly, and
#: ``protocol_mismatch``, which the streaming accumulator attaches to a stream
#: answered by a JSON document instead of an event stream. A category with no clause falls to
#: the default rather than going unsaid -- the trajectory replay's
#: ``replay_divergence`` is the one in-tree case -- and
#: ``test_error_classification`` holds the table to the classifier.
_LLM_ERROR_SUMMARIES = {
    "auth": "The provider rejected the credentials",
    "billing": "The provider reported a billing or quota problem",
    "context_overflow": "The request was longer than the model's context window",
    "first_byte_timeout": "The model sent nothing before the first-byte timeout expired",
    "image_too_large": "The provider refused an image for its size",
    "images_unsupported": "The model does not accept images",
    "invalid_request": "The provider rejected the request as malformed",
    "model_unavailable": "The model is not being served",
    "network": "The connection to the provider failed",
    "protocol_mismatch": "The endpoint does not speak the protocol this provider is configured for",
    "rate_limit": "The provider is rate limiting this account",
    "server": "The provider returned a server error",
    "stream_idle_timeout": "The model's stream stalled until the idle timeout expired",
    "tool_image_unsupported": "The provider refused an image carried in a tool result",
    "unparsable_response": "The provider's answer could not be read",
    "unknown": "The model call failed for a reason the runtime could not name",
    "upstream_transport_failure": "The upstream reported a failed call instead of an answer",
}

_LLM_ERROR_SUMMARY_DEFAULT = "The model call failed"


def _strip_json_error_body(text: str) -> str:
    """Replace a raw JSON error body with its human-readable message.

    Rewrites only when a message is actually extracted, and only within the
    parsed object's own boundary -- trailing text after the JSON survives, and
    a body yielding no message leaves the text unchanged rather than truncated.
    """
    idx = text.find("{")
    if idx == -1:
        return text
    candidate = text[idx:]
    if not candidate.startswith(('{"', "{'")):
        return text
    try:
        obj, end = json.JSONDecoder().raw_decode(candidate)
    except ValueError:
        # Malformed JSON has no knowable boundary; treat the rest of the text
        # as the body, which is the shape the swallowed litellm errors have.
        obj, end = None, len(candidate)
    message = ""
    if isinstance(obj, dict):
        err = obj.get("error")
        found = err.get("message") if isinstance(err, dict) else None
        found = found or obj.get("message")
        if isinstance(found, str):
            message = found.strip()
    if not message:
        m = _JSON_MESSAGE_RE.search(candidate[:end])
        message = m.group(1).strip() if m else ""
    if not message:
        return text
    head = text[:idx].rstrip()
    tail = candidate[end:].strip()
    return " ".join(part for part in (head, message, tail) if part)


def bound_llm_detail(detail: str) -> str:
    """``detail`` cut to ``LLM_ERROR_DETAIL_MAX``, marked when it was cut.

    One cutter for one number: the detail travels into a chat reply, a session
    marker, a cron job record and a log line, and a bound applied at each of
    those would be four numbers that drift apart. The vendor's whole body is
    kept on the call record either way.
    """
    detail = detail.strip()
    if len(detail) <= LLM_ERROR_DETAIL_MAX:
        return detail
    return detail[: LLM_ERROR_DETAIL_MAX - len(_ELLIPSIS)].rstrip() + _ELLIPSIS


def canonical_llm_error(category: str, provider: str | None, detail: str) -> str:
    """The canonical content for a failed LLM call.

    Shape: ``Error calling LLM (<category>[@<provider>]): <detail>``. The head
    is machine-parseable (see ``parse_llm_error``) so rendering surfaces can
    show a diagnosis + fix hint instead of the raw exception.

    The only place that shape is built. A second hand-assembled copy is how a
    bound comes to hold on some failures and not others, and the readers of
    this format cannot tell the two apart.

    Callers pass a detail they have already classified: the bound here is
    applied after the verdict is taken, so a needle deep in a 5000-character
    body still decides the category it is reported under.
    """
    head = f"{category}@{provider}" if provider else category
    return f"Error calling LLM ({head}): {bound_llm_detail(detail)}"


def llm_error_summary(category: str, provider: str | None = None) -> str:
    """One sentence per failure category, carrying no vendor text at all.

    What a reader who is not the operator is told: a chat member gets the
    category and the endpoint, and the provider's own account -- which can hold
    a masked key, an account URL or a whole prompt -- stays in the log and on
    the call record.
    """
    phrase = _LLM_ERROR_SUMMARIES.get(category, _LLM_ERROR_SUMMARY_DEFAULT)
    where = f" ({provider})" if provider else ""
    return f"{phrase}{where}. The runtime log has the provider's own account."


def format_llm_error(
    exc: BaseException,
    classification: ErrorClassification,
    provider: str | None = None,
) -> str:
    """Build the canonical content for a failed LLM call from the exception.

    ``canonical_llm_error`` with the detail read off ``exc``: duplicated
    exception-name prefixes and raw JSON error bodies come out of it first.
    """
    detail = str(exc).strip()
    names: list[str] = []
    while True:
        m = _EXC_NAME_PREFIX_RE.match(detail)
        if not m:
            break
        name = m.group(1).rsplit(".", 1)[-1]
        if name not in names:
            names.append(name)
        detail = detail[m.end() :]
    detail = _strip_json_error_body(detail).strip()
    prefix = "".join(f"{n}: " for n in names)
    detail = f"{prefix}{detail}".strip().rstrip(":-").strip() or type(exc).__name__
    return canonical_llm_error(classification.category, provider, detail)


def parse_llm_error(content: str | None) -> tuple[str, str | None, str] | None:
    """Parse content built by ``format_llm_error`` back into
    ``(category, provider, detail)``; ``None`` when the text is not one."""
    m = _LLM_ERROR_CONTENT_RE.match((content or "").strip())
    if not m:
        return None
    return m.group("category"), m.group("provider"), m.group("detail").strip()


def send_max_tokens(model: str | None, *, pinned: int | None, allow_fetch: bool = True) -> int | None:
    """Bound an explicit request by any known model limit."""
    if pinned is None:
        return None

    from raven.providers.rates import declared_max_output_tokens

    ceiling = declared_max_output_tokens(model, allow_fetch=allow_fetch)
    return max(1, min(pinned, ceiling) if ceiling is not None else pinned)


#: Request parameters a matched ``model_overrides`` entry may set without
#: changing which model, address or driver sends the request.
#:
#: Only these are proven identity-neutral. They are request-body options of
#: ``litellm.acompletion`` (temperature, top_p, n, stop, max_tokens,
#: max_completion_tokens, presence_penalty, frequency_penalty, logit_bias,
#: user, response_format, seed, tools, tool_choice, parallel_tool_calls,
#: logprobs, top_logprobs, reasoning_effort, verbosity); none is read by
#: LiteLLM's provider resolution (``get_llm_provider``) or by the base-url
#: assignment in ``completion``, and the Ollama chat transform puts them under
#: ``options`` while the request body's ``model`` is its own argument.
#:
#: Everything else is unconfirmed, including the routing keys LiteLLM also
#: takes: ``model`` (the id and, through its prefix, the driver),
#: ``custom_llm_provider`` (the driver), ``base_url``/``api_base`` (the
#: address), ``api_version``/``deployment_id``/``azure`` (Azure's address and
#: driver), ``model_list`` (the batch path), ``client``, ``mock_response``,
#: ``fallbacks``, ``headers``/``extra_headers``, a nested ``extra_body`` dict,
#: and any key not listed above.
_IDENTITY_NEUTRAL_OVERRIDE_KEYS = frozenset(
    {
        "temperature",
        "top_p",
        "n",
        "stop",
        "max_tokens",
        "max_completion_tokens",
        "presence_penalty",
        "frequency_penalty",
        "logit_bias",
        "user",
        "response_format",
        "seed",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "logprobs",
        "top_logprobs",
        "reasoning_effort",
        "verbosity",
    }
)


def winning_model_override(overrides: Any, model: str) -> "tuple[str, dict[str, Any]] | None":
    """The one entry the LiteLLM request builder applies, or ``None``.

    Both send paths resolve ``model_overrides`` the same way: every pattern
    that is a case-folded substring of the wire id is collected and the longest
    wins (``litellm_provider._apply_model_overrides``). The window read has to
    name the same winner before the request is built, so the rule lives here
    once and both the send paths and ``override_may_change_identity`` ask it.

    A non-dict entry cannot be applied by either builder and is left out, as the
    older predicate did. Ties keep dict order, which is what ``max`` does in the
    builder too.

    ``overrides`` is whatever a provider carries (``None`` allowed).
    """
    if not isinstance(overrides, dict) or not model:
        return None
    lowered = model.lower()
    matches = [
        (str(pattern), entry)
        for pattern, entry in overrides.items()
        if isinstance(entry, dict) and str(pattern).lower() in lowered
    ]
    if not matches:
        return None
    return max(matches, key=lambda item: len(item[0]))


def override_match_id(model: str, *, wire_id: str, protocol: str) -> str:
    """The id a request builder matches ``model_overrides`` against.

    The LiteLLM chat and streaming paths collect matches on the resolved wire id
    they hand ``acompletion`` (``litellm_provider._apply_model_overrides``,
    called after ``wire_model_id``). The native Responses and Messages bodies
    match the stored id they were asked for, before stripping their own prefix
    (``openai_responses_provider._build_request`` and
    ``anthropic_messages_provider._body`` both read the stored ``model``). Asking
    one rule from the transport's own ``api_protocol`` keeps the window read and
    the send path on the same string: a vendor prefix present on the stored id
    and gone from the body must not make the two disagree about whether an
    override applies.

    Both builders' ids are passed in rather than rebuilt here, so the caller
    keeps the spelling it will actually send (a gateway prefix included).
    """
    return model if protocol in ("responses", "anthropic") else wire_id


def override_may_change_identity(overrides: Any, model: str) -> bool:
    """Whether the entry a LiteLLM request applies may change what it asks.

    A window a daemon reported is a fact about one address and one model id, so
    a request may reuse it only when its driver, address and model are all still
    the ones the probe learned. The LiteLLM chat and streaming paths both apply
    exactly one matched entry -- the longest pattern (see
    ``winning_model_override``) -- so a shorter pattern that does not win is not
    part of the request and must not veto a window whose model, address and
    driver those sends leave unchanged.

    The verdict is ``True`` when the winning entry carries anything that is not
    a proven generation parameter. ``False`` means it carries only keys from
    ``_IDENTITY_NEUTRAL_OVERRIDE_KEYS`` (an empty entry included): those reach
    the request body and leave the id, the address and the driver as the
    builder set them. Anything else -- a routing key, a nested ``extra_body``,
    an unknown key forwarded into the body -- is treated as unconfirmed rather
    than reasoned about one key at a time. That is deliberate even where one
    path would overwrite the key: both LiteLLM send paths assign ``api_base``
    and ``api_key`` after the merge, but ``base_url`` and
    ``custom_llm_provider`` are not overwritten, and the cold declaration runs
    before any adapter exists. A per-key survival table would have to be
    restated for every builder; the whitelist has to be right only about the
    keys on it. The conservative direction is also the cheaper one: a wrong
    "neutral" answer sizes one daemon's turn with another model's figure, which
    is the defect this rule exists to prevent, while a wrong "changed" answer
    only costs the learned figure for that request.

    The native Responses and Messages builders merge every match in dict order
    instead, so they ask ``every_matching_override_may_change_identity``; the
    window read never reaches them, because ``window_api_base`` refuses their
    drivers before this predicate is consulted.

    ``overrides`` is whatever a provider carries (``None`` allowed); a
    non-dict entry is skipped, since the builders cannot apply it.
    """
    winner = winning_model_override(overrides, model)
    if winner is None:
        return False
    return not set(winner[1]).issubset(_IDENTITY_NEUTRAL_OVERRIDE_KEYS)


def every_matching_override_may_change_identity(overrides: Any, model: str) -> bool:
    """Whether any matching entry may change what a native request asks.

    The native Responses and Messages builders merge every matching entry in
    dict order (``body.update``), so a shorter routing entry still applies even
    when a longer neutral entry is merged after it. Their request model can
    therefore be renamed while the LiteLLM winner is neutral, which is why this
    form stays on their confirmation check. They are not the builders a daemon
    window is read for -- ``window_api_base`` refuses their drivers first -- but
    the documented row a read falls back to is keyed by the stored id, and a
    renamed request may not treat it as confirmed either.

    ``overrides`` is whatever a provider carries (``None`` allowed); a
    non-dict entry is skipped, since the builders cannot apply it.
    """
    if not isinstance(overrides, dict) or not model:
        return False
    lowered = model.lower()
    for pattern, entry in overrides.items():
        if not isinstance(entry, dict) or str(pattern).lower() not in lowered:
            continue
        if not set(entry).issubset(_IDENTITY_NEUTRAL_OVERRIDE_KEYS):
            return True
    return False


class LLMProvider(_LLMProviderPaper):
    """The base adapters subclass: the paper's interface with the machinery filled in.

    Subclasses implement ``chat`` and ``get_default_model`` (and a real
    ``chat_stream`` when the wire streams); everything the harness calls on top
    of that -- ``chat_with_retry``, ``classify_error`` -- is here once.
    """

    _SENTINEL = _LLMProviderPaper._SENTINEL

    _CHAT_RETRY_DELAYS = (1, 2, 4)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        # Every adapter and wrapper is billed where it is called, however it is
        # reached; see raven.providers.usage_record.
        super().__init_subclass__(**kwargs)
        usage_record.instrument(cls)

    @staticmethod
    def _sanitize_empty_content(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Replace empty text content that causes provider 400 errors.

        Empty content can appear when MCP tools return nothing. Most providers
        reject empty-string content or empty text blocks in list content.
        """
        result: list[dict[str, Any]] = []
        for msg in messages:
            content = msg.get("content")

            if isinstance(content, str) and not content:
                clean = dict(msg)
                clean["content"] = None if (msg.get("role") == "assistant" and msg.get("tool_calls")) else "(empty)"
                result.append(clean)
                continue

            if isinstance(content, list):
                filtered = [
                    item
                    for item in content
                    if not (
                        isinstance(item, dict)
                        and item.get("type") in ("text", "input_text", "output_text")
                        and not item.get("text")
                    )
                ]
                if len(filtered) != len(content):
                    clean = dict(msg)
                    if filtered:
                        clean["content"] = filtered
                    elif msg.get("role") == "assistant" and msg.get("tool_calls"):
                        clean["content"] = None
                    else:
                        clean["content"] = "(empty)"
                    result.append(clean)
                    continue

            if isinstance(content, dict):
                clean = dict(msg)
                clean["content"] = [content]
                result.append(clean)
                continue

            result.append(msg)
        return result

    @staticmethod
    def _sanitize_request_messages(
        messages: list[dict[str, Any]],
        allowed_keys: frozenset[str],
    ) -> list[dict[str, Any]]:
        """Keep only provider-safe message keys and normalize assistant content."""
        sanitized = []
        for msg in messages:
            clean = {k: v for k, v in msg.items() if k in allowed_keys}
            if clean.get("role") == "assistant" and "content" not in clean:
                clean["content"] = None
            sanitized.append(clean)
        return sanitized

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: object = _SENTINEL,
        temperature: object = _SENTINEL,
        reasoning_effort: object = _SENTINEL,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> AsyncIterator[ChatDelta]:
        """Non-streaming fallback: emit the full ``chat()`` response as a single
        terminal delta.

        The TUI agent loop drives turns via ``chat_stream``; providers without a
        real streaming implementation (custom-bespoke / azure / codex) would
        otherwise ``AttributeError`` there. This default makes any provider that
        implements ``chat`` usable in the streaming path — without token-level
        streaming. ``LiteLLMProvider`` overrides this with true streaming.

        Generation defaults resolve from ``self.generation`` the same way
        ``chat_with_retry`` does: literal defaults here would shadow the user's
        configuration, since the agent loop calls this with messages/tools/model
        only.

        ``generation`` is read defensively -- a subclass that never runs this
        ``__init__`` (thin adapters, test doubles) reaches this method with the
        attribute missing, and a crash there would be worse than the settings
        it is meant to restore.
        """
        gen = getattr(self, "generation", None) or GenerationSettings()
        if max_tokens is self._SENTINEL:
            max_tokens = gen.max_tokens
        if temperature is self._SENTINEL:
            temperature = gen.temperature
        if reasoning_effort is self._SENTINEL:
            reasoning_effort = gen.reasoning_effort
        # The stream records this call from the delta built below; owned here so
        # the ``chat`` it rides on is not recorded as a second one.
        with usage_record.recorded_by_caller():
            response = await self.chat(
                messages=messages,
                tools=tools,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                reasoning_effort=reasoning_effort,
                tool_choice=tool_choice,
            )
        tool_call_delta: dict[str, Any] | None = None
        if response.tool_calls:
            tool_call_delta = {
                "tool_calls": [
                    {
                        "index": i,
                        "id": tc.id,
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                    for i, tc in enumerate(response.tool_calls)
                ]
            }
        yield ChatDelta(
            content=response.content,
            tool_call_delta=tool_call_delta,
            usage=response.usage or None,
            reasoning_content=response.reasoning_content,
            finish_reason=response.finish_reason,
            error_classification=response.error_classification,
            call_record=response.call_record,
            max_tokens=response.max_tokens,
        )

    @staticmethod
    def _extract_status_code(exc: BaseException | None) -> int | None:
        """Walk the exception's cause/context chain for an HTTP status code."""
        seen: set[int] = set()
        cur: BaseException | None = exc
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            for attr in ("status_code", "http_status", "code"):
                val = getattr(cur, attr, None)
                if isinstance(val, int) and 100 <= val < 600:
                    return val
            cur = cur.__cause__ or cur.__context__
        return None

    @staticmethod
    def _error_type_names(exc: BaseException | None) -> set[str]:
        """Lowercased class names across the exception's MRO + cause chain.

        Lets us recognize provider exception types (RateLimitError,
        ContextWindowExceededError, ...) without importing any provider SDK.
        """
        names: set[str] = set()
        seen: set[int] = set()
        cur: BaseException | None = exc
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            for klass in type(cur).__mro__:
                names.add(klass.__name__.lower())
            cur = cur.__cause__ or cur.__context__
        return names

    @classmethod
    def classify_error(
        cls,
        exc: BaseException | None = None,
        content: str | None = None,
    ) -> ErrorClassification:
        """Classify a failed call by exception type + HTTP status + message.

        Precise when given the live exception (status code + class names);
        degrades to substring matching when the provider already swallowed it
        into ``content`` -- which is why every verdict, including
        ``refuses_prompt_cache`` and ``refuses_forced_tool_choice``, is decided
        here rather than downstream.
        """
        from raven.providers import forced_tool_choice, prompt_cache

        verdict = cls._classify(exc, content)
        error = exc if exc is not None else (content or "")
        if prompt_cache.is_rejection(error):
            verdict = replace(verdict, refuses_prompt_cache=True)
        if forced_tool_choice.is_rejection(error, cls._extract_status_code(exc)):
            verdict = replace(verdict, refuses_forced_tool_choice=True)
        return verdict

    @classmethod
    def _classify(
        cls,
        exc: BaseException | None = None,
        content: str | None = None,
    ) -> ErrorClassification:
        """The bucket this failure falls in. Order matters: context-overflow and
        rate-limit are checked before the generic 400/server buckets."""
        status = cls._extract_status_code(exc)
        names = cls._error_type_names(exc)
        msg = (content if content is not None else str(exc) if exc is not None else "").lower()

        def has(*needles: str) -> bool:
            return any(n in msg for n in needles)

        # Our own first-byte bound, first because it is the one failure here we
        # raised ourselves and can name exactly. It is a TimeoutError subclass,
        # so without this branch it would still land on the network bucket with
        # the same retryable/fallback verdict -- what the branch adds is a
        # category the record can say out loud, distinguishing "never started"
        # from a mid-answer stall or a dropped connection.
        if isinstance(exc, FirstByteTimeoutError):
            return ErrorClassification("first_byte_timeout", retryable=True, should_fallback=True)
        # The mid-stream sibling, for the same reason and one more: its message
        # carries the configured idle budget, and a budget of 429 or 500 would
        # otherwise read as a rate limit or a server error in the substring
        # branches below. Named here, no substring ever sees it.
        if isinstance(exc, StreamIdleTimeoutError):
            return ErrorClassification("stream_idle_timeout", retryable=True, should_fallback=True)
        if isinstance(exc, CallTimeoutError) or "calltimeouterror" in names:
            # The class name is the backward-compatible reading: a host that
            # predates the call-timeout relay kind sends an opaque carrier whose
            # MRO still spells it. A current host's payload rebuilds the real
            # class above, so this clause is only ever the older wire.
            return ErrorClassification("network", retryable=True, should_fallback=True)

        # Context-window overflow → compress and retry, NOT fallback (a smaller
        # window won't help; the same model after compaction will). Detected by
        # class name first — a bare 400 otherwise looks like invalid_request.
        if "contextwindowexceedederror" in names or has(
            "context length",
            "context window",
            "maximum context",
            "too many tokens",
            "reduce the length",
        ):
            return ErrorClassification("context_overflow", should_compress=True)

        # An image the upstream will not take for its size. Deterministic: neither a
        # retry nor another placement changes the bytes, so the only recovery is to
        # take the picture out. Before the rate-limit and server buckets because the
        # gateway wraps it as a generic APIError that otherwise reads as `unknown`,
        # which is retryable -- and eight waits over half an hour on a refusal that
        # will never lift is the failure the retry ladder was built to avoid.
        if has(
            "image content cannot exceed",
            "image exceeds the maximum",
            "image too large",
            "image size exceeds",
        ):
            return ErrorClassification("image_too_large", strip_images=True)

        # Rate limit → wait and retry; a different provider may not be throttled.
        if (
            status == 429
            or "ratelimiterror" in names
            or has(
                "rate limit",
                "429",
                "too many requests",
            )
        ):
            return ErrorClassification("rate_limit", retryable=True, should_fallback=True)

        # A call that never reached the endpoint is a network problem, not an
        # upstream 5xx -- litellm stamps its default 500 on connect failures,
        # so the unambiguous connect indicators outrank the status check.
        if {"apiconnectionerror", "connecterror", "clientconnectorerror"} & names or has(
            "cannot connect",
            "connection refused",
            "connection error",
            "failed to connect",
        ):
            return ErrorClassification("network", retryable=True, should_fallback=True)

        # A stream wrapper's cut, not an upstream 5xx. ``MidStreamFallbackError``
        # is 503-shaped, but one raised before the first chunk delivered nothing:
        # it is the transport cut the empty stream's own verdict names network.
        # Read before the server bucket, which would otherwise report the status;
        # the earlier and later buckets keep the causes they name (a 429 or a
        # billing 402 wrapped in this type is still that cause).
        if (
            "midstreamfallbackerror" in names
            and getattr(exc, "is_pre_first_chunk", False)
            and status in (500, 502, 503, 504)
        ):
            return ErrorClassification("network", retryable=True, should_fallback=True)

        # Transient server / capacity → retry + fallback.
        if (
            status in (500, 502, 503, 504)
            or {"internalservererror", "serviceunavailableerror", "badgatewayerror"} & names
            or has(
                "overloaded",
                "server error",
                "service unavailable",
                "temporarily unavailable",
                "500",
                "502",
                "503",
                "504",
            )
        ):
            return ErrorClassification("server", retryable=True, should_fallback=True)

        # Timeout / connection → retry + fallback. isinstance covers the builtin
        # TimeoutError raised by asyncio.wait_for (its class name "timeouterror"
        # and empty str() match neither the name set nor the substrings below);
        # the two bounds raven raises itself are named above before any
        # substring runs, because their messages carry numbers.
        if (
            isinstance(exc, TimeoutError)
            or {"timeout", "apitimeouterror"} & names
            or has(
                "timeout",
                "timed out",
                "connection",
            )
        ):
            return ErrorClassification("network", retryable=True, should_fallback=True)

        # Auth / permission → fatal config; retry & fallback won't fix it.
        if (
            status in (401, 403)
            or {"authenticationerror", "permissiondeniederror"} & names
            or has(
                "unauthorized",
                "invalid api key",
                "permission denied",
            )
        ):
            return ErrorClassification("auth")

        # Billing / quota → same model can't recover, a different provider might.
        if status == 402 or has(
            "billing",
            "quota",
            "insufficient",
            "credit",
            "payment",
            "exceeded your current",
        ):
            return ErrorClassification("billing", should_fallback=True)

        # Model unavailable / not found → no point retrying it; try another model.
        # No bare "404" substring here: it also matched the 404 inside "retry
        # after 1404ms", a request id, and a character offset -- each one
        # burning a fallback model and cooling a healthy endpoint for an error
        # no swap can fix. A provider that renders its non-200 body into a
        # plain string before it reaches this method (azure's path) attaches
        # the classification at the source instead, where the real status
        # code is still available -- see ``AzureOpenAIProvider.chat``.
        if (
            status == 404
            or "notfounderror" in names
            or has(
                "model not found",
                "does not exist",
                "no endpoints",
                "not available",
                "unavailable",
            )
        ):
            return ErrorClassification("model_unavailable", should_fallback=True)

        # An image inside a role="tool" message the endpoint won't take → resend
        # with the picture moved to a following user message. Must precede the
        # generic 400 bucket below, which is fatal.
        #
        # The first clause is that bucket's condition plus ``badrequesterror`` in
        # the *message*: once a provider has swallowed the exception into content
        # there is no status code or class name left to read, and LiteLLM's
        # swallowed form reads "litellm.BadRequestError: ...". That is the
        # substring degradation this method's docstring describes, and it is why
        # this branch recognises a 400 the bucket below would call unknown.
        if (
            status == 400 or "badrequesterror" in names or has("badrequesterror", "invalid request", "invalid_request")
        ) and has(*_TOOL_IMAGE_REJECTION_PATTERNS):
            return ErrorClassification("tool_image_unsupported", should_drop_tool_images=True)

        # A model with no eyes: the request carried a picture and the endpoint takes
        # none. Deterministic, like image_too_large -- another message does not help
        # and neither does waiting -- so the pictures come out and the same ask goes
        # again. Measured on a vLLM endpoint serving a text-only model: "At most 0
        # image(s) may be provided in one prompt", wrapped as the 400 the bucket
        # below would have called fatal, and it ended the turn.
        if has(
            "image(s) may be provided",
            "does not support image",
            "image input is not supported",
            "images are not supported",
            "does not support vision",
        ):
            return ErrorClassification("images_unsupported", strip_images=True)

        # Generic bad request (non-context 400) → fatal; no model swap helps.
        if status == 400 or "badrequesterror" in names or has("invalid request", "invalid_request"):
            return ErrorClassification("invalid_request")

        # A gateway saying only that the host behind it failed, and nothing above
        # recognising the failure. Last rather than in the server bucket, because
        # this is the *outer* wrapper OpenRouter puts on anything an upstream host
        # returns: the same phrase heads a permanent 400 whose real cause is buried
        # in `metadata.raw` (see the tool-image branch above, which reads that inner
        # text), so every branch that can name a cause has to be given the message
        # first. What is left here is a gateway failure with no cause stated, and
        # `unknown` made that fatal: one measured run died on it at iteration 72
        # after 82 minutes and 15.5M input tokens, while three earlier upstream
        # failures in the same run were retried and recovered on the first attempt
        # because they had arrived worded as "service unavailable".
        if has("provider returned error"):
            return ErrorClassification("server", retryable=True, should_fallback=True)

        # A response body that is not JSON at all. The gateway served an error page,
        # a truncated stream or a throttle notice where a completion was expected, and
        # the client's parser is what failed -- so the message names a character offset
        # rather than a cause. Transient by construction: the same request a moment
        # later gets a real body. Named as its own category because the ladder that
        # recovers it should be visible in telemetry rather than hidden under `unknown`.
        if has(
            "unable to get json response",
            "expecting value: line",
            "jsondecodeerror",
        ):
            return ErrorClassification("unparsable_response", retryable=True, should_fallback=True)

        # Nothing above named it, and `unknown` used to be fatal. Two measured runs
        # died that way -- one at iteration 72 after 82 minutes and 15.5M input tokens,
        # one at iteration 104 after 62 minutes and 23.8M -- each on a wording no branch
        # recognised, and each time the fix was to add the phrase. The third wording was
        # always going to arrive, so the default is what changed: the ladder costs seven
        # seconds and three calls when the failure really is permanent, against an hour
        # of work when a transient one is called fatal. No fallback, because a cause
        # nobody could name is not evidence that another model would do better.
        return ErrorClassification("unknown", retryable=True)

    @staticmethod
    def _jittered(delay: float) -> float:
        """Apply +/-10% jitter to a backoff delay to avoid synchronized retries."""
        if delay <= 0:
            return 0.0
        return delay * random.uniform(0.9, 1.1)

    async def _chat_attempt_with_retry(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        model: str | None,
        max_tokens: object,
        temperature: object,
        reasoning_effort: object,
        tool_choice: str | dict[str, Any] | None,
    ) -> LLMResponse:
        """Run a single model through the retry ladder, classifying each failure.

        ``len(_CHAT_RETRY_DELAYS)`` sleeping attempts + 1 final no-sleep attempt.
        Retries only ``retryable`` errors (with jittered backoff); a
        non-retryable error returns immediately. The returned error response
        always carries an ``error_classification`` so the caller (model-chain
        fallback) can decide without re-classifying.
        """
        from raven.providers import forced_tool_choice, prompt_cache

        total_attempts = len(self._CHAT_RETRY_DELAYS) + 1
        last_response: LLMResponse | None = None
        dropped_cache_control = False
        relaxed_tool_choice = False
        for attempt in range(1, total_attempts + 1):
            exc: Exception | None = None
            try:
                response = await self.chat(
                    messages=messages,
                    tools=tools,
                    model=model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    reasoning_effort=reasoning_effort,
                    tool_choice=tool_choice,
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                exc = e
                # The status and body, taken while the exception is alive: a
                # provider whose ``chat`` raises rather than returning an error
                # response has nowhere else to have kept them, and by the line
                # below the failure is a rendered sentence.
                response = LLMResponse(
                    content=None,
                    finish_reason="error",
                    call_record=call_record.from_exception(e, status=self._extract_status_code(e)),
                )

            if response.finish_reason != "error":
                return response

            # Prefer a provider-attached classification (it had the live
            # exception); else classify the exception we caught, else the string.
            classification = response.error_classification or self.classify_error(exc, response.content or None)
            response.error_classification = classification
            if exc is not None and not response.content:
                response.content = format_llm_error(exc, classification, provider=getattr(self, "provider_name", None))
            last_response = response

            # The adapter relaxed the choice itself and the call still failed:
            # whatever this ladder sends next starts from where the adapter
            # ended, not from the forced choice it would be refused on again.
            # Before every recovery below, since each of them resends.
            if classification.relaxed_forced_tool_choice and forced_tool_choice.is_forcing(tool_choice):
                relaxed_tool_choice = True
                tool_choice = "auto"

            # Why an upstream can refuse this at all: see
            # ``providers.prompt_cache.suppress``. Learned from the refusal, once
            # per model. The marks already in the payload were placed upstream by
            # a token strategy, so they are taken off here; suppressing stops the
            # provider adding its own back on the way out.
            # Read off the verdict rather than re-derived here: by this point a
            # provider may have turned the exception into a string.
            if not dropped_cache_control and attempt < total_attempts and classification.refuses_prompt_cache:
                dropped_cache_control = True
                prompt_cache.suppress(model or getattr(self, "default_model", "") or "")
                messages, tools = prompt_cache.strip(messages, tools)
                continue

            # A refused forced choice is answered by offering the tool instead:
            # see ``providers.forced_tool_choice``. Once per call and never
            # remembered, so a 400 that named the field for another reason
            # costs this one resend and changes nothing for the next call.
            # Not for a failure that has a recovery of its own: a gateway can
            # echo the request into an overflow or an image refusal, and the
            # resend would be the same oversized request.
            if (
                not relaxed_tool_choice
                and attempt < total_attempts
                and classification.refuses_forced_tool_choice
                and not (
                    classification.should_compress
                    or classification.strip_images
                    or classification.should_drop_tool_images
                )
                and forced_tool_choice.is_forcing(tool_choice)
            ):
                relaxed_tool_choice = True
                tool_choice = "auto"
                logger.info("{} refused a forced tool choice; retrying with tool_choice=auto", model)
                continue

            if not classification.retryable or attempt == total_attempts:
                return response

            delay = self._jittered(self._CHAT_RETRY_DELAYS[attempt - 1])
            logger.warning(
                "LLM error [{}] (attempt {}/{}) model={}, retrying in {:.1f}s: {}",
                classification.category,
                attempt,
                total_attempts,
                model,
                delay,
                (response.content or "")[:120],
            )
            await asyncio.sleep(delay)

        return last_response  # type: ignore[return-value]  # loop always returns on the last attempt

    def reasoning_destination(self, model: str | None = None) -> "LLMProvider | None":
        """The concrete adapter whose wire carries this request's reasoning."""
        return self

    def request_generation(
        self,
        *,
        model: str | None = None,
        max_tokens: object = _SENTINEL,
        temperature: object = _SENTINEL,
        reasoning_effort: object = _SENTINEL,
    ) -> dict[str, Any]:
        """What a call asks the model for, resolved the way the request resolves it.

        Parameters only, never credentials: the api key, the authorization header
        and the base URL are not among the fields, and the provider fence is read
        one key deep rather than copied whole, so nothing else an operator put in
        ``extra_body`` can ride into a trace.
        """
        gen = getattr(self, "generation", None)
        if max_tokens is self._SENTINEL:
            max_tokens = getattr(gen, "max_tokens", None)
        if temperature is self._SENTINEL:
            temperature = getattr(gen, "temperature", None)
        if reasoning_effort is self._SENTINEL:
            reasoning_effort = getattr(gen, "reasoning_effort", None)
        wire_id = self.wire_model_id(model or getattr(self, "default_model", "") or "")
        sent = send_max_tokens(wire_id, pinned=max_tokens if isinstance(max_tokens, int) else None, allow_fetch=False)
        record: dict[str, Any] = {
            "max_tokens": sent,
            "output_ceiling": sent,
            "temperature": temperature if isinstance(temperature, (int, float)) else None,
            "reasoning_effort": reasoning_effort if isinstance(reasoning_effort, str) and reasoning_effort else None,
        }
        if fence := self._provider_fence(model):
            record["provider_fence"] = fence
        return record

    def reasoning_wire_keys(self, model: str | None, reasoning_effort: str | None) -> dict[str, Any]:
        """The reasoning keys a request for this effort would carry.

        Asked when a caller needs to know whether two efforts are the *same
        request*, which is not answerable from the labels: the step-down that
        asks a thinking-only reply again at a lower effort only pays for itself
        if the request it sends differs, and on a wire that collapses two rungs
        onto one value the lower rung is the first failure again at full price.

        Here the effort travels as the label the caller named, so the label is
        the shape and every rung is its own request. An adapter that translates
        the label before sending it overrides this -- ``anthropic_messages``
        does, and is the wire the collapse was measured on.
        """
        return {"reasoning_effort": reasoning_effort} if reasoning_effort else {}

    def window_api_base(self, model: str) -> str | None:
        """The base this adapter's request carries, if the Ollama driver sends it.

        The window memo holds what the Ollama driver's probe answered at one
        address and under one model id, so a base may answer a window read only
        when this adapter sends through that driver and sends that same id.
        ``_gateway`` is the spec the request path built this adapter's wire id
        from, and ``api_protocol`` is its transport: another local deployment
        or a gateway rewrites the id's prefix, and the native Responses and
        Messages clients are their own drivers, so each answers ``None`` here --
        as does an adapter with no declared transport -- and the id-keyed window
        stays rather than take another instance's figure (see
        ``providers.endpoints.wire_address_identity``).

        The id half is ``model_overrides``: the entry this builder applies can
        replace the routed ``model``, add ``custom_llm_provider``, move
        ``base_url``/``api_base`` or carry anything else that is not a proven
        generation parameter, so the request could ask another model, another
        address or another driver while the memo holds this one's figure. The
        LiteLLM builder applies exactly one entry -- the longest match -- so a
        shorter pattern it does not apply does not move the request; the
        predicate reads that winner (see ``override_may_change_identity``). A
        winning entry that is not fully neutral answers ``None`` and the trusted
        id-keyed tiers size the turn. The id asked is the wire id, because that
        is what the LiteLLM builder matches against -- and it is the only
        builder this read can reach, the native ones being refused by the driver
        test above.
        """
        from raven.providers.endpoints import wire_address_identity

        base = getattr(self, "api_base", None)
        if not isinstance(base, str) or not base.strip():
            return None
        wire = str(getattr(self, "api_protocol", "") or "")
        gateway = getattr(self, "_gateway", None)
        if wire_address_identity(base, gateway, wire) is None:
            return None
        overrides = getattr(self, "model_overrides", None)
        if override_may_change_identity(overrides, self.wire_model_id(model)):
            return None
        return base

    def override_match_model(self, model: str) -> str:
        """The id this adapter's request builder matches overrides against.

        See ``override_match_id``: the transport's own ``api_protocol`` decides
        whether the builder reads the wire id or the stored id. Every adapter
        answers from that one rule, so the window read cannot pick a different
        spelling than the path that sends the request.
        """
        return override_match_id(
            model,
            wire_id=self.wire_model_id(model),
            protocol=str(getattr(self, "api_protocol", "") or "chat"),
        )

    def window_identity_confirmed(self, model: str) -> bool:
        """Whether this request's id, address and driver are the ones it states.

        A daemon's reported window and a row filed under the stored id are facts
        about one model and one address, so a read may reuse them only when the
        effective overrides leave the request asking the same thing. The default
        is the conservative rule -- every matching entry can apply -- which is
        what the native ``body.update`` builders need. The LiteLLM shape
        overrides it with the single longest match its two send paths apply.
        """
        return not every_matching_override_may_change_identity(
            getattr(self, "model_overrides", None), self.override_match_model(model)
        )

    def window_route(self, model: str) -> "tuple[tuple[str, Any | None] | None, str | None]":
        """The route and address this request takes, or no settled route.

        Composed by the paper from ``wire_route`` and ``window_api_base``, with
        one gate in front: when a matched override may replace the id, the
        address or the driver, the stored id is not the request's id and no
        route read from it may be retained. ``(None, None)`` is that answer --
        the caller sizes the operation from the id-keyed tiers provisionally and
        asks again next time (see ``rates.resolve_binding_context_window``).
        """
        if not self.window_identity_confirmed(model):
            return None, None
        return super().window_route(model)

    def _provider_fence(self, model: str | None) -> Any:
        """The backend pin a request will carry, from the two places a config puts it.

        ``extra_body["provider"]`` is where the gateway adapter keeps it and
        ``model_overrides`` is where a per-model row does, at either depth; the
        last matching pattern wins, as in the adapters that merge them. A pin a
        provider *spec* contributes is not read here -- what a config declares is
        what a reader is trying to check.
        """
        fence = (getattr(self, "extra_body", None) or {}).get("provider")
        name = (model or getattr(self, "default_model", "") or "").lower()
        for pattern, overrides in (getattr(self, "model_overrides", None) or {}).items():
            if isinstance(overrides, dict) and str(pattern).lower() in name:
                found = overrides.get("provider") or (overrides.get("extra_body") or {}).get("provider")
                if found:
                    fence = found
        return fence

    @trace.instrument("llm.call", extract=semconv.llm_call)
    async def chat_with_retry(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: object = _SENTINEL,
        temperature: object = _SENTINEL,
        reasoning_effort: object = _SENTINEL,
        tool_choice: str | dict[str, Any] | None = None,
        fallback_models: list[str] | None = None,
    ) -> LLMResponse:
        """Call chat() with retry on transient failures, then fall back models.

        Each model in ``[model, *fallback_models]`` is run through the full
        retry ladder. When a model is exhausted with a fallback-worthy error
        (``error_classification.should_fallback``) and another model remains,
        the next model is tried; otherwise the error surfaces to the caller.
        With ``fallback_models`` empty a single model runs the ladder.

        Parameters default to ``self.generation`` when not explicitly passed, so
        callers need not thread temperature / max_tokens / reasoning_effort
        through every layer.
        """
        if max_tokens is self._SENTINEL:
            max_tokens = self.generation.max_tokens
        if temperature is self._SENTINEL:
            temperature = self.generation.temperature
        if reasoning_effort is self._SENTINEL:
            reasoning_effort = self.generation.reasoning_effort

        from raven.providers import effort_levels, prompt_cache

        model_chain = [model, *(fallback_models or [])]
        response: LLMResponse | None = None
        for idx, current_model in enumerate(model_chain):
            # A fallback hop that this instance's credentials/wire cannot serve
            # (e.g. a direct provider whose fallback model resolves to another
            # vendor) is skipped rather than sent -- the wrong key on the wrong
            # wire either 400s outright or, worse, silently answers under a
            # same-named model from the wrong vendor. Never skips the primary
            # model: idx 0 is what the caller asked for.
            if idx and not self.can_serve(current_model or ""):
                logger.warning(
                    "Skipping fallback model={} - this provider instance cannot serve it (wrong vendor)",
                    current_model,
                )
                continue

            # The breakpoints in this payload were placed for whoever was asked
            # first. A fallback is a different model, often a different vendor,
            # and the field it does not read is billed rather than refused --
            # sending Anthropic's markers on to Gemini is what doubled a prompt.
            if idx and not prompt_cache.accepts_cache_control(current_model or ""):
                messages, tools = prompt_cache.strip(messages, tools)
            wire_id = self.wire_model_id(current_model or getattr(self, "default_model", "") or "")
            sent = send_max_tokens(wire_id, pinned=max_tokens if isinstance(max_tokens, int) else None)
            hop_effort = reasoning_effort
            if idx and isinstance(reasoning_effort, str) and reasoning_effort:
                # A fallback is another model, often another vendor; the
                # primary's word is not evidence about what this hop accepts.
                # Re-clamp it here, or a recovery call fails on the very word
                # the fallback was chosen to get away from.
                hop_effort = effort_levels.downgrade(
                    reasoning_effort,
                    effort_levels.levels_for(
                        current_model or "",
                        provider=getattr(self, "provider_name", "") or "",
                    ),
                )
                if hop_effort != reasoning_effort:
                    logger.debug(
                        "fallback model={} does not declare reasoning_effort={}; sending {}",
                        current_model,
                        reasoning_effort,
                        hop_effort or "none",
                    )
            response = await self._chat_attempt_with_retry(
                messages=messages,
                tools=tools,
                model=current_model,
                max_tokens=sent,
                temperature=temperature,
                reasoning_effort=hop_effort,
                tool_choice=tool_choice,
            )
            if response.finish_reason != "error":
                # Judged here, not by the caller: this runs inside the
                # ``llm.call`` span, and ``trace.instrument`` extracts its
                # attributes in a ``finally`` that closes the span before the
                # caller sees the result -- a verdict reached afterwards is
                # recorded as ``False`` every time.
                from raven.providers.truncation import flag_truncation

                response.max_tokens, response.truncated = flag_truncation(
                    sent=response.max_tokens if response.max_tokens is not None else sent,
                    finish_reason=response.finish_reason,
                    usage=response.usage,
                    tool_calls=response.tool_calls,
                    truncation_reason=response.truncation_reason,
                )
                return response

            classification = response.error_classification or self.classify_error(content=response.content)
            has_next = idx + 1 < len(model_chain)
            if has_next and classification.should_fallback:
                next_model = model_chain[idx + 1]
                logger.warning(
                    "LLM call failed on model={} [{}], falling back to {}: {}",
                    current_model,
                    classification.category,
                    next_model,
                    (response.content or "")[:120],
                )
                continue
            return response

        assert response is not None  # noqa: S101 - the chain is never empty, so the loop above always ran
        return response


# The base defines two of the three entry points itself; __init_subclass__ only
# sees subclasses, so it is instrumented here.
usage_record.instrument(LLMProvider)

__all__ = [
    "ErrorClassification",
    "GenerationSettings",
    "LLMProvider",
    "LLMResponse",
    "ProviderHTTPError",
    "RunMeta",
    "ChatDelta",
    "ToolCallRequest",
    "TruncationInfo",
    "LLM_ERROR_DETAIL_MAX",
    "bound_llm_detail",
    "canonical_llm_error",
    "format_llm_error",
    "llm_error_summary",
    "parse_llm_error",
    "send_max_tokens",
]
