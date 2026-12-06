"""A conversation with an assistant that speaks the Agent Client Protocol (ACP), as Antigravity's `agy acp` does.

The assistant's own program runs as a child process and is spoken to in JSON-RPC 2.0, one JSON object per line:
`initialize`, then a session (`session/new`, or `session/resume` or `session/load` for a conversation from
History), then one `session/prompt` per message. While a prompt runs the program sends `session/update`
notifications (text as it is written, tool calls, a plan) and asks before it acts with
`session/request_permission`. Sign-in is the program's own (`authenticate`); this app never sees a credential.

ACP reports no account, so a session that opens means someone is signed in. It also has no list of tools that
need no approval, so permission requests for this app's own harmless MCP tools are answered here.

Reader threads only queue lines (jsonrpc.Peer); the transcript and settings change on the caller's thread, in
poll(). Pure Python, without Blender.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Literal, TypeAlias

from .attachments import MAX_ATTACHMENTS, Attachment, AttachmentError, pictures, plain
from .jsonrpc import Item, Peer
from .provider import (
    CLIENT_NAME,
    CLIENT_TITLE,
    CLIENT_VERSION,
    STOP_GRACE,
    Account,
    Choice,
    Decision,
    Launch,
    LaunchError,
    McpServer,
    ModelChoice,
    Status,
    ToolName,
    is_trusted,
)
from .transcript import Approval, AssistantText, JsonObject, ToolCall, Transcript, items, mapping, text

__all__: list[str] = ["KINDS", "PROTOCOL_VERSION", "AcpSession", "Select", "identify"]

# What a session lets the user choose.
Setting: TypeAlias = Literal["model", "mode", "effort"]
# One value of a choice: the value itself, the name shown for it, and what it means.
Option: TypeAlias = tuple[str, str, str]
# A message waiting for the session: the typed text and its attachments.
Waiting: TypeAlias = tuple[str, list[Attachment]]

# The protocol revision this client speaks.
PROTOCOL_VERSION: int = 1
# JSON-RPC error codes ACP gives a meaning: nobody is signed in, a request was taken back, an unknown method.
AUTH_REQUIRED: int = -32000
REQUEST_CANCELLED: int = -32800
METHOD_NOT_FOUND: int = -32601
# The sign-in method that opens the browser for a Google account.
PREFERRED_AUTH: str = "oauth-personal"
# Names for tool calls that are not this app's MCP tools, by the kind the agent gives them.
KINDS: dict[str, str] = {
    "read": "Read",
    "edit": "Edit",
    "delete": "Delete",
    "move": "Move",
    "search": "Search",
    "execute": "Run command",
    "think": "Think",
    "fetch": "Fetch",
    "switch_mode": "Switch mode",
}
# Kinds whose title is free text, such as a command line; a title never names a tool there.
_ACTING: frozenset[str] = frozenset(("execute", "edit", "delete", "move"))
_SESSION_METHODS: frozenset[str] = frozenset(("session/new", "session/load", "session/resume"))
_CHANGE_METHODS: frozenset[str] = frozenset(("session/set_config_option", "session/set_model", "session/set_mode"))
# A config option's category, or its id when it has none -> what it chooses.
_SETTINGS: dict[str, Setting] = {"model": "model", "mode": "mode", "thought_level": "effort"}
_ALL_SETTINGS: tuple[Setting, ...] = ("model", "mode", "effort")
# What is remembered of a tool call between the agent's messages about it: who it is, not what it returned.
_REMEMBERED: tuple[str, ...] = ("toolCallId", "title", "kind", "name", "_meta", "rawInput", "status")
# A tool's own name, as MCP servers spell them.
_TOOL: re.Pattern[str] = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
# A title of the form "scene_info (blender MCP Server)".
_SERVED: re.Pattern[str] = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*) \((.+) MCP Server\)")
# What agents append to a tool's name to make a call's id: a counter, a timestamp, or a random id.
_SUFFIX: re.Pattern[str] = re.compile(
    r"(?:[-_][0-9]+|-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|-[0-9a-fA-F]{6,})$"
)


@dataclass(frozen=True)
class Select:
    """One thing the agent lets the user choose for a session: the model, the mode, or the effort."""

    # The config option's id; empty when the choice came from the older `models` and `modes` fields.
    config: str
    current: str
    options: tuple[Option, ...]

    def offers(self, value: str) -> bool:
        option: Option
        for option in self.options:
            if option[0] == value:
                return True
        return False


@dataclass(frozen=True)
class _Ask:
    """A permission request waiting for the user's answer."""

    # The agent's own id for its request.
    identifier: object
    options: tuple[JsonObject, ...]
    # This app's MCP tool the request is about, when it is one.
    tool: ToolName | None


def _options(value: object) -> tuple[Option, ...]:
    """The values of a select option, whether listed flat or in groups."""
    found: list[Option] = []
    entry: object
    for entry in items(value):
        data: JsonObject = mapping(entry)
        if isinstance(data.get("options"), list):
            found.extend(_options(data.get("options")))
            continue
        name: str = text(data.get("value"))
        if name:
            found.append((name, text(data.get("name")) or name, text(data.get("description"))))
    return tuple(found)


def _selects(value: object) -> dict[Setting, Select]:
    """The model, mode, and effort choices among a session's config options."""
    found: dict[Setting, Select] = {}
    entry: object
    for entry in items(value):
        data: JsonObject = mapping(entry)
        identifier: str = text(data.get("id"))
        setting: Setting | None = _SETTINGS.get(text(data.get("category")) or identifier)
        if setting is None or setting in found or not identifier or data.get("type") not in (None, "select"):
            continue
        found[setting] = Select(identifier, text(data.get("currentValue")), _options(data.get("options")))
    return found


def _listed(value: object, current: str, listed: str, key: str) -> Select | None:
    """A choice from the older `models` or `modes` field: {<current>, <listed>[{<key>, name, description}]}."""
    data: JsonObject = mapping(value)
    options: list[Option] = []
    entry: object
    for entry in items(data.get(listed)):
        item: JsonObject = mapping(entry)
        name: str = text(item.get(key))
        if name:
            options.append((name, text(item.get("name")) or name, text(item.get("description"))))
    return Select("", text(data.get(current)), tuple(options)) if options else None


def _match(identity: str, servers: Sequence[str], trusted: frozenset[ToolName]) -> ToolName | None:
    """The tool one identity string names outright; None for anything else."""
    if not identity:
        return None
    # A bare tool name counts only for a tool that needs no approval, and only when one server has it.
    if is_trusted(trusted, "", identity):
        entry: ToolName
        for entry in trusted:
            if entry[1] == identity:
                return entry
    served: re.Match[str] | None = _SERVED.fullmatch(identity)
    server: str
    # The longest name first, so that one server's name is not read as the start of another's.
    for server in sorted(servers, key=len, reverse=True):
        if not server:
            continue
        prefix: str
        for prefix in (
            f"mcp__{server}__",
            f"mcp_{server}_",
            f"{server}__",
            f"{server}_",
            f"{server}.",
            f"{server}/",
            f"{server}:",
        ):
            if identity.startswith(prefix) and _TOOL.fullmatch(identity[len(prefix) :]):
                return server, identity[len(prefix) :]
        if served is not None and served.group(2) == server:
            return server, served.group(1)
    return None


def identify(call: JsonObject, servers: Sequence[str], trusted: frozenset[ToolName]) -> ToolName | None:
    """This app's MCP tool that a tool call runs, as (server, tool); None unless the call names one outright.

    Only what the agent gives as the tool's identity is read: its programmatic name, its metadata, and the
    call's id without its counter. The title counts only as a whole, and never for a call that runs a command
    or changes files, where the title is the user's or the model's own text. Text is never searched for a name,
    and a call that names two different tools names none.
    """
    title: str = text(call.get("title"))
    meta: JsonObject = mapping(call.get("_meta"))
    named: str = text(meta.get("toolName")) or text(meta.get("tool_name"))
    owner: str = text(meta.get("serverName")) or text(meta.get("server_name"))
    served: re.Match[str] | None = _SERVED.fullmatch(title)
    if (owner and owner not in servers) or (served is not None and served.group(2) not in servers):
        # The agent says the tool belongs to a server that is not this app's.
        return None
    found: ToolName | None = None
    # The id is the tool's name followed by whatever makes the call unique.
    identities: list[str] = [text(call.get("name")), _SUFFIX.sub("", text(call.get("toolCallId")))]
    if owner and named and _TOOL.fullmatch(named):
        found = (owner, named)
    elif not owner:
        identities.append(named)
    kind: object = call.get("kind")
    if isinstance(kind, str) and kind not in _ACTING:
        identities.append(title)
    identity: str
    for identity in identities:
        match: ToolName | None = _match(identity, servers, trusted)
        if match is None:
            continue
        if found is not None and match != found:
            return None
        found = match
    return found


def _result(call: JsonObject) -> str:
    """Readable result of a tool call: its content blocks, else its raw output."""
    parts: list[str] = []
    entry: object
    for entry in items(call.get("content")):
        data: JsonObject = mapping(entry)
        part: str = ""
        if data.get("type") == "content":
            block: JsonObject = mapping(data.get("content"))
            if block.get("type") == "text":
                part = text(block.get("text"))
            elif block.get("type") == "image":
                part = "[image]"
        elif data.get("type") == "diff":
            # A changed file is named; the change itself is the agent's to show.
            part = text(data.get("path"))
        if part:
            parts.append(part)
    if parts:
        return "\n".join(parts)
    raw: object = call.get("rawOutput")
    if raw is None:
        return ""
    return raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)


def _option(options: Sequence[JsonObject], kinds: Sequence[str]) -> str:
    """The id of the first permission option of the first kind that is offered; empty when none is."""
    kind: str
    for kind in kinds:
        option: JsonObject
        for option in options:
            if option.get("kind") == kind and text(option.get("optionId")):
                return text(option.get("optionId"))
    return ""


class AcpSession:
    """One chat with an assistant that speaks ACP. Call poll() regularly on the thread that owns the transcript."""

    def __init__(
        self,
        prepare: Callable[[], Launch],
        label: str = "Antigravity",
        account_name: str = "Google",
        arguments: Sequence[str] = ("acp",),
        sign_out_hint: str = "Run agy in a terminal and type /logout to sign out.",
        sign_in_hint: str = "Run agy in a terminal once to sign in.",
    ) -> None:
        self._prepare: Callable[[], Launch] = prepare
        # How notices name the assistant and the account it signs in with.
        self._label: str = label
        self._account_name: str = account_name
        # What follows the program's own command to make it speak ACP.
        self._arguments: tuple[str, ...] = tuple(arguments)
        self._sign_out_hint: str = sign_out_hint
        self._sign_in_hint: str = sign_in_hint
        self.transcript: Transcript = Transcript()
        # The model the session answers with, as the assistant names it.
        self.model: str = ""
        self.version: str = ""
        # The assistant's program could not be found; the panel offers to locate it.
        self.missing_cli: bool = False
        self.account: Account = Account()
        self.models: list[ModelChoice] = []
        self.signing_in: bool = False
        # Files and app context waiting to go with the next message.
        self.attachments: list[Attachment] = []
        # ACP does not report MCP servers, so this stays empty.
        self.servers: dict[str, str] = {}
        self._peer: Peer = Peer(label.lower().replace(" ", "-"), versioned=True)
        self._launch: Launch | None = None
        # The handshake is done; what the agent said it can do, and how it lets the user sign in.
        self._initialized: bool = False
        self._capabilities: JsonObject = {}
        self._methods: list[JsonObject] = []
        # The conversation's id, kept when the program stops so the next start can carry it on.
        self._session: str = ""
        # The running program has that session open; a request to open one is on its way.
        self._ready: bool = False
        self._opening: bool = False
        # session/load is replaying the old conversation; its updates are not shown again.
        self._replaying: bool = False
        # The conversation has been given the app's instructions.
        self._instructed: bool = False
        # A sign-in was asked for before the handshake finished.
        self._login_pending: bool = False
        self._input: Waiting | None = None
        # The id of the session/prompt request that is running; 0 between turns.
        self._prompt: int = 0
        self._stop_requested: float = 0.0
        # The program restarts with new launch settings once the current turn ends.
        self._relaunch: bool = False
        # The user's saved choices; empty leaves the assistant's own in charge.
        self._chosen: dict[Setting, str] = {"model": "", "mode": "", "effort": ""}
        # What the session offers for each, once it has said, and the value it opened with.
        self._selects: dict[Setting, Select] = {}
        self._initial: dict[Setting, str] = {}
        # Request id -> the change it asks for, until the agent confirms it.
        self._changes: dict[int, tuple[Setting, str]] = {}
        # Approval key -> the permission request it answers.
        self._asks: dict[str, _Ask] = {}
        # MCP tools the user allowed for the rest of this chat.
        self._allowed: set[ToolName] = set()
        # Tool call id -> what the agent has said about that call so far, and the calls already in the transcript.
        self._calls: dict[str, JsonObject] = {}
        self._shown: set[str] = set()
        # The text entry being written, the message it belongs to, and this turn's plan.
        self._text: AssistantText | None = None
        self._message: str = ""
        self._plan: AssistantText | None = None

    @property
    def status(self) -> Status:
        if self._stop_requested:
            return "stopping"
        if self.transcript.pending():
            return "waiting"
        if self._input is not None:
            return "starting"
        if self._prompt:
            return "working"
        return "idle"

    @property
    def conversation_id(self) -> str:
        """The agent's session id for this conversation; empty until it has one."""
        return self._session

    @property
    def mode(self) -> str:
        select: Select | None = self._selects.get("mode")
        return select.current if select is not None else ""

    @property
    def modes(self) -> tuple[Choice, ...]:
        return self._choices("mode")

    @property
    def effort(self) -> str:
        select: Select | None = self._selects.get("effort")
        return select.current if select is not None else ""

    def efforts(self, chosen: str) -> tuple[Choice, ...]:
        """The session's thinking levels; they are the same whichever model is chosen."""
        return self._choices("effort")

    def warm(self) -> None:
        """Start the program ahead of the first message and open a session, which tells whether anyone is signed in."""
        if not self._peer.running:
            self._start(quiet=True)
        elif self._initialized:
            self._open()

    def attach(self, attachment: Attachment) -> None:
        """Add a file or context to the next message."""
        if len(self.attachments) >= MAX_ATTACHMENTS:
            raise AttachmentError(f"A message can carry {MAX_ATTACHMENTS} attachments at most")
        self.attachments.append(attachment)

    def detach(self, index: int) -> None:
        if 0 <= index < len(self.attachments):
            del self.attachments[index]

    def send(self, message: str) -> None:
        """Send a user message with any attachments, starting the program first when needed."""
        value: str = message.strip()
        attached: list[Attachment] = self.attachments
        if (not value and not attached) or self.status != "idle":
            return
        self.attachments = []
        names: list[str] = []
        attachment: Attachment
        for attachment in attached:
            names.append(attachment.name)
        self.transcript.add_user(value, names)
        self._text = None
        if not self._start(quiet=False):
            return
        # It goes out once the session is open.
        self._input = (value, attached)
        if self._initialized:
            self._open()
            self._flush()

    def relaunch(self) -> None:
        """Restart the program with the current launch settings, carrying the conversation on.

        A running turn finishes first. What the program only reads when a session opens, such as its MCP
        servers, changes this way.
        """
        if not self._peer.running:
            return
        if self.status != "idle":
            self._relaunch = True
            return
        self._relaunch = False
        self.close()
        self.warm()

    def interrupt(self) -> None:
        """Stop the current turn; the conversation continues with the next message."""
        if self.status == "idle" or self._stop_requested:
            return
        if not self._prompt:
            # The message never reached the agent.
            self.close()
            self._notice("Stopped.")
            return
        self._stop_requested = time.monotonic()
        self._notify("session/cancel", {"sessionId": self._session})
        # A cancelled turn's permission requests must all be answered as cancelled.
        self._cancel_asks()

    def set_model(self, value: str) -> None:
        """Switch the model for the rest of this chat (the next start uses the saved choice)."""
        self._choose("model", value)

    def set_mode(self, mode: str) -> None:
        self._choose("mode", mode)

    def set_effort(self, level: str) -> None:
        self._choose("effort", level)

    def answer(self, request_id: str, decision: Decision) -> None:
        """Reply to a permission prompt shown in the transcript."""
        approval: Approval | None = self.transcript.approval(request_id)
        ask: _Ask | None = self._asks.get(request_id)
        if approval is None or approval.status != "pending" or ask is None:
            return
        del self._asks[request_id]
        chosen: str
        if decision == "deny":
            chosen = _option(ask.options, ("reject_once", "reject_always"))
            approval.status = "denied"
        elif decision == "always":
            chosen = _option(ask.options, ("allow_always", "allow_once"))
            approval.status = "always" if chosen else "cancelled"
            if chosen and ask.tool is not None:
                self._allowed.add(ask.tool)
        else:
            chosen = _option(ask.options, ("allow_once", "allow_always"))
            approval.status = "allowed" if chosen else "cancelled"
        # With no fitting option the request can only be withdrawn.
        outcome: JsonObject = {"outcome": "selected", "optionId": chosen} if chosen else {"outcome": "cancelled"}
        self._respond(ask.identifier, {"outcome": outcome})

    def reset(self) -> None:
        """Start a new chat: stop the program and forget the conversation."""
        self.close()
        self.transcript = Transcript()
        self.model = ""
        self._session = ""
        self._instructed = False
        self._allowed.clear()
        self.attachments = []

    def resume(self, conversation: str) -> None:
        """Start a new chat that carries on an earlier session of the agent (from History)."""
        self.reset()
        self._session = conversation
        # That conversation was given the instructions when it began.
        self._instructed = bool(conversation)

    def close(self) -> None:
        """Stop the program; the conversation can be carried on by the next message."""
        self._peer.close()
        self._initialized = False
        self._capabilities = {}
        self._methods = []
        self._ready = False
        self._opening = False
        self._replaying = False
        self._login_pending = False
        self.signing_in = False
        self._input = None
        self._prompt = 0
        self._stop_requested = 0.0
        self._changes.clear()
        self._asks.clear()
        self._calls.clear()
        self._shown.clear()
        self._text = None
        self._message = ""
        self._plan = None
        self.transcript.finish_turn()

    def sign_in(self) -> None:
        """Have the program sign the user in; it opens the browser itself."""
        if self.signing_in or not self._start(quiet=False):
            return
        self.signing_in = True
        self._login_pending = True
        if self._initialized:
            self._authenticate()

    def sign_out(self) -> None:
        """Sign the program out where it can do that from here; otherwise say how it is done."""
        if not self._initialized:
            self._notice(f"Wait for {self._label} to connect before signing out.")
            return
        if self.status != "idle":
            self._notice("Stop the current reply before signing out.")
            return
        if mapping(self._capabilities.get("auth")).get("logout") is None:
            self._notice(self._sign_out_hint)
            return
        self._request("logout", {})

    def poll(self, budget: int = 400) -> bool:
        """Apply what the program sent; returns whether anything changed."""
        changed: bool = False
        generation: int = self._peer.generation
        item: Item
        for item in self._peer.take(budget):
            changed = True
            if item[0] == "message":
                self._handle(item[1])
            else:
                self._exited(item[1])
            if self._peer.generation != generation:
                # The rest came from a program that has been stopped since.
                break
        if self._stop_requested and time.monotonic() - self._stop_requested > STOP_GRACE and self._peer.running:
            # The agent ignored the cancellation; stop it and carry the conversation on with the next message.
            self.close()
            self._notice("Stopped.")
            changed = True
        return changed

    def _choices(self, setting: Setting) -> tuple[Choice, ...]:
        select: Select | None = self._selects.get(setting)
        choices: list[Choice] = []
        option: Option
        for option in select.options if select is not None else ():
            choices.append((option[0], option[1]))
        return tuple(choices)

    def _notice(self, message: str, error: bool = False) -> None:
        """Add a notice; text written after it starts a new entry."""
        self.transcript.add_notice(message, error)
        self._text = None

    def _start(self, quiet: bool) -> bool:
        if self._peer.running:
            return True
        # A program that stopped by itself leaves nothing to carry over but the conversation's id.
        self.close()
        try:
            launch: Launch = self._prepare()
        except LaunchError as error:
            self.missing_cli = True
            if not quiet:
                self._notice(str(error), error=True)
            return False
        self.missing_cli = False
        self._launch = launch
        self._chosen = {"model": launch.model, "mode": launch.permission_mode, "effort": launch.effort}
        environment: dict[str, str] = dict(os.environ)
        environment.update(launch.env)
        try:
            os.makedirs(launch.cwd, exist_ok=True)
            self._peer.start([*launch.command, *self._arguments], launch.cwd, environment)
        except OSError as error:
            if not quiet:
                self._notice(f"{self._label} could not start: {error}", error=True)
            return False
        self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                # The agent reads and changes files and runs commands with its own tools.
                "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
                "clientInfo": {"name": CLIENT_NAME, "title": CLIENT_TITLE, "version": CLIENT_VERSION},
            },
        )
        return self._peer.running

    def _request(self, method: str, params: JsonObject) -> int:
        """Send a request and return its id; 0 when the program is gone."""
        try:
            return self._peer.request(method, params)
        except OSError as error:
            self._lost(error)
            return 0

    def _notify(self, method: str, params: JsonObject) -> None:
        try:
            self._peer.notify(method, params)
        except OSError as error:
            self._lost(error)

    def _respond(self, identifier: object, result: JsonObject) -> None:
        try:
            self._peer.respond(identifier, result)
        except OSError as error:
            self._lost(error)

    def _refuse(self, identifier: object, code: int, message: str) -> None:
        try:
            self._peer.refuse(identifier, code, message)
        except OSError as error:
            self._lost(error)

    def _lost(self, error: OSError) -> None:
        self.close()
        self._notice(f"{self._label} stopped responding: {error}", error=True)

    def _advertised(self, capability: str) -> bool:
        """Whether the agent named a session capability, such as resuming or taking instructions."""
        return mapping(self._capabilities.get("sessionCapabilities")).get(capability) is not None

    def _open(self) -> None:
        """Open the conversation's session in the running program: a new one, or the one to carry on."""
        launch: Launch | None = self._launch
        if launch is None or not self._initialized or self._ready or self._opening or self.signing_in:
            return
        servers: list[object] = []
        server: McpServer
        for server in launch.servers:
            variables: list[object] = []
            name: str
            value: str
            for name, value in server.env.items():
                variables.append({"name": name, "value": value})
            servers.append(
                {"name": server.name, "command": server.command, "args": list(server.args), "env": variables}
            )
        params: JsonObject = {"cwd": launch.cwd, "mcpServers": servers}
        method: str = "session/new"
        if self._session and self._advertised("resume"):
            method = "session/resume"
        elif self._session and self._capabilities.get("loadSession") is True:
            method = "session/load"
        elif self._session:
            self._session = ""
            self._instructed = False
            self._notice(f"{self._label} cannot reopen earlier conversations, so this chat starts a new one.")
        if method != "session/new":
            params["sessionId"] = self._session
        if launch.system_prompt and self._advertised("systemPrompt"):
            params["systemPrompt"] = {"mode": "append", "content": [{"type": "text", "text": launch.system_prompt}]}
            # A new session takes its instructions here instead of with its first message.
            self._instructed = True
        self._opening = True
        self._replaying = method == "session/load"
        self._request(method, params)

    def _flush(self) -> None:
        """Send the waiting message once the session is open and no turn is running."""
        launch: Launch | None = self._launch
        waiting: Waiting | None = self._input
        if launch is None or waiting is None or not self._ready or self._prompt:
            return
        self._input = None
        blocks: list[object] = []
        if not self._instructed and launch.system_prompt:
            blocks.append({"type": "text", "text": f"<app-instructions>\n{launch.system_prompt}\n</app-instructions>"})
        self._instructed = True
        blocks.append({"type": "text", "text": plain(waiting[0], waiting[1])})
        shown: list[Attachment] = pictures(waiting[1])
        if shown and mapping(self._capabilities.get("promptCapabilities")).get("image") is True:
            picture: Attachment
            for picture in shown:
                blocks.append({"type": "image", "data": picture.data, "mimeType": picture.media_type})
        elif shown:
            self._notice(f"{self._label} does not take pictures here; they were left out.")
        self._prompt = self._request("session/prompt", {"sessionId": self._session, "prompt": blocks})

    def _authenticate(self) -> None:
        self._login_pending = False
        method: str = self._auth_method()
        if not method:
            self.signing_in = False
            self._notice(f"{self._label} did not offer a way to sign in from here. {self._sign_in_hint}")
            # Signing in outside this app shows as a session that opens.
            self._open()
            return
        self._notice(f"Finish signing in to {self._account_name} in your browser. This chat updates when you are done.")
        self._request("authenticate", {"methodId": method})

    def _auth_method(self) -> str:
        """The sign-in method to ask for: the browser sign-in, else the first the agent runs itself."""
        usable: list[str] = []
        plain_methods: list[str] = []
        method: JsonObject
        for method in self._methods:
            identifier: str = text(method.get("id"))
            # A "terminal" method means running the program in a console, which authenticate cannot do.
            if not identifier or method.get("type") == "terminal":
                continue
            if identifier == PREFERRED_AUTH:
                return identifier
            usable.append(identifier)
            if "api-key" not in identifier and "terminal" not in identifier:
                plain_methods.append(identifier)
        if plain_methods:
            return plain_methods[0]
        return usable[0] if usable else ""

    def _choose(self, setting: Setting, value: str) -> None:
        """Remember a choice and make it in the open session.

        Empty or "default" leaves the choice to the assistant: nothing is asked for, except that a session
        which was switched goes back to what it opened with. A value the agent itself calls "default" is
        asked for like any other.
        """
        self._chosen[setting] = value
        select: Select | None = self._selects.get(setting)
        if value and select is not None and select.offers(value):
            self._change(setting, value)
        elif value in ("", "default"):
            self._change(setting, self._initial.get(setting, ""))

    def _change(self, setting: Setting, value: str) -> None:
        """Ask the open session for one of the values it offers; anything else is ignored."""
        select: Select | None = self._selects.get(setting)
        if not self._ready or select is None or select.current == value or not select.offers(value):
            return
        identifier: int = 0
        if select.config:
            identifier = self._request(
                "session/set_config_option", {"sessionId": self._session, "configId": select.config, "value": value}
            )
        elif setting == "model":
            identifier = self._request("session/set_model", {"sessionId": self._session, "modelId": value})
        elif setting == "mode":
            identifier = self._request("session/set_mode", {"sessionId": self._session, "modeId": value})
        if identifier:
            self._changes[identifier] = (setting, value)

    def _configure(self, result: JsonObject) -> None:
        """Read what a session offers: config options, else the older `models` and `modes` fields."""
        found: dict[Setting, Select] = _selects(result.get("configOptions"))
        models: Select | None = _listed(result.get("models"), "currentModelId", "availableModels", "modelId")
        modes: Select | None = _listed(result.get("modes"), "currentModeId", "availableModes", "id")
        if models is not None:
            found.setdefault("model", models)
        if modes is not None:
            found.setdefault("mode", modes)
        if found:
            self._selects = found
        self._publish()

    def _reconfigure(self, value: object) -> None:
        """Take a new list of config options; choices from the older fields stay as they are."""
        kept: dict[Setting, Select] = {}
        setting: Setting
        for setting in _ALL_SETTINGS:
            select: Select | None = self._selects.get(setting)
            if select is not None and not select.config:
                kept[setting] = select
        kept.update(_selects(value))
        self._selects = kept
        self._publish()

    def _selected(self, setting: Setting, value: str) -> None:
        select: Select | None = self._selects.get(setting)
        if select is not None:
            self._selects[setting] = replace(select, current=value)
        self._publish()

    def _publish(self) -> None:
        """Show the session's models and the one in use as the panel reads them."""
        select: Select | None = self._selects.get("model")
        if select is None:
            return
        models: list[ModelChoice] = [ModelChoice("default", "Default", f"Use your {self._label} settings", ())]
        option: Option
        for option in select.options:
            models.append(ModelChoice(option[0], option[1], option[2], ()))
        self.models = models
        self.model = select.current

    def _apply_choices(self) -> None:
        """Make the saved choices in a session that has just opened."""
        setting: Setting
        for setting in _ALL_SETTINGS:
            if self._chosen[setting]:
                self._change(setting, self._chosen[setting])

    def _handle(self, message: JsonObject) -> None:
        method: str = text(message.get("method"))
        if method:
            params: JsonObject = mapping(message.get("params"))
            if "id" in message:
                self._asked(message.get("id"), method, params)
            elif method == "session/update":
                self._update(params)
            elif method == "$/cancel_request":
                self._withdrawn(params.get("requestId"))
            return
        identifier: object = message.get("id")
        asked: str = self._peer.answered(identifier)
        if not asked or isinstance(identifier, bool) or not isinstance(identifier, int):
            return
        if isinstance(message.get("error"), dict):
            self._failed(asked, identifier, mapping(message.get("error")))
        else:
            self._answered(asked, identifier, mapping(message.get("result")))

    def _answered(self, asked: str, identifier: int, result: JsonObject) -> None:
        """The agent's answer to one of this session's requests."""
        if asked == "initialize":
            self._hello(result)
        elif asked in _SESSION_METHODS:
            self._opened(asked, result)
        elif asked == "authenticate":
            self.signing_in = False
            self._open()
        elif asked == "session/prompt":
            if identifier == self._prompt:
                self._finished(text(result.get("stopReason")))
        elif asked in _CHANGE_METHODS:
            change: tuple[Setting, str] | None = self._changes.pop(identifier, None)
            if change is not None:
                self._selected(change[0], change[1])
            if isinstance(result.get("configOptions"), list):
                self._reconfigure(result.get("configOptions"))
        elif asked == "logout":
            self.account = Account(signed_in=False)
            self._ready = False
            self._session = ""
            self._instructed = False
            self._notice(f"Signed out of {self._account_name}.")

    def _hello(self, result: JsonObject) -> None:
        """The handshake's answer: what the agent can do and how it signs in."""
        version: object = result.get("protocolVersion")
        if isinstance(version, int) and not isinstance(version, bool) and version != PROTOCOL_VERSION:
            self.close()
            self._notice(f"{self._label} uses a protocol version this app does not support ({version}).", error=True)
            return
        self._initialized = True
        self._capabilities = mapping(result.get("agentCapabilities"))
        self._methods = []
        method: object
        for method in items(result.get("authMethods")):
            self._methods.append(mapping(method))
        self.version = text(mapping(result.get("agentInfo")).get("version")) or self.version
        if self._login_pending:
            self._authenticate()
        else:
            self._open()

    def _opened(self, asked: str, result: JsonObject) -> None:
        self._opening = False
        self._replaying = False
        if asked == "session/new":
            self._session = text(result.get("sessionId"))
        if not self._session:
            self._input = None
            self._notice(f"{self._label} did not return a conversation ID.", error=True)
            return
        self._ready = True
        self.account = Account(signed_in=True)
        self._configure(result)
        self._initial = {}
        setting: Setting
        for setting in _ALL_SETTINGS:
            select: Select | None = self._selects.get(setting)
            if select is not None:
                self._initial[setting] = select.current
        self._apply_choices()
        self._flush()

    def _failed(self, asked: str, identifier: int, error: JsonObject) -> None:
        """The agent refused one of this session's requests."""
        code: object = error.get("code")
        detail: str = text(error.get("message")) or "the request failed"
        if asked == "initialize":
            self.close()
            self._notice(f"{self._label}: {detail}", error=True)
        elif asked in _SESSION_METHODS:
            self._opening = False
            self._replaying = False
            if code == AUTH_REQUIRED:
                # Nobody is signed in: the panel shows its sign-in button, and a waiting message says why.
                self.account = Account(signed_in=False)
                if self._input is not None:
                    self._input = None
                    self._notice(f"Sign in to {self._account_name} to start.", error=True)
            elif asked != "session/new":
                self._session = ""
                self._instructed = False
                self._notice("The earlier conversation could not be reopened, so this message starts a new one.")
                self._open()
            else:
                self._input = None
                self._notice(f"{self._label}: {detail}", error=True)
        elif asked == "authenticate":
            self.signing_in = False
            self._input = None
            self._notice(f"Sign-in did not finish: {detail}", error=True)
        elif asked == "session/prompt":
            if identifier != self._prompt:
                return
            stopped: bool = bool(self._stop_requested)
            self._end_turn()
            if code == AUTH_REQUIRED:
                self.account = Account(signed_in=False)
            if stopped:
                # The user stopped the turn; how the agent reports that is not an error to show.
                self._notice("Stopped.")
            else:
                self._notice(f"{self._label}: {detail}", error=True)
            self._after_turn()
        else:
            self._changes.pop(identifier, None)
            self._notice(f"{self._label}: {detail}", error=True)

    def _finished(self, reason: str) -> None:
        """The turn's prompt was answered; say why it stopped when that is not the usual end."""
        stopped: bool = bool(self._stop_requested)
        self._end_turn()
        if stopped or reason == "cancelled":
            self._notice("Stopped.")
        elif reason == "max_tokens":
            self._notice("The reply was cut off at the length limit.")
        elif reason == "max_turn_requests":
            self._notice(f"{self._label} stopped after its step limit.")
        elif reason == "refusal":
            self._notice(f"{self._label} declined to answer.")
        self._after_turn()

    def _end_turn(self) -> None:
        self._prompt = 0
        self._stop_requested = 0.0
        self._asks.clear()
        self._calls.clear()
        self._shown.clear()
        self._text = None
        self._message = ""
        self._plan = None
        self.transcript.finish_turn()

    def _after_turn(self) -> None:
        if self._relaunch:
            self.relaunch()

    def _exited(self, code: int) -> None:
        busy: bool = bool(self._prompt) or self._input is not None
        details: str = self._peer.errors()
        self.close()
        if busy or code != 0:
            message: str = f"{self._label} exited (code {code})."
            self._notice(message + ("\n" + details if details else ""), error=True)

    def _update(self, params: JsonObject) -> None:
        """One session/update notification: text, a tool call, a plan, or a changed setting."""
        session: str = text(params.get("sessionId"))
        if self._replaying or not self._session or (session and session != self._session):
            return
        update: JsonObject = mapping(params.get("update"))
        kind: object = update.get("sessionUpdate")
        if kind == "current_mode_update":
            self._selected("mode", text(update.get("currentModeId")))
        elif kind == "config_option_update":
            self._reconfigure(update.get("configOptions"))
        elif not self._prompt:
            # A reply is only written while a turn runs.
            return
        elif kind == "agent_message_chunk":
            self._write(update)
        elif kind == "agent_thought_chunk":
            self.transcript.thinking = True
        elif kind in ("tool_call", "tool_call_update"):
            self._tool(update)
        elif kind == "plan":
            self._planned(update.get("entries"))

    def _write(self, update: JsonObject) -> None:
        """Add streamed text to the entry being written, or start a new one."""
        content: JsonObject = mapping(update.get("content"))
        chunk: str = text(content.get("text")) if content.get("type") == "text" else ""
        if not chunk:
            return
        message: str = text(update.get("messageId"))
        entry: AssistantText | None = self._text
        if entry is None or (message and self._message and message != self._message):
            entry = self.transcript.add_text()
            self._text = entry
        self._message = message or self._message
        entry.text += chunk
        self.transcript.thinking = False

    def _known(self, call: JsonObject) -> JsonObject:
        """What has been said so far about a tool call, with what this message adds or changes."""
        identifier: str = text(call.get("toolCallId"))
        merged: JsonObject = dict(self._calls.get(identifier, {}))
        key: str
        for key in _REMEMBERED:
            if call.get(key) is not None:
                merged[key] = call[key]
        if identifier:
            self._calls[identifier] = merged
        return merged

    def _servers(self) -> tuple[list[str], frozenset[ToolName]]:
        """This app's MCP server names, and its tools that need no approval."""
        names: list[str] = []
        launch: Launch | None = self._launch
        if launch is None:
            return names, frozenset()
        server: McpServer
        for server in launch.servers:
            names.append(server.name)
        return names, launch.trusted_tools

    def _named(self, call: JsonObject, tool: ToolName | None) -> tuple[str, JsonObject]:
        """How the panel names a tool call, and the input it shows for it."""
        raw: JsonObject = mapping(call.get("rawInput"))
        if tool is not None:
            return f"mcp__{tool[0]}__{tool[1]}", raw
        name: str = KINDS.get(text(call.get("kind")), "Tool")
        command: object = raw.get("command")
        if isinstance(command, str) and command:
            return name, {"command": command}
        title: str = text(call.get("title"))
        return name, {"description": title} if title else {}

    def _tool(self, update: JsonObject) -> None:
        """A tool call was announced or has changed."""
        identifier: str = text(update.get("toolCallId"))
        if not identifier:
            return
        first: bool = identifier not in self._shown
        self._shown.add(identifier)
        call: JsonObject = self._known(update)
        names: list[str]
        trusted: frozenset[ToolName]
        names, trusted = self._servers()
        name: str
        tool_input: JsonObject
        name, tool_input = self._named(call, identify(call, names, trusted))
        # Another run of the program may count its calls from the start again.
        entry: ToolCall = self.transcript.tool(f"{self._peer.generation}:{identifier}", name)
        entry.name = name
        if tool_input:
            entry.input = tool_input
        status: object = call.get("status")
        entry.status = "error" if status == "failed" else "done" if status == "completed" else "running"
        result: str = _result(update)
        if result:
            entry.result = result
        if first:
            # Text written after a tool call is a new piece of the reply.
            self._text = None
            self.transcript.thinking = False

    def _planned(self, entries: object) -> None:
        """Show the agent's plan as a short list, rewritten in place when it changes."""
        lines: list[str] = []
        entry: object
        for entry in items(entries):
            data: JsonObject = mapping(entry)
            content: str = " ".join(text(data.get("content")).split())
            if content:
                lines.append("- " + content + (" ✓" if data.get("status") == "completed" else ""))
        if not lines:
            return
        if self._plan is None:
            self._plan = self.transcript.add_text(streaming=False)
            self._text = None
        self._plan.text = "\n".join(lines)

    def _asked(self, identifier: object, method: str, params: JsonObject) -> None:
        """A request from the agent: only permission to run a tool is answered."""
        if method != "session/request_permission":
            # Files and terminals are the agent's own business; this client offered neither.
            self._refuse(identifier, METHOD_NOT_FOUND, "Not supported by this app.")
            return
        session: str = text(params.get("sessionId"))
        if not self._prompt or self._stop_requested or (session and session != self._session):
            # No turn is running, or it is being stopped: nothing may be allowed now.
            self._respond(identifier, {"outcome": {"outcome": "cancelled"}})
            return
        call: JsonObject = self._known(mapping(params.get("toolCall")))
        options: list[JsonObject] = []
        option: object
        for option in items(params.get("options")):
            options.append(mapping(option))
        names: list[str]
        trusted: frozenset[ToolName]
        names, trusted = self._servers()
        tool: ToolName | None = identify(call, names, trusted)
        if tool is not None and (is_trusted(trusted, tool[0], tool[1]) or tool in self._allowed):
            allowed: str = _option(options, ("allow_once", "allow_always"))
            if allowed:
                self._respond(identifier, {"outcome": {"outcome": "selected", "optionId": allowed}})
                return
        key: str = json.dumps(identifier)
        self._asks[key] = _Ask(identifier, tuple(options), tool)
        name: str
        tool_input: JsonObject
        name, tool_input = self._named(call, tool)
        self.transcript.add_approval(key, name, tool_input, text(call.get("title")))
        self._text = None

    def _withdrawn(self, identifier: object) -> None:
        """The agent took back one of its requests ($/cancel_request)."""
        key: str = json.dumps(identifier)
        ask: _Ask | None = self._asks.pop(key, None)
        if ask is None:
            return
        approval: Approval | None = self.transcript.approval(key)
        if approval is not None and approval.status == "pending":
            approval.status = "cancelled"
        self._refuse(ask.identifier, REQUEST_CANCELLED, "Request cancelled")

    def _cancel_asks(self) -> None:
        """Answer every waiting permission request as cancelled."""
        waiting: list[tuple[str, _Ask]] = list(self._asks.items())
        self._asks.clear()
        key: str
        ask: _Ask
        for key, ask in waiting:
            approval: Approval | None = self.transcript.approval(key)
            if approval is not None and approval.status == "pending":
                approval.status = "cancelled"
            self._respond(ask.identifier, {"outcome": {"outcome": "cancelled"}})
