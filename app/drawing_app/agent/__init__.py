"""AI assistants in Drawing Intelligence: the chat panel's three assistants and the Blender MCP server.

    ui/chat.py ── Session ── the assistant's own program ── stdio MCP ── mcp_server.py
                    │                                                         │ local TCP + token
                    │      api/ (scripting tools) ◄── runner.py ◄── Bridge (bridge.py, main-thread pump) ◄┘
                    │
                    ├─ ChatSession (session.py)   Claude Code, headless, as its VS Code extension runs it
                    ├─ CodexSession (codex.py)    Codex's app-server
                    └─ AcpSession (acp.py)        Antigravity's agy, over the Agent Client Protocol

                    the assistant's program ── stdio MCP ── rhino_server.py ── rhino-mcp-router.exe ── Rhino

Each assistant runs its own command-line program with the user's own sign-in and settings; provider.py is the
contract they share, so the panel works the same way with all three. The user chooses one the first time the
chat is opened and can change it from the panel's menu. Every assistant reaches the app through the `blender`
MCP server, whose tools are the scripting API in `drawing_app.api`. Agents started outside the app (for example
Claude Code in an editor) can use the same server: it finds the running app through a discovery file in the
configuration folder (Windows > Copy Claude Code MCP Command).

Where McNeel's Rhino MCP is installed (rhino_mcp.py finds it), the chat also gets it as the `rhino` server, so
an assistant can read a sketch here and build from it in Rhino. rhino_server.py passes the router's messages
through and aims tool calls at the Rhino whose model is live-synced into the drawing.

Chats are kept in History (history.py): one file per conversation in the configuration folder.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..core.blender import bpy
from ..core.state import AGENT_PROVIDERS, CONFIG, AppState, get_state, save_preferences
from . import cli, rhino_mcp, runner
from .acp import AcpSession
from .attachments import AttachmentError
from .bridge import DISCOVERY_FILE, Bridge
from .codex import CodexSession
from .context import ContextKind, attach_context, attach_file
from .conversation import Chip, Conversation, chips
from .history import History, Listed, SavedChat
from .provider import Launch, LaunchError, McpServer, Session, trusted
from .session import ChatSession
from .transcript import Entry, JsonObject, UserMessage

# MCP server name: an assistant sees its tools as mcp__blender__<tool>.
SERVER: str = "blender"
SERVER_SCRIPT: Path = Path(__file__).with_name("mcp_server.py")
# Starts McNeel's Rhino MCP router and aims its tool calls at the Rhino that syncs with the drawing.
RHINO_SERVER_SCRIPT: Path = Path(__file__).with_name("rhino_server.py")
# Claude Code's web tools, switched on and off together by "Browse the web".
WEB_TOOLS: tuple[str, ...] = ("WebSearch", "WebFetch")
SYSTEM_PROMPT: str = """You are running inside Drawing Intelligence, a 3D sketching app built on Blender 5.2. \
The user chats with you from a narrow panel beside the 3D viewport, so keep replies short.

Use the `blender` MCP tools to see and change the drawing. Lengths are metres and Z is up.
- scene_info and object_info describe the drawing, and stroke_paths gives drawn strokes as 3D points; \
viewport_screenshot shows it. Check visual work with a screenshot.
- draw_stroke draws pipe, paint, or Grease Pencil strokes through 3D points into the active drawing group. \
This is a drawing app, so build things from strokes unless asked otherwise.
- add_primitive, transform_object, select_objects, and delete_objects edit objects; set_tool, set_color, set_brush, \
create_group, set_active_group, create_drawing_plane, set_view, and frame_objects match the app's controls.
- execute_python runs Python in the app with bpy and the same tools as `api` (from drawing_app import api). \
Use it when no other tool fits; the user approves each run.
Each change you make is one undo step for the user.
The user can attach files and app context (a viewport screenshot, the selected objects, or a scene summary) to a message; they arrive in it as images, documents, or <attachment> text."""
# Where History keeps its conversations.
HISTORY_FOLDER: Path = CONFIG / "history"


@dataclass(frozen=True)
class Assistant:
    """One of the chat's assistants, as the panel names it."""

    key: str
    # Its program's name, as the chooser and the menus show it.
    label: str
    # Whose account its sign-in is for: "Sign in to ChatGPT".
    account: str
    # The file the Locate dialog asks for.
    program: str
    # What to tell the user when the program is not on this computer.
    hint: str
    # Start of the preference names that hold its program, model, mode, and effort.
    prefix: str


ASSISTANTS: dict[str, Assistant] = {
    "claude": Assistant("claude", "Claude Code", "Claude", "claude.exe", cli.INSTALL_HINT, "agent"),
    "codex": Assistant("codex", "Codex", "ChatGPT", "codex.exe", cli.CODEX_HINT, "codex"),
    "antigravity": Assistant("antigravity", "Antigravity", "Google", "agy.exe", cli.ANTIGRAVITY_HINT, "antigravity"),
}

_SESSIONS: dict[str, Session] = {}
_CONVERSATIONS: dict[str, Conversation] = {}
# Per assistant: the folder a conversation reopened from History ran in, and the folder of the last start.
_FOLDERS: dict[str, str] = {}
_STARTED: dict[str, str] = {}
# Per assistant: its status at the last tick, to keep the chat in History when a reply ends.
_STATUS: dict[str, str] = {}
_HISTORY: History | None = None
_HISTORY_OPEN: bool = False
_BRIDGE: Bridge | None = None
_REDRAW: Callable[[], None] | None = None
# The panel is animating until this moment on the monotonic clock, so it is redrawn although nothing changed.
_ANIMATING: float = 0.0


def provider() -> str:
    """The chosen assistant's key; empty until the user has chosen one."""
    chosen_key: str = get_state().agent_provider
    return chosen_key if chosen_key in ASSISTANTS else ""


def assistant(key: str = "") -> Assistant:
    """How an assistant is named; the chosen one (Claude Code before any is chosen) when no key is given."""
    return ASSISTANTS.get(key or provider(), ASSISTANTS["claude"])


def workspace() -> Path:
    """An assistant's working folder: the drawing's folder once saved, else the app's agent folder."""
    if bpy.data.filepath:
        return Path(bpy.data.filepath).resolve().parent
    return CONFIG.parent / "agent"


def folder() -> str:
    """The folder the chosen assistant works in: where its program last started, or will start next."""
    key: str = assistant().key
    return _STARTED.get(key) or _FOLDERS.get(key) or str(workspace())


def python() -> str:
    return cli.python_executable(str(bpy.app.binary_path))


def mcp_command() -> str:
    """A `claude mcp add` command that connects another Claude Code to this app's tools."""
    return (
        f'claude mcp add {SERVER} --scope user -e DRAWING_APP_CONFIG="{CONFIG}" '
        f'-- "{python()}" -I "{SERVER_SCRIPT}"'
    )


def saved(key: str, name: str) -> str:
    """An assistant's saved choice: "cli", "model", "mode", or "effort"."""
    return str(getattr(get_state(), f"{ASSISTANTS[key].prefix}_{name}", ""))


def _save(key: str, name: str, value: str) -> None:
    setattr(get_state(), f"{ASSISTANTS[key].prefix}_{name}", value)
    save_preferences()


def _find(key: str) -> list[str] | None:
    """The command that starts an assistant's program, or None when it is not on this computer."""
    chosen_path: str = saved(key, "cli")
    if key == "codex":
        return cli.find_codex(chosen_path)
    if key == "antigravity":
        return cli.find_antigravity(chosen_path)
    return cli.find(chosen_path)


def _launch(key: str) -> Launch:
    """How the chat starts an assistant: its program, MCP servers, tools that need no approval, and instructions."""
    from .. import api

    command: list[str] | None = _find(key)
    if command is None:
        raise LaunchError(ASSISTANTS[key].hint)
    # The same servers twice: as Claude Code's --mcp-config document, and one by one for the others.
    document: JsonObject = {}
    servers: list[McpServer] = []
    # How this app's MCP servers reach its bridge.
    reach: dict[str, str] = {"DRAWING_APP_CONFIG": str(CONFIG)}
    if _BRIDGE is not None and _BRIDGE.running:
        reach.update({"DRAWING_BRIDGE_PORT": str(_BRIDGE.port), "DRAWING_BRIDGE_TOKEN": _BRIDGE.token})
        arguments: list[str] = ["-I", str(SERVER_SCRIPT)]
        document[SERVER] = {"type": "stdio", "command": python(), "args": arguments, "env": reach}
        servers.append(McpServer(SERVER, python(), tuple(arguments), dict(reach)))
    allowed: list[str] = []
    entry: api.Tool
    for entry in api.tools():
        if not entry.approval:
            allowed.append(f"mcp__{SERVER}__{entry.name}")
    # Questions are asked in plain chat; the panel has no multiple-choice form.
    disallowed: list[str] = ["AskUserQuestion"]
    # McNeel's Rhino MCP, where it is installed: looking needs no approval, changing Rhino asks first.
    router: list[str] | None = rhino_mcp.find()
    if router is not None:
        arguments = ["-I", str(RHINO_SERVER_SCRIPT), *router]
        document[rhino_mcp.SERVER] = {"type": "stdio", "command": python(), "args": arguments, "env": dict(reach)}
        servers.append(McpServer(rhino_mcp.SERVER, python(), tuple(arguments), dict(reach)))
        allowed.extend(rhino_mcp.allowed_tools())
        disallowed.extend(rhino_mcp.hidden_tools())
    # Tools of this app's servers that need no approval, for the assistants that ask this app about each call.
    open_tools: frozenset[tuple[str, str]] = trusted(allowed)
    # "Browse the web" lets Claude search and read pages without asking; off, it has no web tools.
    (allowed if get_state().agent_web else disallowed).extend(WEB_TOOLS)
    # A conversation reopened from History carries on in the folder it was made in, while that still exists.
    folder: str = _FOLDERS.get(key, "")
    if not folder or not Path(folder).is_dir():
        folder = str(workspace())
    _STARTED[key] = folder
    return Launch(
        command=command,
        cwd=folder,
        mcp_config={"mcpServers": document} if document else {},
        allowed_tools=allowed,
        disallowed_tools=disallowed,
        system_prompt=SYSTEM_PROMPT + "\n\n" + (rhino_mcp.PROMPT if router is not None else rhino_mcp.MISSING_PROMPT),
        model=saved(key, "model"),
        permission_mode=saved(key, "mode"),
        effort=saved(key, "effort"),
        servers=tuple(servers),
        trusted_tools=open_tools,
    )


def _claude() -> Launch:
    return _launch("claude")


def _codex() -> Launch:
    return _launch("codex")


def _antigravity() -> Launch:
    return _launch("antigravity")


def session(key: str = "") -> Session:
    """An assistant's chat; the chosen one's (Claude Code's before any is chosen) when no key is given."""
    name: str = assistant(key).key
    found: Session | None = _SESSIONS.get(name)
    if found is None:
        if name == "codex":
            found = CodexSession(_codex)
        elif name == "antigravity":
            found = AcpSession(_antigravity, ASSISTANTS[name].label, ASSISTANTS[name].account)
        else:
            found = ChatSession(_claude)
        _SESSIONS[name] = found
    return found


def history() -> History:
    global _HISTORY
    if _HISTORY is None:
        _HISTORY = History(HISTORY_FOLDER, AGENT_PROVIDERS)
    return _HISTORY


def chats() -> list[Listed]:
    """The kept conversations, newest first."""
    return history().chats()


def history_open() -> bool:
    """The panel shows the History list in place of the conversation."""
    return _HISTORY_OPEN


def show_history(shown: bool) -> None:
    global _HISTORY_OPEN
    _HISTORY_OPEN = shown
    if shown:
        # What is on screen now is listed too.
        _keep(conversation(), assistant().key)


def conversation() -> Conversation:
    """The chosen assistant's chat as the panel shows it."""
    key: str = assistant().key
    chat: Session = session(key)
    current: Conversation | None = _CONVERSATIONS.get(key)
    if current is None or current.transcript is not chat.transcript:
        # The session started a new chat by itself: the earlier one is kept first.
        if current is not None:
            _keep(current, key)
        current = Conversation(chat.transcript)
        _CONVERSATIONS[key] = current
    identifier: str = chat.conversation_id
    if identifier and identifier != current.session_id:
        current.session_id = identifier
        current.folder = current.folder or _STARTED.get(key, "")
    return current


def _keep(current: Conversation, key: str) -> None:
    """Keep a chat in History, if the user said something in it and it changed since it was last kept."""
    kept: SavedChat | None = current.keep(key)
    if kept is not None:
        history().save(kept)


def bridge() -> Bridge | None:
    return _BRIDGE


def animate(seconds: float) -> None:
    """Keep redrawing the panel for a while: something in it is moving."""
    global _ANIMATING
    _ANIMATING = max(_ANIMATING, time.monotonic() + seconds)


def choose(key: str) -> None:
    """Use an assistant from now on. The other one's program is stopped; its chat stays for when it is chosen again."""
    if key not in ASSISTANTS:
        return
    state: AppState = get_state()
    previous: str = provider()
    if previous and previous != key and previous in _SESSIONS:
        _keep(conversation(), previous)
        _SESSIONS[previous].close()
    if state.agent_provider != key:
        state.agent_provider = key
        save_preferences()
    chat: Session = session(key)
    if chat.status == "idle":
        chat.warm()


def set_cli(path: str) -> None:
    """Use a chosen copy of the assistant's program from now on."""
    current: Assistant = assistant()
    chat: Session = session(current.key)
    if cli.command(path) is None:
        # Keep the previous choice; the panel still offers to locate the program.
        chat.transcript.add_notice(
            f"{path} cannot start {current.label}. Choose {current.program} from a {current.label} installation.",
            error=True,
        )
        return
    _save(current.key, "cli", path)
    chat.close()
    chat.missing_cli = False
    chat.transcript.add_notice(f"Using {current.label} at {path}")
    chat.warm()


def new_chat() -> None:
    """Keep this chat in History, then start an empty one with the assistant ready for it."""
    global _HISTORY_OPEN
    key: str = assistant().key
    chat: Session = session(key)
    if chat.status != "idle":
        return
    _keep(conversation(), key)
    _FOLDERS.pop(key, None)
    chat.reset()
    _CONVERSATIONS[key] = Conversation(chat.transcript)
    _HISTORY_OPEN = False
    if provider():
        chat.warm()


def open_chat(identifier: str) -> None:
    """Show a kept chat again; the next message carries on the assistant's own conversation."""
    global _HISTORY_OPEN
    if session().status != "idle":
        return
    kept: SavedChat | None = history().load(identifier)
    if kept is None or kept.provider not in ASSISTANTS:
        return
    _keep(conversation(), assistant().key)
    if kept.provider != provider():
        choose(kept.provider)
    key: str = kept.provider
    chat: Session = session(key)
    if chat.status != "idle":
        return
    _keep(conversation(), key)
    if kept.folder:
        _FOLDERS[key] = kept.folder
    else:
        _FOLDERS.pop(key, None)
    chat.resume(kept.session_id)
    _CONVERSATIONS[key] = Conversation.reopened(kept, chat.transcript)
    _HISTORY_OPEN = False
    # Starts the assistant's program on that conversation; no model is called.
    chat.warm()


def send(message: str) -> bool:
    """Send a message with what is attached. False when the assistant is busy or there is nothing to send."""
    if not provider():
        return False
    chat: Session = session()
    value: str = message.strip()
    if chat.status != "idle" or (not value and not chat.attachments):
        return False
    went: tuple[Chip, ...] = chips(chat.attachments)
    before: int = len(chat.transcript.entries)
    current: Conversation = conversation()
    chat.send(value)
    entry: Entry
    for entry in chat.transcript.entries[before:]:
        if isinstance(entry, UserMessage):
            current.sent[entry.id] = went
            break
    return True


def set_model(value: str) -> None:
    """Choose the model, now and for later chats (empty follows the assistant's own settings)."""
    key: str = assistant().key
    _save(key, "model", value)
    session(key).set_model(value)


def set_mode(mode: str) -> None:
    key: str = assistant().key
    _save(key, "mode", mode)
    session(key).set_mode(mode)


def set_effort(level: str) -> None:
    key: str = assistant().key
    _save(key, "effort", level)
    session(key).set_effort(level)


def set_web(enabled: bool) -> None:
    """Let Claude browse the web without asking, or take its web tools away; the chat carries on."""
    state: AppState = get_state()
    if state.agent_web == enabled:
        return
    state.agent_web = enabled
    save_preferences()
    chat: Session = session("claude")
    chat.transcript.add_notice(
        "Browsing the web: Claude can search and read web pages without asking."
        if enabled
        else "Web browsing is off: Claude cannot search or read web pages."
    )
    # Claude Code reads which tools it may use when it starts.
    chat.relaunch()


def rhino_state() -> str:
    """The Rhino MCP server as the chat's menu names it: connected, pending, failed, missing, or unknown.

    "unknown" is an assistant that does not report its servers, or has not started them yet.
    """
    if rhino_mcp.find() is None:
        return "missing"
    state: str = session().servers.get(rhino_mcp.SERVER, "")
    if state in ("connected", "pending"):
        return state
    return "failed" if state else "unknown"


def rhino_notice() -> None:
    """Say in the chat whether the assistant can reach Rhino, and what to do when it cannot."""
    chat: Session = session()
    state: str = rhino_state()
    if state == "connected":
        chat.transcript.add_notice(
            "Rhino MCP is connected. The assistant works in the Rhino that syncs with this drawing; that Rhino "
            "needs its MCP server running (the MCPStart command in Rhino). Scripts and commands that change Rhino "
            "ask before they run."
        )
    elif state == "pending":
        chat.transcript.add_notice("Rhino MCP is still connecting.")
    elif state == "failed":
        chat.transcript.add_notice(
            f"Rhino MCP could not start ({chat.servers.get(rhino_mcp.SERVER, '')}). Check the {rhino_mcp.PACKAGE} "
            "package in Rhino's PackageManager, then start a new chat.",
            error=True,
        )
    elif state == "unknown":
        chat.transcript.add_notice(
            "Rhino MCP is installed and starts with the assistant. The Rhino that syncs with this drawing needs "
            "its MCP server running (the MCPStart command in Rhino)."
        )
    else:
        chat.transcript.add_notice(
            f"Rhino MCP is not installed. In Rhino, run PackageManager and install {rhino_mcp.PACKAGE}, "
            "then start a new chat here."
        )


def attach_files(paths: Sequence[str]) -> None:
    """Attach files from the computer to the next message; a file that cannot be attached is reported."""
    chat: Session = session()
    path: str
    for path in paths:
        error: AttachmentError | OSError | RuntimeError
        try:
            chat.attach(attach_file(Path(path)))
        except AttachmentError as error:
            chat.transcript.add_notice(str(error), error=True)
        except (OSError, RuntimeError) as error:
            chat.transcript.add_notice(f"{Path(path).name} could not be attached: {error}", error=True)


def add_context(kind: ContextKind) -> None:
    """Attach a viewport screenshot, the selected objects, or a scene summary to the next message."""
    chat: Session = session()
    error: AttachmentError | OSError | RuntimeError
    try:
        chat.attach(attach_context(kind))
    except AttachmentError as error:
        chat.transcript.add_notice(str(error), error=True)
    except (OSError, RuntimeError) as error:
        chat.transcript.add_notice(f"The context could not be attached: {error}", error=True)


def _warm() -> float | None:
    """Start the chosen assistant shortly after the app opens, so the chat is ready when the user turns to it."""
    if provider() and _BRIDGE is not None:
        session().warm()
    return None


def _tick() -> float | None:
    """Run bridge requests and apply chat output on Blender's main thread."""
    from ..core import controller

    if _BRIDGE is None and not _SESSIONS:
        return None
    changed: bool = False
    # Scripted edits wait while the user is in the middle of a stroke or navigation.
    if _BRIDGE is not None and not controller.busy():
        changed = _BRIDGE.pump() > 0
    working: bool = False
    chosen_key: str = assistant().key
    key: str
    chat: Session
    for key, chat in list(_SESSIONS.items()):
        changed = chat.poll() or changed
        status: str = chat.status
        if key == chosen_key:
            working = status != "idle"
        if status == "idle" and _STATUS.get(key, "idle") != "idle" and key in _CONVERSATIONS:
            # A reply ended: the chat as it stands is kept in History.
            _keep(conversation() if key == chosen_key else _CONVERSATIONS[key], key)
        _STATUS[key] = status
    moving: bool = time.monotonic() < _ANIMATING
    if (changed or working or moving) and _REDRAW is not None:
        _REDRAW()
    return 0.03 if changed or working or moving else 0.1


def install(redraw: Callable[[], None]) -> None:
    """Start the bridge for MCP servers and the timer that serves it and the chat."""
    global _BRIDGE, _REDRAW
    _REDRAW = redraw
    if _BRIDGE is None and not bpy.app.background:
        _BRIDGE = Bridge(runner.handle, CONFIG / DISCOVERY_FILE)
        try:
            _BRIDGE.start()
        except OSError as error:
            get_state().status = f"Agent bridge unavailable: {error}"
            _BRIDGE = None
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=0.1, persistent=True)
    if _BRIDGE is not None and not bpy.app.timers.is_registered(_warm):
        bpy.app.timers.register(_warm, first_interval=2.0)


def uninstall() -> None:
    """Keep the chats in History and stop the assistants and the bridge; nothing keeps running after the app closes."""
    global _BRIDGE, _REDRAW, _HISTORY, _HISTORY_OPEN
    timer: Callable[[], float | None]
    for timer in (_tick, _warm):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    key: str
    current: Conversation
    for key, current in _CONVERSATIONS.items():
        if key in _SESSIONS and _SESSIONS[key].conversation_id:
            current.session_id = _SESSIONS[key].conversation_id
        _keep(current, key)
    chat: Session
    for chat in _SESSIONS.values():
        chat.close()
    _SESSIONS.clear()
    _CONVERSATIONS.clear()
    _FOLDERS.clear()
    _STARTED.clear()
    _STATUS.clear()
    _HISTORY = None
    _HISTORY_OPEN = False
    if _BRIDGE is not None:
        _BRIDGE.stop()
        _BRIDGE = None
    _REDRAW = None
