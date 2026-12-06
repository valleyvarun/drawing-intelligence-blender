"""A Codex conversation: Codex's own app-server, driven over its standard input and output.

`codex app-server --listen stdio://` speaks JSON-RPC as one JSON object per line (without the "jsonrpc"
field), the way Codex's editor extension drives it. The handshake names this app; `account/read` and
`model/list` say who is signed in and which models that account is offered. A conversation is a thread
(`thread/start`, or `thread/resume` for one from History) and each message a turn (`turn/start`). The reply
arrives as item notifications: text as it is written, and the commands, file edits, and MCP tool calls Codex
makes. Codex asks before it does what its sandbox does not allow and before MCP tools that change something;
those requests become approval prompts in the transcript, except for the app's own tools that need none.
Sign-in is Codex's own (`account/login/start` opens the browser); no key or token passes through this app.

The process's reader threads only queue lines; everything here changes on the caller's thread, in poll().
Pure Python, without Blender.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import tempfile
import time
import webbrowser
from collections.abc import Callable, Sequence
from pathlib import Path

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
    effort_choices,
    effort_for_turn,
    is_trusted,
)
from .transcript import (
    Approval,
    AssistantText,
    JsonObject,
    ToolCall,
    Transcript,
    items,
    mapping,
    result_text,
    text,
    tool_label,
)

__all__: list[str] = ["MODES", "CodexSession", "server_arguments"]

# Permission modes offered in the panel: Codex's sandbox reads only, or may also write in the working folder.
MODES: tuple[Choice, ...] = (("default", "Ask before edits"), ("acceptEdits", "Edit workspace files"))
# Seconds Codex waits for an MCP server to start.
SERVER_TIMEOUT: int = 30
# Said when Codex asks for a kind of answer the panel has no form for.
UNSUPPORTED: str = "Codex asked for something this panel cannot show. Ask it to continue in chat."
# A version number such as 0.157.0 in the name Codex gives itself.
_VERSION: re.Pattern[str] = re.compile(r"\d+\.\d+\.\d+")
# The tool's name in Codex's question: Allow the blender MCP server to run tool "execute_python"?
_ASKED_TOOL: re.Pattern[str] = re.compile(r'tool "([^"]+)"')
# Where a camel-case word such as contextCompaction splits into words.
_WORD_START: re.Pattern[str] = re.compile(r"(?<!^)(?=[A-Z])")
# File extensions of the pictures written for Codex, by media type.
_PICTURE_TYPES: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
# Codex's MCP server states in the words Claude Code uses, which the panel knows.
_SERVER_STATES: dict[str, str] = {
    "ready": "connected",
    "starting": "pending",
    "failed": "failed",
    "cancelled": "failed",
}
# Names of Codex's own kinds of work, as the panel shows them.
_ITEM_NAMES: dict[str, str] = {
    "commandExecution": "Run command",
    "fileChange": "Edit files",
    "webSearch": "Search the web",
    "imageView": "View image",
}


def _quoted(value: str) -> str:
    """A TOML basic string; JSON writes a string the same way, except for the delete character."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def server_arguments(servers: Sequence[McpServer]) -> list[str]:
    """Command-line settings that give Codex each MCP server: `-c mcp_servers.<name>={…}`, the value in TOML."""
    arguments: list[str] = []
    server: McpServer
    for server in servers:
        values: list[str] = []
        value: str
        for value in server.args:
            values.append(_quoted(value))
        pairs: list[str] = []
        key: str
        for key, value in server.env.items():
            pairs.append(f"{_quoted(key)}={_quoted(value)}")
        table: str = (
            f"{{command={_quoted(server.command)},args=[{','.join(values)}],env={{{','.join(pairs)}}},"
            f"enabled=true,startup_timeout_sec={SERVER_TIMEOUT}}}"
        )
        arguments += ["-c", f"mcp_servers.{server.name}={table}"]
    return arguments


def _plan(account: JsonObject) -> str:
    """'ChatGPT Plus' from Codex's account: its plan, or that an API key is in use."""
    if account.get("type") == "apiKey":
        return "API key"
    plan: str = text(account.get("planType"))
    if not plan or plan == "unknown":
        return ""
    return "ChatGPT " + plan.replace("_", " ").title()


def _models(value: object) -> list[ModelChoice]:
    """The models Codex offers this account, after "Default", which follows Codex's own settings."""
    choices: list[ModelChoice] = [ModelChoice("default", "Default", "Use your Codex settings", ())]
    entry: object
    for entry in items(value):
        data: JsonObject = mapping(entry)
        name: str = text(data.get("model"))
        if not name or data.get("hidden") is True:
            continue
        efforts: list[str] = []
        option: object
        for option in items(data.get("supportedReasoningEfforts")):
            level: str = text(mapping(option).get("reasoningEffort"))
            if level and level not in efforts:
                efforts.append(level)
        choices.append(
            ModelChoice(
                name,
                text(data.get("displayName")) or name,
                text(data.get("description")),
                tuple(efforts),
                resolved=name,
                default=data.get("isDefault") is True,
                default_effort=text(data.get("defaultReasoningEffort")),
            )
        )
    return choices


def _words(kind: str) -> str:
    """'Context compaction' from an item kind such as contextCompaction."""
    return _WORD_START.sub(" ", kind).capitalize()


def _changed_paths(value: object) -> str:
    """The files a file change touches, in one line."""
    paths: list[str] = []
    change: object
    for change in items(value):
        path: str = text(mapping(change).get("path"))
        if path:
            paths.append(path)
    return ", ".join(paths)


class CodexSession:
    """One chat with Codex. Call poll() regularly on the thread that owns the transcript."""

    def __init__(self, prepare: Callable[[], Launch], open_url: Callable[[str], object] = webbrowser.open) -> None:
        self._prepare: Callable[[], Launch] = prepare
        # Opens the sign-in page; tests pass their own so no browser opens.
        self._open_url: Callable[[str], object] = open_url
        self.transcript: Transcript = Transcript()
        # The model answering, as Codex names it (for example gpt-5.1-codex).
        self.model: str = ""
        self.version: str = ""
        # Codex could not be found; the panel offers to locate it.
        self.missing_cli: bool = False
        self.account: Account = Account()
        self.models: list[ModelChoice] = []
        self.signing_in: bool = False
        # Files and app context waiting to go with the next message.
        self.attachments: list[Attachment] = []
        # MCP servers as Codex reports them once a conversation starts, by name: "connected", "pending", "failed".
        self.servers: dict[str, str] = {}
        self._peer: Peer = Peer("codex", versioned=False)
        self._launch: Launch | None = None
        # The model, permission mode, and effort for the next turn; an empty model or effort follows Codex's settings.
        self._chosen: str = ""
        self._mode: str = ""
        self._effort: str = ""
        # The effort Codex reports for the conversation.
        self._reported_effort: str = ""
        # Codex's thread (conversation) and running turn.
        self._thread: str = ""
        self._turn: str = ""
        # The turn that ended last, so a late answer naming it is not taken for a running one.
        self._finished: str = ""
        # A message waiting for the handshake, the thread, or its turn id.
        self._input: list[JsonObject] | None = None
        self._initialized: bool = False
        self._thread_ready: bool = False
        self._thread_starting: bool = False
        # When an interrupt was asked for, on the monotonic clock (0: none).
        self._stop_requested: float = 0.0
        # A sign-in waits for the handshake to finish.
        self._login_pending: bool = False
        # Codex restarts with new launch settings once the current turn ends.
        self._relaunch: bool = False
        # The model and effort the thread was opened with: what Codex's own settings name for a new thread, or
        # what an earlier conversation was left with. "Default" in the panel means these.
        self._opened_model: str = ""
        self._opened_effort: str = ""
        # The last model a turn named. Codex keeps a turn's model for later turns, so going back to "Default"
        # names the opened model again.
        self._sent_model: str = ""
        self._told_fallback: bool = False
        # The last failure shown for the running turn, so its end does not repeat it.
        self._failure: str = ""
        # Approval prompt key -> the id of Codex's request, as Codex sent it.
        self._approvals: dict[str, object] = {}
        # Keys of the prompts that are about an MCP tool -> its server and name.
        self._tool_approvals: dict[str, ToolName] = {}
        # MCP tools the user allowed for the rest of this chat.
        self._allowed: set[ToolName] = set()
        # Item id -> the text or tool call it is shown as.
        self._texts: dict[str, AssistantText] = {}
        self._calls: dict[str, ToolCall] = {}
        # Folder of the pictures written for Codex to read, and how many were written.
        self._folder: str = ""
        self._pictures: int = 0

    @property
    def running(self) -> bool:
        return self._peer.running

    @property
    def status(self) -> Status:
        if self._stop_requested:
            return "stopping"
        if self.transcript.pending():
            return "waiting"
        if self._input is not None:
            return "starting"
        if self._turn:
            return "working"
        return "idle"

    @property
    def conversation_id(self) -> str:
        """Codex's thread id for this conversation; empty until it has one."""
        return self._thread

    @property
    def mode(self) -> str:
        """The permission mode in use; empty until Codex was started."""
        return self._mode

    @property
    def modes(self) -> tuple[Choice, ...]:
        return MODES

    @property
    def effort(self) -> str:
        """The effort Codex reports for this conversation; empty before it has one."""
        return self._reported_effort

    def efforts(self, chosen: str) -> tuple[Choice, ...]:
        """Effort levels of the chosen model, as Codex lists them."""
        return effort_choices(self.models, chosen, self.model)

    def warm(self) -> None:
        """Start Codex ahead of the first message: no model is called; the account and model list fill in."""
        self._start(quiet=True)

    def attach(self, attachment: Attachment) -> None:
        """Add a file or context to the next message."""
        if len(self.attachments) >= MAX_ATTACHMENTS:
            raise AttachmentError(f"A message can carry {MAX_ATTACHMENTS} attachments at most")
        self.attachments.append(attachment)

    def detach(self, index: int) -> None:
        if 0 <= index < len(self.attachments):
            del self.attachments[index]

    def send(self, message: str) -> None:
        """Send a user message with any attachments, starting Codex first when needed."""
        value: str = message.strip()
        attached: list[Attachment] = self.attachments
        if self.status != "idle" or (not value and not attached):
            return
        self.attachments = []
        names: list[str] = []
        attachment: Attachment
        for attachment in attached:
            names.append(attachment.name)
        self.transcript.add_user(value, names)
        if not self._start(quiet=False):
            return
        entries: list[JsonObject] = [{"type": "text", "text": plain(value, attached), "text_elements": []}]
        error: OSError | ValueError
        try:
            for attachment in pictures(attached):
                entries.append({"type": "localImage", "path": self._picture(attachment)})
        except (OSError, ValueError) as error:
            self.transcript.add_notice(f"A picture could not be sent: {error}", error=True)
            return
        self._input = entries
        self._continue()

    def relaunch(self) -> None:
        """Restart Codex with the current launch settings, keeping the conversation.

        A running turn finishes first. Settings Codex only reads at start, such as its MCP servers, change
        this way; the next message carries the thread on.
        """
        if not self._peer.running:
            return
        if self.status != "idle":
            self._relaunch = True
            return
        self.close()
        self.warm()

    def interrupt(self) -> None:
        """Stop the current turn; the conversation continues with the next message."""
        if self.status == "idle" or self._stop_requested:
            return
        if not self._turn:
            # Nothing is running yet that Codex could interrupt.
            self.close()
            self.transcript.add_notice("Stopped.")
            return
        self._stop_requested = time.monotonic()
        self._request("turn/interrupt", {"threadId": self._thread, "turnId": self._turn})

    def set_model(self, value: str) -> None:
        """The model for the next turns; "" or "default" follows Codex's settings."""
        self._chosen = "" if value in ("", "default") else value

    def set_mode(self, mode: str) -> None:
        self._mode = mode or "default"

    def set_effort(self, level: str) -> None:
        self._effort = "" if level in ("", "default") else level

    def answer(self, request_id: str, decision: Decision) -> None:
        """Reply to a permission prompt shown in the transcript."""
        approval: Approval | None = self.transcript.approval(request_id)
        if approval is None or approval.status != "pending" or request_id not in self._approvals:
            return
        identifier: object = self._approvals.pop(request_id)
        tool: ToolName | None = self._tool_approvals.pop(request_id, None)
        result: JsonObject
        if tool is not None:
            result = {"action": "decline" if decision == "deny" else "accept", "content": None}
            if decision == "always":
                result["_meta"] = {"persist": "session"}
                if tool[1]:
                    self._allowed.add(tool)
        elif decision == "deny":
            result = {"decision": "decline"}
        else:
            result = {"decision": "acceptForSession" if decision == "always" else "accept"}
        approval.status = "denied" if decision == "deny" else "always" if decision == "always" else "allowed"
        self._respond(identifier, result)

    def reset(self) -> None:
        """Start a new chat: stop Codex and forget the conversation."""
        self.close()
        self.transcript = Transcript()
        self.model = ""
        self._reported_effort = ""
        self._forget_thread()
        self._allowed.clear()
        self.attachments = []

    def resume(self, conversation: str) -> None:
        """Start a new chat that carries on an earlier Codex thread (from History)."""
        self.reset()
        self._thread = conversation

    def close(self) -> None:
        """Stop Codex's process; the conversation can be carried on by the next message."""
        self._peer.close()
        self._initialized = False
        self._thread_ready = False
        self._thread_starting = False
        self._stop_requested = 0.0
        self._login_pending = False
        self._relaunch = False
        self.signing_in = False
        self._input = None
        self._turn = ""
        self._failure = ""
        self._approvals.clear()
        self._tool_approvals.clear()
        self._texts.clear()
        self._calls.clear()
        self.servers = {}
        self.transcript.finish_turn()
        if self._folder:
            shutil.rmtree(self._folder, ignore_errors=True)
            self._folder = ""

    def sign_in(self) -> None:
        """Start Codex's own sign-in, which opens the browser."""
        if self.signing_in or not self._start(quiet=False):
            return
        self.signing_in = True
        self._login_pending = True
        if self._initialized:
            self._begin_login()

    def sign_out(self) -> None:
        """Sign Codex out; editors and terminals using Codex are signed out too."""
        if not self._initialized:
            self.transcript.add_notice("Wait for Codex to connect before signing out.")
            return
        if self.status != "idle":
            self.transcript.add_notice("Stop the current reply before signing out.")
            return
        self._request("account/logout", {})

    def poll(self, budget: int = 400) -> bool:
        """Apply what Codex wrote since the last call; returns whether anything changed."""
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
                # The process was stopped or started again; the rest came from the old one.
                break
        if self._stop_requested and time.monotonic() - self._stop_requested > STOP_GRACE and self._peer.running:
            # Codex ignored the interrupt; stop it, and the next message carries the thread on.
            self.close()
            self.transcript.add_notice("Stopped.")
            changed = True
        return changed

    def _start(self, quiet: bool) -> bool:
        """Start Codex's app-server unless it runs; unless quiet, the transcript says why it could not."""
        if self._peer.running:
            return True
        try:
            launch: Launch = self._prepare()
        except LaunchError as error:
            self.missing_cli = True
            if not quiet:
                self.transcript.add_notice(str(error), error=True)
            return False
        self.missing_cli = False
        # Nothing of an earlier process applies to the new one.
        self.close()
        self._launch = launch
        self._chosen = "" if launch.model in ("", "default") else launch.model
        self._mode = launch.permission_mode or "default"
        self._effort = "" if launch.effort in ("", "default") else launch.effort
        command: list[str] = [*launch.command, "app-server", "--listen", "stdio://", *server_arguments(launch.servers)]
        environment: dict[str, str] = dict(os.environ)
        environment.update(launch.env)
        try:
            os.makedirs(launch.cwd, exist_ok=True)
            self._peer.start(command, launch.cwd, environment)
        except OSError as error:
            if not quiet:
                self.transcript.add_notice(f"Codex could not start: {error}", error=True)
            return False
        self._request(
            "initialize",
            {
                "clientInfo": {"name": CLIENT_NAME, "title": CLIENT_TITLE, "version": CLIENT_VERSION},
                "capabilities": {"experimentalApi": False, "requestAttestation": False},
            },
        )
        return self._peer.running

    def _continue(self) -> None:
        """Take the waiting message one step further: open the thread, then start its turn."""
        launch: Launch | None = self._launch
        if launch is None or not self._initialized or self._input is None or self._thread_starting:
            return
        writes: bool = self._mode == "acceptEdits"
        if not self._thread_ready:
            self._thread_starting = True
            options: JsonObject = {
                "cwd": launch.cwd,
                "approvalPolicy": "on-request",
                "sandbox": "workspace-write" if writes else "read-only",
                "developerInstructions": launch.system_prompt,
            }
            if self._thread:
                options["threadId"] = self._thread
            # No model is named here: the turn names it, and the thread then reports the one it opens with.
            self._request("thread/resume" if self._thread else "thread/start", options)
            return
        policy: JsonObject
        if writes:
            policy = {
                "type": "workspaceWrite",
                "writableRoots": [launch.cwd],
                "networkAccess": False,
                "excludeTmpdirEnvVar": False,
                "excludeSlashTmp": False,
            }
        else:
            policy = {"type": "readOnly", "networkAccess": False}
        parameters: JsonObject = {
            "threadId": self._thread,
            "input": self._input,
            "approvalPolicy": "on-request",
            "sandboxPolicy": policy,
        }
        model: str = self._model_for_turn()
        if model:
            parameters["model"] = model
            self._sent_model = model
            self.model = model
        # A turn's effort stays in force too, so one is always named: the chosen one, else the thread's own,
        # and the model's default where the model does not offer that.
        effort: str = effort_for_turn(self.models, model, self.model, self._effort or self._opened_effort)
        if effort:
            parameters["effort"] = effort
        # The message stays waiting until its turn has an id, so another cannot be sent meanwhile.
        self._request("turn/start", parameters)

    def _model_for_turn(self) -> str:
        """The model to name for the next turn; empty leaves the thread's model in charge."""
        if self._chosen:
            return self._chosen
        # "Default" is what Codex's own settings name (~/.codex/config.toml), which the thread opened with.
        settings: str = self._opened_model
        offered: list[ModelChoice] = []
        fits: bool = False
        choice: ModelChoice
        for choice in self.models:
            if choice.value != "default":
                offered.append(choice)
                fits = fits or choice.value == settings
        if offered and settings and not fits:
            # The settings ask for a model this account is not offered, so every message would fail:
            # the account's own default answers instead, and the chat says so once.
            fallback: ModelChoice = offered[0]
            for choice in offered:
                if choice.default:
                    fallback = choice
                    break
            if not self._told_fallback:
                self._told_fallback = True
                self.transcript.add_notice(
                    f"Your Codex settings ask for {settings}, which this account can't use, so {fallback.label} "
                    "answers instead. Pick a model from the menu to change it."
                )
            return fallback.value
        if settings and self._sent_model and self._sent_model != settings:
            # An earlier turn's model stays in force until another is named.
            return settings
        return ""

    def _picture(self, attachment: Attachment) -> str:
        """A picture attachment as a file Codex can read; raises OSError or ValueError when it cannot be written."""
        if not self._folder:
            self._folder = tempfile.mkdtemp(prefix="drawing-codex-")
        self._pictures += 1
        suffix: str = _PICTURE_TYPES.get(attachment.media_type, ".png")
        path: Path = Path(self._folder) / f"picture-{self._pictures}{suffix}"
        path.write_bytes(base64.b64decode(attachment.data))
        return str(path)

    def _forget_thread(self) -> None:
        self._thread = ""
        self._thread_ready = False
        self._opened_model = ""
        self._opened_effort = ""
        self._sent_model = ""

    def _begin_login(self) -> None:
        self._login_pending = False
        self._request("account/login/start", {"type": "chatgpt"})

    def _ask_account(self) -> None:
        self._request("account/read", {"refreshToken": False})

    def _send(self, write: Callable[[], object]) -> None:
        """Write to Codex; a pipe that broke closes the session and says so."""
        if not self._peer.running:
            # The process ended; poll() reports that when it takes the exit.
            return
        try:
            write()
        except OSError as error:
            self.close()
            self.transcript.add_notice(f"Codex stopped responding: {error}", error=True)

    def _request(self, method: str, params: JsonObject) -> None:
        """Ask Codex for something; its answer arrives in poll(). A method that takes nothing gets {}."""
        self._send(lambda: self._peer.request(method, params))

    def _respond(self, identifier: object, result: JsonObject) -> None:
        self._send(lambda: self._peer.respond(identifier, result))

    def _refuse(self, identifier: object, message: str) -> None:
        self._send(lambda: self._peer.refuse(identifier, -32601, message))

    def _handle(self, message: JsonObject) -> None:
        method: str = text(message.get("method"))
        if method:
            params: JsonObject = mapping(message.get("params"))
            if "id" in message:
                self._asked(message.get("id"), method, params)
            else:
                self._notified(method, params)
            return
        asked: str = self._peer.answered(message.get("id"))
        if not asked:
            return
        error: object = message.get("error")
        if isinstance(error, dict):
            self._failed(asked, text(mapping(error).get("message")))
        else:
            self._replied(asked, mapping(message.get("result")))

    def _failed(self, method: str, detail: str) -> None:
        """Codex answered one of this session's requests with an error."""
        if method == "thread/resume":
            # The thread is gone or belongs to another account: the message goes to a new one.
            self._forget_thread()
            self._thread_starting = False
            self.transcript.add_notice(
                "The earlier conversation could not be reopened, so this message starts a new one."
            )
            self._continue()
            return
        if method == "turn/interrupt":
            # The turn ended first; otherwise the grace period stops Codex.
            return
        self.transcript.add_notice("Codex: " + (detail or "the request failed"), error=True)
        if method == "initialize":
            self.close()
        elif method == "account/login/start":
            self.signing_in = False
        elif method == "turn/start" or method.startswith("thread/"):
            self._input = None
            self._turn = ""
            self._thread_starting = False

    def _replied(self, method: str, result: JsonObject) -> None:
        """Codex answered one of this session's requests."""
        if method == "initialize":
            self._initialized = True
            agent: str = text(result.get("userAgent"))
            found: re.Match[str] | None = _VERSION.search(agent)
            self.version = found.group(0) if found is not None else agent
            self._send(lambda: self._peer.notify("initialized", {}))
            self._ask_account()
            self._request("model/list", {})
            if self._login_pending:
                self._begin_login()
            self._continue()
        elif method == "account/read":
            account: JsonObject = mapping(result.get("account"))
            # Codex set up for another provider needs no OpenAI sign-in.
            signed: bool = isinstance(result.get("account"), dict) or result.get("requiresOpenaiAuth") is False
            self.account = Account(text(account.get("email")), _plan(account), signed)
        elif method == "model/list":
            self.models = _models(result.get("data"))
        elif method in ("thread/start", "thread/resume"):
            self._thread = text(mapping(result.get("thread")).get("id"))
            self.model = text(result.get("model")) or self.model
            self._opened_model = text(result.get("model"))
            self._opened_effort = text(result.get("reasoningEffort"))
            self._reported_effort = self._opened_effort
            self._sent_model = ""
            self._thread_ready = bool(self._thread)
            self._thread_starting = False
            if self._thread_ready:
                self._continue()
            else:
                self._input = None
                self.transcript.add_notice("Codex did not return a conversation ID.", error=True)
        elif method == "turn/start":
            self._input = None
            turn: str = text(mapping(result.get("turn")).get("id"))
            if turn and turn != self._finished:
                self._turn = turn
        elif method == "account/login/start":
            self._login_started(text(result.get("authUrl")))
        elif method == "account/logout":
            self.account = Account(signed_in=False)
            self._forget_thread()
            self.transcript.add_notice("Signed out of ChatGPT.")

    def _login_started(self, url: str) -> None:
        """Codex is waiting for the sign-in at this address: open it in the browser."""
        if not url.startswith(("https://", "http://")):
            self.signing_in = False
            self.transcript.add_notice("Codex did not give a sign-in page to open.", error=True)
            return
        opened: object = False
        try:
            opened = self._open_url(url)
        except (OSError, webbrowser.Error):
            pass
        if opened is False:
            self.transcript.add_notice("Open this link to sign in: " + url)
        self.transcript.add_notice("Finish signing in to ChatGPT in your browser. This chat updates when you are done.")

    def _notified(self, method: str, data: JsonObject) -> None:
        """Something happened in Codex: progress of the turn, the account, or an MCP server."""
        thread: str = text(data.get("threadId"))
        if thread and self._thread and thread != self._thread:
            return
        if method == "turn/started":
            self._input = None
            self._turn = text(mapping(data.get("turn")).get("id"))
            self._failure = ""
        elif method == "turn/completed":
            self._turn_completed(mapping(data.get("turn")))
        elif method in ("item/agentMessage/delta", "item/plan/delta"):
            self._text(text(data.get("itemId"))).text += text(data.get("delta"))
        elif method == "item/started":
            self._item(mapping(data.get("item")), completed=False)
        elif method == "item/completed":
            self._item(mapping(data.get("item")), completed=True)
        elif method == "error":
            if data.get("willRetry") is not True:
                self._fail(text(mapping(data.get("error")).get("message")))
        elif method == "account/login/completed":
            self.signing_in = False
            if data.get("success") is False:
                self.transcript.add_notice("Sign-in did not finish: " + text(data.get("error")), error=True)
            self._ask_account()
            self._request("model/list", {})
        elif method == "account/updated":
            self._ask_account()
        elif method == "mcpServer/startupStatus/updated":
            name: str = text(data.get("name"))
            if name:
                state: str = text(data.get("status"))
                self.servers[name] = _SERVER_STATES.get(state, state)
        elif method == "serverRequest/resolved":
            self._resolved(json.dumps(data.get("requestId")))
        elif method == "model/rerouted":
            self.model = text(data.get("toModel")) or self.model
        elif method == "thread/settings/updated":
            settings: JsonObject = mapping(data.get("threadSettings"))
            self.model = text(settings.get("model")) or self.model
            self._reported_effort = text(settings.get("effort")) or self._reported_effort

    def _fail(self, detail: str) -> None:
        """Say once why the running turn failed."""
        message: str = detail or "the turn ended with an error"
        if message != self._failure:
            self._failure = message
            self.transcript.add_notice("Codex: " + message, error=True)

    def _turn_completed(self, turn: JsonObject) -> None:
        status: str = text(turn.get("status"))
        failure: JsonObject = mapping(turn.get("error"))
        if status == "failed":
            self._fail(text(failure.get("message")))
            if failure.get("codexErrorInfo") == "unauthorized":
                # Show the sign-in option if the account was signed out or expired.
                self._ask_account()
        elif status == "interrupted":
            self.transcript.add_notice("Stopped.")
        self._finished = text(turn.get("id")) or self._turn
        self._input = None
        self._turn = ""
        self._failure = ""
        self._stop_requested = 0.0
        self.transcript.finish_turn()
        self._approvals.clear()
        self._tool_approvals.clear()
        # An item never outlives its turn.
        self._texts.clear()
        self._calls.clear()
        if self._relaunch:
            self.relaunch()

    def _resolved(self, key: str) -> None:
        """Codex no longer waits for an answer, as when the turn was interrupted."""
        self._approvals.pop(key, None)
        self._tool_approvals.pop(key, None)
        approval: Approval | None = self.transcript.approval(key)
        if approval is not None and approval.status == "pending":
            approval.status = "cancelled"

    def _text(self, item_id: str) -> AssistantText:
        """The text shown for a message item, added to the transcript the first time it is seen."""
        entry: AssistantText | None = self._texts.get(item_id)
        if entry is None:
            entry = self.transcript.add_text()
            self._texts[item_id] = entry
        self.transcript.thinking = False
        return entry

    def _item(self, item: JsonObject, completed: bool) -> None:
        """One piece of Codex's turn began or ended: text, reasoning, or something it did."""
        kind: str = text(item.get("type"))
        item_id: str = text(item.get("id"))
        if kind in ("agentMessage", "plan"):
            entry: AssistantText = self._text(item_id)
            # A message begins empty and fills by deltas; when it ends, its whole text is here.
            entry.text = text(item.get("text")) or entry.text
            entry.streaming = not completed
            return
        if kind == "reasoning":
            self.transcript.thinking = not completed
            return
        if kind in ("userMessage", "hookPrompt"):
            return
        call: ToolCall | None = self._calls.get(item_id)
        if call is None:
            name: str = _ITEM_NAMES.get(kind) or text(item.get("tool")) or _words(kind)
            if kind == "mcpToolCall":
                # Named as Claude Code names MCP tools, which the panel shows as "server · tool".
                name = f"mcp__{text(item.get('server'))}__{text(item.get('tool'))}"
            call = self.transcript.tool(item_id, name)
            self._calls[item_id] = call
        self.transcript.thinking = False
        arguments: object = item.get("arguments")
        if text(item.get("command")):
            call.input = {"command": text(item.get("command"))}
        elif isinstance(arguments, dict):
            call.input = mapping(arguments)
        elif kind == "fileChange":
            call.input = {"description": _changed_paths(item.get("changes"))}
        elif text(item.get("query")):
            call.input = {"query": text(item.get("query"))}
        elif text(item.get("path")):
            call.input = {"path": text(item.get("path"))}
        elif text(item.get("prompt")):
            call.input = {"prompt": text(item.get("prompt"))}
        status: str = text(item.get("status"))
        call.status = "error" if status in ("failed", "declined") else "done" if completed else "running"
        call.result = text(item.get("aggregatedOutput"))
        if kind == "mcpToolCall":
            result: JsonObject = mapping(item.get("result"))
            failure: str = text(mapping(item.get("error")).get("message"))
            call.result = failure or result_text(result.get("content"))
            if failure or result.get("isError") is True:
                call.status = "error"

    def _asked(self, identifier: object, method: str, data: JsonObject) -> None:
        """Codex asks this app something: mostly whether it may do what it is about to."""
        key: str = json.dumps(identifier)
        meta: JsonObject = mapping(data.get("_meta"))
        if method == "mcpServer/elicitation/request" and meta.get("codex_approval_kind") == "mcp_tool_call":
            server: str = text(data.get("serverName"))
            arguments: JsonObject = mapping(meta.get("tool_params"))
            question: str = text(data.get("message"))
            named: str = self._asked_tool(server, arguments, meta, question)
            tool: ToolName = (server, named)
            trusted: frozenset[ToolName] = self._launch.trusted_tools if self._launch is not None else frozenset()
            if named and (tool in self._allowed or is_trusted(trusted, server, named)):
                # The app's own tools that need no approval, and what the user allowed for this chat.
                self._respond(identifier, {"action": "accept", "content": None})
                return
            self._approvals[key] = identifier
            self._tool_approvals[key] = tool
            shown: str = named or text(meta.get("tool_title")) or "tool"
            self.transcript.add_approval(key, f"mcp__{server}__{shown}", arguments, question)
            return
        if method == "item/commandExecution/requestApproval":
            self._approvals[key] = identifier
            self.transcript.add_approval(
                key, "Run command", {"command": text(data.get("command"))}, text(data.get("reason"))
            )
            return
        if method == "item/fileChange/requestApproval":
            self._approvals[key] = identifier
            change: ToolCall | None = self._calls.get(text(data.get("itemId")))
            self.transcript.add_approval(
                key, "Edit files", dict(change.input) if change is not None else {}, text(data.get("reason"))
            )
            return
        # A request that needs another form is declined, never silently approved.
        if method == "item/tool/requestUserInput":
            self._respond(identifier, {"answers": {}})
        elif method == "mcpServer/elicitation/request":
            self._respond(identifier, {"action": "decline", "content": None})
        elif method == "item/permissions/requestApproval":
            self._respond(identifier, {"permissions": {}, "scope": "turn"})
        else:
            self._refuse(identifier, "This request is not supported by this app. Ask the user in chat instead.")
        self.transcript.add_notice(UNSUPPORTED)

    def _asked_tool(self, server: str, arguments: JsonObject, meta: JsonObject, question: str) -> str:
        """The name of the MCP tool Codex asks about; empty when it cannot be told for certain.

        Codex names the tool in its question. Where it does not, the tool is that of the one running call
        to that server with the same arguments, which Codex announced just before asking.
        """
        named: str = text(meta.get("tool_name"))
        if named:
            return named
        found: re.Match[str] | None = _ASKED_TOOL.search(question)
        if found is not None:
            return found.group(1)
        candidates: list[str] = []
        call: ToolCall
        for call in self._calls.values():
            label: tuple[str, str] = tool_label(call.name)
            if label[1] == server and call.status == "running" and call.input == arguments:
                candidates.append(label[0])
        return candidates[0] if len(candidates) == 1 else ""

    def _exited(self, code: int) -> None:
        """Codex's process ended by itself."""
        busy: bool = self.status != "idle"
        details: str = self._peer.errors()
        self.close()
        if busy or code != 0:
            self.transcript.add_notice(f"Codex exited (code {code})." + ("\n" + details if details else ""), error=True)
