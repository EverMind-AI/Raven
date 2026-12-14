"""The provider paper: response shapes and the interface the harness calls.

A provider hands the loop an :class:`LLMResponse` (or :class:`ChatDelta`
stream) and answers a few capability questions; a failed call is described by
an :class:`ErrorClassification`. The machinery that produces those -- retry,
sanitizing, error classification, tracing, the error-string helpers -- lives
in :mod:`raven.providers.base`, which every adapter subclasses. A paper
describes; it does not do.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

INTERRUPTED_TOOL_RESULT = "[interrupted] this call never returned"


@dataclass(frozen=True)
class ErrorClassification:
    """Structured verdict on a failed LLM call — replaces substring guessing.

    Drives the recovery strategy:
      - ``retryable``       → retry the same model after backoff
      - ``should_fallback`` → a different model/provider might succeed
      - ``should_compress`` → context-window overflow; shrink then retry
      - ``should_drop_tool_images`` → the endpoint refuses an image inside a
        tool result; move it to a user message then retry
      - ``strip_images``     → the endpoint refuses an image for its size; take
        the picture out then retry
    ``category`` is for logging/telemetry only.
    """

    category: str
    retryable: bool = False
    should_fallback: bool = False
    should_compress: bool = False
    should_drop_tool_images: bool = False
    #: The upstream refused an image for its size, not its placement. Moving it to
    #: another message keeps the bytes and the refusal; the recovery is to take the
    #: picture out and ask again, and not to wait -- the same request a minute later
    #: is refused the same way. Measured twice on OpenRouter after a two-page render
    #: went to the model as pictures: "Downloaded image content cannot exceed 30MB".
    strip_images: bool = False
    #: The upstream refused the prompt-cache breakpoints specifically. Decided
    #: here for the same reason the rest of this verdict is: a provider that
    #: swallows the exception into a string loses the response body with it, and
    #: whether ``str()`` carried that body is a property of the client that
    #: raised it. Deciding while the exception is alive makes it one answer.
    refuses_prompt_cache: bool = False
    #: The upstream refused being told it must call a tool. Decided here for the
    #: same reason: a gateway keeps its upstream's words in the response body,
    #: and the rendered sentence that outlives the exception drops them.
    refuses_forced_tool_choice: bool = False
    #: The adapter already offered the tool under ``auto`` inside this call and
    #: the call failed anyway. A later attempt that forced again would be
    #: refused again before it could reach whatever failed this one.
    relaxed_forced_tool_choice: bool = False


#: Reasoning efforts this repo sends, strongest first: the set the Anthropic
#: transport maps a thinking budget for and OpenRouter takes in its reasoning
#: object. Codex refuses ``minimal`` (HTTP 400), so no recovery asks for it.
REASONING_EFFORT_LADDER: tuple[str, ...] = ("max", "xhigh", "high", "medium", "low", "minimal")


class ProviderHTTPError(RuntimeError):
    """Carries a real HTTP status past the point where a provider renders its
    non-200 response into a string.

    ``classify_error`` reads a status code off a live exception; a provider
    that speaks HTTP directly (azure, codex) has one on the response but loses
    it the moment the error becomes ``str`` content -- raising or classifying
    through this keeps the status attached, instead of regex-guessing it back
    out of the rendered text.
    """

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class TruncationInfo:
    """Where the output stopped, on a call that never finished arriving."""

    at_tokens: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class CallRecord:
    """What the transport did on one model call, kept so a failure can be read back.

    Everything here was already at the provider boundary and was thrown away
    before the tracing extractor ran, which is how a measured incident became
    undiagnosable: five calls of about 16.8 MB each came back HTTP 200 with
    empty content, ``finish_reason: "stop"`` and usage all zeros, and the
    recorded ``llm.output`` held no status, no serving provider and no body --
    so "the gateway rejected the payload" and "one backend in the fallback
    order misbehaved" could not be told apart after the fact.

    A paper describes: the fields are already bounded and scrubbed when they get
    here. :mod:`raven.providers.call_record` is the only production constructor
    and owns the caps, the header allow list and the credential scrub.

    ``body`` is the response as the client library parsed it, and is filled only
    when the response is not usable (no content and no tool call, or an error) --
    a usable answer is already in ``content`` and copying it here would double
    every record. Request-side facts (the messages+tools payload size, not the
    provider-final body, and how many pictures rode along) are not here: they are
    derived from the messages by ``observability.semconv`` on the ``llm.input``
    side, where the messages are.
    """

    http_status: int | None = None
    #: The backend that actually served the call, when the response names one
    #: (OpenRouter puts ``provider`` in the body). Distinct from ``llm.provider``,
    #: which is the gateway raven addressed.
    served_by: str | None = None
    #: The model id the response came back stamped with, which a gateway is free
    #: to change from the one asked for.
    served_model: str | None = None
    #: The upstream's own id for this generation -- what a gateway's support desk
    #: asks for, and the only handle on a call that left no other trace.
    response_id: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body: str | None = None
    #: The body hit the cap and what is stored is its head.
    body_truncated: bool = False


@dataclass(frozen=True)
class RunMeta:
    """What happened around a call, as opposed to what the call asks for.

    Kept apart from ``arguments`` because the two travel differently: anything
    inside that dict is serialized into the assistant message by
    ``providers.tool_calls.openai_tool_call``, and the loop does that before the registry sees
    the call -- so a flag stored there is already fixed into the conversation
    history by the time anyone strips it, and the model reads back a field it
    never wrote.

    An empty instance means "nothing worth noting", which is the normal turn.

    The two fields sit at different layers on purpose. ``arguments_repaired``
    is an observation the provider can make -- this call's JSON had to be
    repaired to parse. ``truncation`` is the loop's conclusion drawn from it
    plus the response-level signals. Keeping the observation separate is what
    lets a single decision point serve both response paths: the streaming one
    assembles its tool calls in the loop, where a provider has nothing to
    attach a conclusion to.

    No ``__bool__``: it would have to pick one field to mean "non-empty", and
    every later field would silently fall outside it.
    """

    truncation: TruncationInfo | None = None
    arguments_repaired: bool = False
    #: This call was the last one of its turn. Only ever set alongside
    #: ``arguments_repaired``, because that is the only place it means
    #: anything: generation is sequential, so nothing arrives after a cut, and
    #: a repair with no calls after it is the shape a cut leaves. Recorded as
    #: the position it is rather than as a verdict -- whether the turn ran out
    #: of room is a reading of these two facts, and it belongs in the sentence
    #: the model reads, not in the record.
    last_of_turn: bool = False


@dataclass
class ToolCallRequest:
    """A tool call request from the LLM."""

    id: str
    name: str
    arguments: dict[str, Any]
    provider_specific_fields: dict[str, Any] | None = None
    function_provider_specific_fields: dict[str, Any] | None = None
    run_meta: RunMeta | None = None


@dataclass
class LLMResponse:
    """Response from an LLM provider."""

    content: str | None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict[str, Any] = field(default_factory=dict)
    reasoning_content: str | None = None  # Kimi, DeepSeek-R1 etc.
    # Thought blocks the next request replays: Anthropic's signed blocks, or a
    # Responses destination's reasoning items.
    thinking_blocks: list[dict] | None = None
    # Set when finish_reason == "error". Providers that have the live exception
    # attach a precise classification here; otherwise the retry layer fills it
    # in from the error string.
    error_classification: "ErrorClassification | None" = None
    # Generation stopped at the output ceiling rather than because the model
    # was done. Distinct from finish_reason: upstream does not always say so
    # (some backends report "stop" on a truncated response), and a tool call
    # whose arguments were cut mid-JSON is truncated no matter what the
    # backend claims.
    truncated: bool = False
    truncation_reason: str | None = None
    # The output limit carried by the request, including when it was refused.
    max_tokens: int | None = None
    # How long this call spent thinking: the first reasoning delta to the first
    # non-reasoning output. Only a streamed call can know it -- a single-shot
    # chat() sees one arrival time for the whole response -- so None means
    # "not measured", never "instant".
    reasoning_ms: int | None = None
    # What the transport did, for the record. None means the provider does not
    # report it (a duck-typed stub, an adapter yet to fill it in), which is not
    # the same as a call that had no transport facts.
    call_record: CallRecord | None = None

    @property
    def has_tool_calls(self) -> bool:
        """Check if response contains tool calls."""
        return len(self.tool_calls) > 0


@dataclass
class ChatDelta:
    """Single normalized delta from a streaming LLM response.

    Producers (provider.chat_stream) yield one of these per non-empty chunk.
    Consumers (AgentLoop on_token_delta path, TUI SubscriptionEmitter) read
    `.content` for incremental token text; `tool_call_delta` / `usage` are
    optional carriers for in-stream tool deltas and final usage snapshots.

    `finish_reason` / `error_classification` ride the terminal delta of a
    stream (mirroring `LLMResponse`), except that a streamed refusal sets
    ``finish_reason="refusal"`` on the mid-stream delta that carries its text.
    A terminal delta may also report the limit the transport sent in ``max_tokens``.
    """

    content: str | None
    tool_call_delta: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None
    reasoning_content: str | None = None  # Kimi, DeepSeek-R1, qwen, o-series thinking stream
    # Thought blocks the next request replays: Anthropic's signed blocks, or a
    # Responses destination's reasoning items; carried on the terminal delta
    # only, like `usage`.
    thinking_blocks: list[dict[str, Any]] | None = None
    finish_reason: str | None = None
    truncation_reason: str | None = None
    error_classification: ErrorClassification | None = None
    # True when ``finish_reason`` was supplied by the client library because the
    # upstream closed the stream without sending one; the consumer then knows
    # the reply was cut, not finished.
    finish_synthesized: bool = False
    # The transport facts of the call this stream belongs to, carried on the
    # first delta only (like ``usage`` on the terminal one): the response
    # headers and the serving backend are known once the stream opens, and the
    # accumulator has no other way to reach the wrapper they sit on.
    call_record: CallRecord | None = None
    max_tokens: int | None = None


@dataclass(frozen=True)
class GenerationSettings:
    """Default generation parameters for LLM calls.

    Stored on the provider so every call site inherits the same defaults
    without having to pass temperature / max_tokens / reasoning_effort
    through every layer.  Individual call sites can still override by
    passing explicit keyword arguments to chat() / chat_with_retry().
    """

    temperature: float = 0.7
    #: Optional output limit. When unset, adapters omit optional limit fields
    #: and supply a model-specific default for protocols that require one.
    #: A call may override this setting explicitly.
    max_tokens: int | None = None
    reasoning_effort: str | None = None
    timeout: float = 600.0
    #: Streaming only: the longest silence (no new chunk) tolerated before the
    #: stream is given up. Separate from ``timeout`` on purpose -- that is a
    #: whole-call budget and must stay wide, while a stream that has gone
    #: silent is recognisable in minutes (2026-09-01: one hung an agent for 28
    #: minutes under the wide cap). Every adapter that consumes a stream reads
    #: it for its per-chunk watchdog; an adapter with no streaming path does
    #: not read it at all.
    stream_idle_timeout: float = 180.0
    #: The longest wait for the *first* byte of a call, separate again from
    #: ``stream_idle_timeout``: a stream that has not started is not the same
    #: event as one that stopped mid-answer, and it is recognisable far sooner.
    #: Getting started is measured in seconds even on a 210k-token prompt
    #: (2026-09-10: 17.45 s worst of 110 calls), so this can be tight while
    #: ``timeout`` stays in the tens of minutes for the generation itself.
    #: ``raven.providers.first_byte`` reads it, clamps it to ``timeout`` and
    #: says what each path can and cannot bound with it.
    first_byte_timeout: float = 120.0


class LLMProvider(ABC):
    """The provider interface: what the harness may call on any provider.

    The shapes above are its vocabulary; this class declares the calls. The
    machinery every adapter shares -- request sanitizing, error classification,
    retry, tracing -- is :class:`raven.providers.base.LLMProvider`, the base
    adapters actually subclass; this paper only says what a provider answers.
    """

    _SENTINEL = object()

    def __init__(self, api_key: str | None = None, api_base: str | None = None):
        self.api_key = api_key
        self.api_base = api_base
        self.generation: GenerationSettings = GenerationSettings()

    @abstractmethod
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
        """Stream ``model``'s reply as deltas; the last one carries the usage and finish reason.
        A provider without a streaming wire may emit the whole reply as one terminal delta."""
        ...

    @classmethod
    @abstractmethod
    def classify_error(
        cls,
        exc: BaseException | None = None,
        content: str | None = None,
    ) -> ErrorClassification:
        """Classify a failed call by exception type, HTTP status and message into the
        verdict the harness recovers on: retryable, context overflow, tool-image rejection ..."""
        ...

    @abstractmethod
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
        """``chat`` with the provider's own retry policy applied, and the tool-image
        rejection recovery; the one call the harness makes per turn."""
        ...

    @abstractmethod
    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        """
        Send a chat completion request.

        Args:
            messages: List of message dicts with 'role' and 'content'.
            tools: Optional list of tool definitions.
            model: Model identifier (provider-specific).
            max_tokens: Maximum tokens in response.
            temperature: Sampling temperature.
            tool_choice: Tool selection strategy ("auto", "required", or specific tool dict).

        Returns:
            LLMResponse with content and/or tool calls.
        """
        pass

    def can_serve(self, model: str) -> bool:
        """Whether this provider instance's credentials and wire can serve this model.

        Default True: the base class knows nothing about routing, and a wrong
        guess must fail loudly at the wire rather than silently skip a hop.
        """
        return True

    def wire_model_id(self, model: str) -> str:
        """The id this provider will actually send. See ``providers.wire``.

        Anyone sizing a *request* has to ask under this rather than under the
        stored name. The catalogue files a gateway spelling as its own row with
        its own numbers -- ``openai/gpt-4o`` answers 16384 where
        ``openrouter/openai/gpt-4o`` answers 4096 -- so the two are different
        questions, and only this one is about the request that went out.

        Default identity: a provider that sends the stored id unchanged has
        nothing to translate.
        """
        return model

    def reasoning_destination(self, model: str | None = None) -> "LLMProvider | None":
        """The concrete adapter whose wire carries this request's reasoning.

        Wrappers answer the adapter they would send through, so a measurement
        of the replay projection asks the same wire the sender used. ``None``
        when that adapter is not known yet, such as a lazy wrapper before its
        first build.
        """
        return self

    def wire_route(self, model: str) -> tuple[str, Any | None] | None:
        """The id and the gateway this provider's request goes out under.

        ``wire_model_id`` answers the first half; this adds the gateway fact a
        window lookup needs, because a gateway's own row must not fall through
        to the vendor's documented table. A ``None`` gateway means the section
        sends to the vendor directly. ``None`` for the whole answer means the
        route is not known before the provider is built (a lazy wrapper whose
        section was not resolved at construction); a caller must then treat the
        stored id as a placeholder and not retain what it resolves from it.

        The id and the metadata id are not always the same string. A native
        transport strips the section's own prefix before posting it in its
        body, while the gateway files the window under the spelling it routes
        with; a provider built that way still reports the gateway here, and
        ``rates`` rebuilds the metadata id from it through ``providers.wire``.
        A client that did not declare its gateway would therefore be read as a
        direct route and sized by the vendor's figure for a request that never
        reached the vendor.
        """
        return self.wire_model_id(model), None

    def window_api_base(self, model: str) -> str | None:
        """The one address this provider's request for ``model`` carries, if it can say.

        A window a local daemon reported is a fact about one address and one
        model id, so a sizing read may use that answer only when the request
        reaches the same daemon asking the same model. This is that address,
        answered from what the provider holds now: no build, no refresh, no
        network. A built adapter answers with its own field; a wrapper carries
        none of its own and answers ``None`` unless it overrides this with the
        address of the adapter it would pick, and a caller must then keep the
        id-keyed answer instead of guessing. The answer also depends on the
        driver that sends the request (only the Ollama chat wire dials the
        instance the window memo's probe did, see
        ``providers.endpoints.wire_address_identity``) and on the request's
        final parameters: a matched ``model_overrides`` entry that is not proven
        to keep the id, address and driver answers ``None`` rather than let
        another request's figure size this turn.
        """
        base = getattr(self, "api_base", None)
        return base if isinstance(base, str) and base.strip() else None

    def window_route(self, model: str) -> tuple[tuple[str, Any | None] | None, str | None]:
        """The route and the address one request for ``model`` takes, read once.

        Both facts have to describe the same request, so a per-call router
        answers them from the one adapter it would hand this model
        (``ResolvingProvider``); asked as two questions it could name one
        adapter's gateway beside another's address when its live config moved in
        between. This default composes the two reads a single adapter gives.

        Either half may be ``None`` for the reasons ``wire_route`` and
        ``window_api_base`` give. A caller must then treat the stored id as a
        placeholder and keep the id-keyed window rather than a daemon's report.
        """
        return self.wire_route(model), self.window_api_base(model)

    def emits_unparsed_reasoning(self) -> bool:
        """Whether this provider's backend may leak bare think tags into content.

        Only an inference server run without its reasoning parser produces the
        orphan-closing-tag shape; everyone else's `</think>` in content is just
        text. Default False: normalization is opt-in per provider shape.
        """
        return False

    def supports_prompt_caching(self, model: str) -> bool:
        """Whether a request this provider sends for ``model`` may carry
        ``cache_control`` breakpoints.

        The public form of the question ``providers.prompt_cache`` answers, so a
        token strategy can put it to the object that will actually send the
        request instead of guessing from the id -- an id names a vendor, not the
        wire it travels on, and only the provider knows the second.

        Default False: the base class knows no dialect, and a provider that can
        carry the field says so. Answering from the model id here would put the
        guess back into the one place that has the wire in hand.
        """
        return False

    def supports_assistant_prefill(self, model: str | None = None) -> bool:
        """Whether a request for ``model`` may end with an assistant message the
        model is to continue.

        Anthropic rejects a trailing assistant message once thinking is on, and
        behind a gateway that rejection can surface as a stream that never
        produces a byte rather than as an error. Empty-response recovery asks
        this before re-feeding a model its own reasoning (the prefill), and
        picks a repair that leaves a user or tool message last when the answer
        is no. Default True: every other vendor accepts the continuation, and
        the base class knows no dialect. ``None`` asks about the default model.
        """
        return True

    @abstractmethod
    def get_default_model(self) -> str:
        """Get the default model for this provider."""
        pass


__tier__ = "contract"
__all__ = [
    "ErrorClassification",
    "GenerationSettings",
    "LLMProvider",
    "LLMResponse",
    "ProviderHTTPError",
    "REASONING_EFFORT_LADDER",
    "RunMeta",
    "ChatDelta",
    "ToolCallRequest",
    "TruncationInfo",
]
