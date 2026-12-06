"""What the chat's assistants share: how one is started, who is signed in, its models, and the session contract.

Claude Code (session.py), Codex (codex.py), and Antigravity (acp.py) each run their own command-line program with
the user's own sign-in. The chat panel and agent/__init__.py use only what is declared here, so the three work
the same way. Pure Python, without Blender.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, TypeAlias

from .attachments import Attachment
from .transcript import JsonObject, Transcript

Status: TypeAlias = Literal["idle", "starting", "working", "waiting", "stopping"]
Decision: TypeAlias = Literal["allow", "always", "deny"]
# A choice in a menu: its value, and the name shown for it.
Choice: TypeAlias = tuple[str, str]
# An MCP tool by its server and its own name, such as ("blender", "scene_info").
ToolName: TypeAlias = tuple[str, str]

# The assistant gets this long to honour an interrupt before it is stopped.
STOP_GRACE: float = 6.0
# How this app names itself to an assistant's program.
CLIENT_NAME: str = "drawing_intelligence"
CLIENT_TITLE: str = "Drawing Intelligence"
CLIENT_VERSION: str = "1.0.0"


class LaunchError(Exception):
    """The assistant cannot be started; the message tells the user what to do."""


@dataclass(frozen=True)
class McpServer:
    """An MCP server the assistant starts as a child process: this app's tools, or Rhino's."""

    name: str
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Launch:
    """How to start an assistant for this application."""

    command: list[str]
    cwd: str
    # Claude Code's own forms: its --mcp-config document and its allowed and disallowed tool names.
    mcp_config: JsonObject = field(default_factory=dict)
    allowed_tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    system_prompt: str = ""
    env: dict[str, str] = field(default_factory=dict)
    # Empty values leave the assistant's own settings in charge.
    model: str = ""
    permission_mode: str = ""
    effort: str = ""
    # The same MCP servers for assistants that take them one by one, and the tools that need no approval.
    servers: tuple[McpServer, ...] = ()
    trusted_tools: frozenset[ToolName] = frozenset()


@dataclass(frozen=True)
class Account:
    """The account the assistant is signed in with; `signed_in` is None until known."""

    email: str = ""
    plan: str = ""
    signed_in: bool | None = None


@dataclass(frozen=True)
class ModelChoice:
    """A model from the assistant's own list, with the effort levels it supports."""

    value: str
    label: str
    description: str
    efforts: tuple[str, ...]
    # The model this choice stands for, when the choice is an alias such as "default".
    resolved: str = ""
    # The assistant's own default model, and the effort it uses when none is chosen.
    default: bool = False
    default_effort: str = ""


class Session(Protocol):
    """One chat with an assistant. Call poll() regularly on the thread that owns the transcript."""

    transcript: Transcript
    # The model actually answering, as the assistant names it.
    model: str
    version: str
    # The assistant's program could not be found; the panel offers to locate it.
    missing_cli: bool
    account: Account
    models: list[ModelChoice]
    signing_in: bool
    # Files and app context waiting to go with the next message.
    attachments: list[Attachment]
    # MCP servers as the assistant reports them, by name; empty when it does not say.
    servers: dict[str, str]

    @property
    def status(self) -> Status: ...

    @property
    def conversation_id(self) -> str:
        """The assistant's own id for this conversation; empty until it has one."""
        ...

    @property
    def mode(self) -> str:
        """The permission mode in use; empty until known."""
        ...

    @property
    def modes(self) -> tuple[Choice, ...]:
        """The permission modes this assistant offers; empty when it has none to choose."""
        ...

    @property
    def effort(self) -> str:
        """The effort the assistant reports for itself; empty when the saved choice is all there is."""
        ...

    def efforts(self, chosen: str) -> tuple[Choice, ...]:
        """Effort levels of the chosen model ("" or "default" for the assistant's own), without "Default"."""
        ...

    def warm(self) -> None: ...

    def attach(self, attachment: Attachment) -> None: ...

    def detach(self, index: int) -> None: ...

    def send(self, message: str) -> None: ...

    def relaunch(self) -> None: ...

    def interrupt(self) -> None: ...

    def set_model(self, value: str) -> None: ...

    def set_mode(self, mode: str) -> None: ...

    def set_effort(self, level: str) -> None: ...

    def answer(self, request_id: str, decision: Decision) -> None: ...

    def reset(self) -> None: ...

    def resume(self, conversation: str) -> None:
        """Start a new chat that carries on the assistant's conversation with this id (from History)."""
        ...

    def close(self) -> None: ...

    def sign_in(self) -> None: ...

    def sign_out(self) -> None: ...

    def poll(self, budget: int = 400) -> bool: ...


def effort_label(value: str) -> str:
    """An effort level as the menu names it."""
    if not value or value == "default":
        return "Default"
    if value == "xhigh":
        return "Extra high"
    return value[:1].upper() + value[1:]


def effort_model(models: Sequence[ModelChoice], chosen: str, current: str) -> ModelChoice | None:
    """The model whose effort levels apply: the chosen one, or the one "Default" stands for."""
    model: ModelChoice
    if chosen and chosen != "default":
        # The model listed under that name comes before one that only stands for it.
        for model in models:
            if model.value == chosen:
                return model
        for model in models:
            if model.resolved == chosen:
                return model
        return None
    for model in models:
        if model.value == "default" and model.efforts:
            return model
    for model in models:
        if model.value != "default" and current and current in (model.value, model.resolved):
            return model
    for model in models:
        if model.default:
            return model
    return None


def effort_choices(models: Sequence[ModelChoice], chosen: str, current: str) -> tuple[Choice, ...]:
    """The effort levels of the model in use, each with its menu name."""
    model: ModelChoice | None = effort_model(models, chosen, current)
    choices: list[Choice] = []
    level: str
    for level in model.efforts if model is not None else ():
        choices.append((level, effort_label(level)))
    return tuple(choices)


def effort_for_turn(models: Sequence[ModelChoice], chosen: str, current: str, effort: str) -> str:
    """The effort to ask for: the saved one where the model supports it, else the model's own default."""
    model: ModelChoice | None = effort_model(models, chosen, current)
    if effort and (model is None or effort in model.efforts):
        return effort
    return model.default_effort if model is not None else ""


def trusted(names: Sequence[str]) -> frozenset[ToolName]:
    """Server and tool of each Claude-style MCP tool name ("mcp__blender__scene_info"); other names are left out."""
    found: set[ToolName] = set()
    name: str
    for name in names:
        parts: list[str] = name.split("__", 2)
        if len(parts) == 3 and parts[0] == "mcp" and parts[1] and parts[2]:
            found.add((parts[1], parts[2]))
    return frozenset(found)


def is_trusted(tools: frozenset[ToolName], server: str, tool: str) -> bool:
    """Whether a tool call needs no approval. With no server named, the tool's own name must be unambiguous."""
    if server:
        return (server, tool) in tools
    owners: int = 0
    entry: ToolName
    for entry in tools:
        if entry[1] == tool:
            owners += 1
    return owners == 1
