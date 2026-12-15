"""Base class for agent tools."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, TypedDict


class ImageURL(TypedDict):
    url: str


class ImagePart(TypedDict):
    """An OpenAI-shaped image content part."""

    type: Literal["image_url"]
    image_url: ImageURL


class TextPart(TypedDict):
    """A text content part."""

    type: Literal["text"]
    text: str


# What Raven *produces*. Deliberately not used to type what Raven *reads*:
# inbound content legitimately contains parts this union does not model (an
# Anthropic part carrying cache_control, an MCP audio block, a provider-specific
# extension), and the pass-through code that forwards them unchanged would
# otherwise become a type error for doing the right thing. So read-side helpers
# keep taking ``Any`` and check shape at runtime.
ContentPart = TextPart | ImagePart


@dataclass(frozen=True)
class FileChange:
    """One file's whole content before and after a write.

    Whole contents rather than a rendered diff, because a surface that draws its
    own -- an editor with a diff view -- needs the two versions, and cannot
    recover them from a unified diff whose context is limited and which is
    dropped entirely past 400 lines.

    ``before`` is ``None`` when the file did not exist. That is a distinction, not
    a missing value: a client shows a new file differently from a rewritten one,
    and collapsing the two makes every creation look like a full replacement.
    """

    path: str
    after: str
    before: str | None = None


@dataclass(frozen=True)
class FileRemoval:
    """One file a call removed, with the text it held when that is known.

    ``before`` is ``None`` when the content could not be captured -- the file was
    too large to hold, was not utf-8, or nothing had read it this turn. That is a
    missing value rather than a distinction: a reader draws the deletion either
    way, and only the body of the removed file is lost.

    ``withheld`` is the one exception: the text was kept back on purpose (a file
    the checkpoint would not store, or one no rule was read for in time), and
    ``before`` is ``None`` for that. A reader must not fill it in from elsewhere.
    """

    path: str
    before: str | None = None
    withheld: bool = False


@dataclass(frozen=True)
class FileWrite:
    """One file a command left behind, found by listing its directory either side.

    A command reports its output and nothing else, so unlike a :class:`FileChange`
    this is read off the disk rather than handed over by the call, and carries
    no whole contents: one command can write a hundred files.

    ``lines`` belongs to a created file alone; ``None`` there means unknown (too
    large to read, or not text). ``added`` / ``removed`` and ``diff`` are the
    change itself, present only when what the file held before is known -- a
    count against contents nobody held would read as a change somebody measured.
    ``diff`` can be absent beside the counts: a created file whose text must not
    leave the machine, or a diff past the call's budget.
    """

    path: str
    created: bool
    size: int
    lines: int | None = None
    added: int | None = None
    removed: int | None = None
    diff: str | None = None


#: What a call the model wrote beside a blocked one is told. Every loop that
#: cancels siblings says this, and it has to be one string: it reaches the model,
#: so two versions of it are two different instructions.
SKIPPED_AFTER_BLOCKED_CALL = "Error: Tool call was not executed because a prior safety decision terminated this action."

#: Appended to every safety refusal a policy makes. One string for the same
#: reason as above -- and it closes the loophole where a denied ``rm`` is
#: translated into Python, Perl, or another shell form of the same action.
# Said as a refusal of the command, not of the task: an unattended agent told to
# "stop this operation immediately" read it as the whole job and ended a deck
# build with nothing published, on a curl loop a pattern happened to match.
STOP_RETRY_INSTRUCTION = (
    " This command will not run here. Do not retry it with another command, "
    "tool, script, interpreter, or equivalent method; carry on with the rest of "
    "the task without it."
)

# A parse failure is the command's own to fix, not a protected action: the stop
# instruction above told the model to abandon the install it was doing.
PARSE_RETRY_INSTRUCTION = (
    " This command will not run here as written. Close the quote, or write the "
    "script to a file with the file tools and run that file, then retry."
)


class Continuation(StrEnum):
    """What should happen to the turn after this tool call.

    Separate from ``ToolResult.blocks_call``, which is about the call: a blocked
    call does not run and neither do the siblings the model wrote beside it in
    the same response, because a refused operation must not be reachable through
    a call written before the answer was known. That much is settled where the
    call is handled. Whether the turn survives it is a different judgement, and
    this is where it is made.

    ``ABORT_TURN`` is what every refusal asks for today; the single flag these
    two replaced could not say anything else, which is how one over-broad
    refusal came to end a whole turn.
    """

    CONTINUE = "continue"
    ABORT_TURN = "abort_turn"


@dataclass
class ToolResult:
    """A tool's output split into the model-facing text and an optional
    human-facing display string.

    ``execute`` may return a bare ``str`` (model text only — the UI falls back
    to a generic preview of it) or this, when the tool wants a cleaner
    transcript rendering than what it feeds the model. ``display_text`` must be
    built from the tool's own execution data, not by re-parsing ``model_text``.

    ``retryable=False`` suppresses the registry's generic change-approach hint.
    ``blocks_call=True`` tells the agent loop this call did not run and the
    sibling calls in the same model response must not either; ``continuation``
    says what becomes of the turn afterwards. Two fields because they are two
    decisions -- see :class:`Continuation`.

    ``blocks`` carries multimodal content parts (OpenAI-shaped ``text`` /
    ``image_url`` dicts) for tools whose result is not expressible as text — a
    read of a PNG, say. It is strictly *additive*: ``model_text`` must stand on
    its own, because only providers that can carry an image in a tool result
    ever look at ``blocks`` (see ``supports_image_tool_result``). Everything
    else — the sentinel, subagents, session export, a provider
    talking Chat Completions — keeps using the text and must still make sense.
    So a tool setting ``blocks`` puts the metadata *and* the file path in
    ``model_text``, never "see the image above".

    ``diff`` is a unified diff of what the call changed on disk, for a UI that
    renders the change itself. Only a writing tool can produce it -- by the time
    anyone else looks, the content it replaced is gone -- and it never reaches
    the model, so ``model_text`` still has to say what happened on its own.

    ``file_change`` is the same change unrendered: the path and the whole file
    before and after. A surface that draws its own diff needs the contents rather
    than somebody else's rendering of them, and it cannot recover them from the
    unified form -- ``_unified`` emits limited context and drops a rewrite over
    400 lines entirely. Set beside ``diff`` by the same tools, from the same two
    strings they already hold; ``before`` is ``None`` only when the file did not
    exist, which is a distinction a client renders differently.

    ``removed`` is the other half of that record: the files this call made
    vanish. No tool deletes as its purpose, so it is the shell tool that reports
    it, from what it saw on disk either side of the command; empty means nothing
    vanished, which is what every other tool reports.

    ``written`` is what that same command created or rewrote, read the same way:
    the files a command leaves behind, which its output never names.

    ``agent_output`` says this result carries another agent's content, whose
    redaction policy belongs to that agent. It is the second half of a pair: the
    tool's own :attr:`Tool.agent_output` is the permission to carry such content
    at all, and this is the claim that *this* return does. A tool that declares
    the permission and returns one of these for a purely local sentence -- a
    receipt, a status rendering -- narrows it here, and a tool that declares
    nothing claims nothing however its result is shaped.
    """

    model_text: str
    display_text: str | None = None
    retryable: bool = True
    blocks_call: bool = False
    continuation: Continuation = Continuation.CONTINUE
    ok: bool = True
    agent_output: bool = False
    """Whether the tool call succeeded, as the tool itself knows it.

    ``False`` is a verdict, not a presentation: a refused command and a failing
    command both read as failures to a surface drawing the row, so a tool must
    set it for a failure it reports in words rather than by raising. Defaulted
    true because a bare ``str`` result carries no such signal at all.
    """
    blocks: list[ContentPart] | None = None
    diff: str | None = None
    file_change: "FileChange | None" = None
    removed: tuple["FileRemoval", ...] = ()
    written: tuple["FileWrite", ...] = ()


class ToolOutput(str):
    """What :meth:`ToolRegistry.execute` hands back: the model-facing text with
    the optional display string and multimodal blocks attached.

    A ``str`` subclass on purpose. Every caller of the registry boundary --
    the sentinel action executor, the subagent manager, tracing -- puts the
    return value straight into a message, a preview or an
    artifact, so the boundary has to return something that *is* a str; handing
    them a :class:`ToolResult` would format its repr into model context and
    user-facing replies. The agent loop reads ``display_text`` off it to render
    the transcript row, ``blocks`` to build a multimodal tool result, and the
    control flags to enforce terminal tool decisions.

    ``agent_output`` preserves the sending agent's content policy across tool
    forwarding and context assembly, where local tool results are redacted.
    """

    display_text: str | None
    retryable: bool
    blocks_call: bool
    continuation: Continuation
    ok: bool
    blocks: list[ContentPart] | None
    diff: str | None
    file_change: "FileChange | None"
    removed: tuple["FileRemoval", ...]
    written: tuple["FileWrite", ...]
    agent_output: bool

    def __new__(
        cls,
        model_text: str,
        display_text: str | None = None,
        *,
        retryable: bool = True,
        blocks_call: bool = False,
        continuation: Continuation = Continuation.CONTINUE,
        ok: bool = True,
        blocks: list[ContentPart] | None = None,
        diff: str | None = None,
        file_change: "FileChange | None" = None,
        removed: tuple["FileRemoval", ...] = (),
        written: tuple["FileWrite", ...] = (),
        agent_output: bool = False,
    ) -> "ToolOutput":
        out = super().__new__(cls, model_text)
        out.display_text = display_text
        out.retryable = retryable
        out.blocks_call = blocks_call
        out.continuation = continuation
        out.ok = ok
        out.blocks = blocks
        out.diff = diff
        out.file_change = file_change
        out.removed = removed
        out.written = written
        out.agent_output = agent_output
        return out


class Tool(ABC):
    """
    Abstract base class for agent tools.

    Tools are capabilities that the agent can use to interact with
    the environment, such as reading files, executing commands, etc.
    """

    # Hard ceiling (seconds) the registry enforces via asyncio.wait_for, so a
    # tool that lacks its own timeout can't wedge the whole agent loop. None ->
    # the registry default. Tools with a longer legitimate runtime (exec,
    # video generation, spawn) raise this; see ToolRegistry.execute.
    timeout_seconds: float | None = None

    # Tools that intentionally block waiting on a human (ask_user,
    # request_permissions, future human-approval gates) set this True so the
    # registry does NOT wrap them in a timeout — they manage their own
    # auto-resolution instead of being killed mid-wait.
    blocking_interaction: bool = False

    agent_output: bool = False
    """The result carries another agent's content, whose redaction policy belongs to that agent."""

    ok_authoritative: bool = False
    """Whether this tool's own ok verdict is authoritative over the output-prefix check."""

    # Channels this tool works on; None means every channel. One gateway process
    # serves the page and every enabled IM channel from a single registry,
    # so a tool whose effect exists on only one of them (deliver_files needs the
    # web UI's download box) would otherwise be advertised everywhere and refuse
    # only once called. Declaring the set withholds it from the schema instead,
    # per turn -- see ToolRegistry.set_channel.
    channels: frozenset[str] | None = None

    # What an approval prompt shows for a call to this tool. ``approval_kind``
    # picks the layout ("shell.exec", "file.write", "mcp.call", "config.change"; empty reads as
    # unknown) and ``approval_evidence`` fills it -- None means the arguments
    # themselves are the evidence. The permission gate reads both only once a
    # call has landed on a prompt, so a tool may do a little work here (read
    # the file it is about to overwrite) without paying for it on every call.
    approval_kind: str = ""

    def approval_evidence(self, params: dict[str, Any]) -> dict[str, Any] | None:
        return None

    def blocking_for(self, params: dict[str, Any]) -> bool:
        """This call's blocking verdict. Defaults to the class flag.

        Overridden by a tool that forwards to another tool (``tool_call``), where
        the verdict belongs to the target named in ``params`` — reading the
        forwarder's own flag would both double-wrap the target in a ceiling it
        opted out of and misreport the call to a turn stream.
        """
        return self.blocking_interaction

    def metadata_owner(self, params: dict[str, Any]) -> "Tool":
        """The tool holding this call's metadata. Defaults to self.

        Overridden by a tool that forwards to another tool (``tool_call``), where
        the result — and so the metadata — is produced by the target named in
        ``params``. Without this the forwarded tool's payload is stranded and the
        UI silently renders nothing.
        """
        return self

    def forwarded_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """The params the tool that produced this call's result saw.

        Defaults to ``params``. Overridden by a tool that forwards to another
        tool (``tool_call``), where the target's own arguments are nested in
        ``params`` and a reader of the target's fields would otherwise see none.
        """
        return params

    def take_metadata(self) -> dict[str, Any] | None:
        """Structured payload for this call's turn-stream event, consumed once.

        Opt-in: ``execute`` returns only a string, so a tool whose result also
        has to reach a UI (rather than the model) hands it back here and the loop
        attaches it to the emitted ToolEvent.
        """
        return None

    @property
    @abstractmethod
    def name(self) -> str:
        """Tool name used in function calls."""
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        """Description of what the tool does."""
        pass

    @property
    @abstractmethod
    def parameters(self) -> dict[str, Any]:
        """JSON Schema for tool parameters."""
        pass

    @abstractmethod
    async def execute(self, **kwargs: Any) -> "str | ToolResult":
        """
        Execute the tool with given parameters.

        Args:
            **kwargs: Tool-specific parameters.

        Returns:
            The model-facing result as a ``str``, or a :class:`ToolResult` when
            the tool wants a distinct human-facing display string.
        """
        pass

    def display_call(self, args: dict[str, Any]) -> str | None:
        """Human-facing one-line summary of a call to this tool.

        ``None`` (the default) lets the UI derive a generic summary from the
        arguments. Override only when a tool wants a cleaner label than the
        generic one (e.g. ask_user showing just its question, not the raw
        arguments blob).
        """
        return None

    @property
    def truncation_hint(self) -> str | None:
        """What to do differently when a call to this tool arrives cut off.

        The generic truncation message can only say "send less", which leaves a
        model to guess at what smaller looks like -- and dropping the largest
        field is one of the guesses. What it needs is the next action, and only
        the tool knows what that is: write_file can be appended to, a shell
        command can be split into several runs, and some tools have no smaller
        form at all.

        ``None`` (the default) means the generic message stands on its own.

        Only for a cut the upstream confirmed. Where the cause is merely likely
        see ``incomplete_hint``: advice written for a turn that ran out of room
        misleads a model that simply wrote bad JSON, and sends it looking for a
        size problem it does not have.
        """
        return None

    @property
    def incomplete_hint(self) -> str | None:
        """What to do differently when a call arrives unparseable and last.

        Same situation as ``truncation_hint`` under one of its two readings, and
        deliberately a separate string rather than the same one reused: this one
        is consumed under an ``If it was the output limit:`` heading and has to
        read as the consequent of a condition, where the other states a fact.

        The near-duplication is the cost of not asserting a cause we cannot
        establish. A tool answering one of the two and not the other leaves the
        ambiguous refusal with no way forward, which is the case that exists
        because the upstream under-reports -- guarded by a test.
        """
        return None

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Normalize raw arguments before the registry casts them against
        ``parameters`` and validates. Default: unchanged."""
        return params

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """Extra checks after the registry's schema validation; a non-empty
        list rejects the call without running ``execute``. Default: none."""
        return []

    def to_schema(self) -> dict[str, Any]:
        """Convert tool to OpenAI function schema format."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# Where a tool call's arguments are parked when they do not parse as JSON, so the
# side that reports the parse failure and the side that reads it cannot drift
# into calling it a missing field.
RAW_ARGUMENTS_KEY = "_raw_arguments"

__tier__ = "contract"
__all__ = [
    "ContentPart",
    "Continuation",
    "FileChange",
    "FileRemoval",
    "FileWrite",
    "ImagePart",
    "ImageURL",
    "RAW_ARGUMENTS_KEY",
    "SKIPPED_AFTER_BLOCKED_CALL",
    "PARSE_RETRY_INSTRUCTION",
    "STOP_RETRY_INSTRUCTION",
    "TextPart",
    "Tool",
    "ToolOutput",
    "ToolResult",
]
