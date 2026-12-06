"""Antigravity chat session over the Agent Client Protocol, driven by a stand-in agent that speaks ACP."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import tempfile
import textwrap
import time
import unittest
from collections.abc import Callable
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

if TYPE_CHECKING:
    from drawing_app.agent.acp import AcpSession
    from drawing_app.agent.attachments import Attachment
    from drawing_app.agent.provider import Launch, ToolName

ROOT: Path = Path(__file__).resolve().parents[1]

# A minimal ACP agent. Flag files in its folder switch what it offers; the prompt's first word picks the turn.
FAKE_AGENT: str = textwrap.dedent(r"""
    import json, sys, time
    from pathlib import Path

    Path("arguments.json").write_text(json.dumps(sys.argv[1:]))

    def flag(name):
        return Path(name).exists()

    state = {"session": "", "signed": not flag("signed-out"), "sessions": 0, "turn": 0, "cancelled": False,
             "model": "gemini-pro", "mode": "default", "effort": "medium"}
    lines = iter(sys.stdin)

    def emit(message):
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        sys.stdout.flush()

    def respond(identifier, result):
        emit({"id": identifier, "result": result})

    def fail(identifier, code, message):
        emit({"id": identifier, "error": {"code": code, "message": message}})

    def update(body, session=None):
        emit({"method": "session/update", "params": {"sessionId": session or state["session"], "update": body}})

    def say(text, message=None):
        body = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
        if message:
            body["messageId"] = message
        update(body)

    def receive():
        message = json.loads(next(lines))
        with open("received.jsonl", "a") as log:
            log.write(json.dumps(message) + "\n")
        return message

    def awaited(wanted):
        # Other messages can arrive while an answer or a cancellation is awaited.
        while True:
            message = receive()
            if wanted(message):
                return message
            handle(message)

    def config_options():
        return [
            {"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": state["model"],
             "options": [{"group": "google", "name": "Google", "options": [
                 {"value": "gemini-pro", "name": "Gemini Pro", "description": "Most capable"},
                 {"value": "gemini-flash", "name": "Gemini Flash", "description": "Fast"}]}]},
            {"id": "approval", "name": "Approvals", "category": "mode", "type": "select",
             "currentValue": state["mode"],
             "options": [{"value": "default", "name": "Ask first"},
                         {"value": "auto_edit", "name": "Edit automatically"}]},
            {"id": "thinking", "name": "Thinking", "category": "thought_level", "type": "select",
             "currentValue": state["effort"],
             "options": [{"value": "low", "name": "Low"}, {"value": "medium", "name": "Medium"},
                         {"value": "high", "name": "High"}]},
            {"id": "telemetry", "name": "Telemetry", "category": "model_config", "type": "boolean",
             "currentValue": False},
        ]

    def offered():
        # What a session's answer carries besides its id.
        if flag("bare"):
            return {}
        if flag("legacy"):
            return {"models": {"currentModelId": state["model"], "availableModels": [
                        {"modelId": "gemini-pro", "name": "Gemini Pro", "description": "Most capable"},
                        {"modelId": "gemini-flash"}]},
                    "modes": {"currentModeId": state["mode"], "availableModes": [
                        {"id": "default", "name": "Ask first"}, {"id": "auto_edit", "name": "Edit automatically"}]}}
        return {"configOptions": config_options()}

    def capabilities():
        session = {}
        if flag("resume"):
            session["resume"] = {}
        if flag("system-prompt"):
            session["systemPrompt"] = {}
        return {"loadSession": flag("load"), "promptCapabilities": {"image": not flag("no-images")},
                "sessionCapabilities": session, "auth": {"logout": {}} if flag("logout") else {}}

    def methods():
        if flag("no-methods"):
            return []
        found = [{"id": "gemini-api-key", "name": "Use an API key"},
                 {"id": "terminal-login", "name": "Sign in from a terminal", "type": "terminal", "args": ["login"]}]
        if flag("only-terminal"):
            return found[1:]
        found.append({"id": "oauth-business", "name": "Log in with Google Workspace"})
        if not flag("no-personal"):
            found.append({"id": "oauth-personal", "name": "Log in with Google"})
        return found

    def open_session(identifier, method, params):
        if not state["signed"]:
            fail(identifier, -32000, "Authentication required")
            return
        if method == "session/new":
            if flag("new-fails"):
                fail(identifier, -32603, "The workspace cannot be opened")
                return
            state["sessions"] += 1
            state["session"] = "session-%d" % state["sessions"]
            respond(identifier, {"sessionId": state["session"], **offered()})
            return
        if flag("resume-fails"):
            fail(identifier, -32002, "Session not found")
            return
        state["session"] = params["sessionId"]
        if method == "session/load":
            # The old conversation is replayed before the answer.
            update({"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "an old question"}})
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "An old answer"}})
            update({"sessionUpdate": "tool_call", "toolCallId": "old-1", "title": "Read old.txt", "kind": "read",
                    "status": "completed"})
        respond(identifier, offered())

    def ask(identifier, call, options=None):
        emit({"id": identifier, "method": "session/request_permission", "params": {
            "sessionId": state["session"], "toolCall": call,
            "options": options if options is not None else [
                {"optionId": "once", "name": "Allow", "kind": "allow_once"},
                {"optionId": "always", "name": "Always allow", "kind": "allow_always"},
                {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})

    def answer_to(identifier):
        return awaited(lambda message: message.get("id") == identifier and "method" not in message)

    def end(identifier, reason="end_turn"):
        respond(identifier, {"stopReason": "cancelled" if state["cancelled"] else reason})

    def prompt(identifier, params):
        state["turn"] += 1
        state["cancelled"] = False
        turn = state["turn"]
        blocks = params["prompt"]
        Path("prompt-%d.json" % turn).write_text(json.dumps(blocks))
        texts = [block["text"] for block in blocks
                 if block["type"] == "text" and not block["text"].startswith("<app-instructions>")]
        # Attachments are described before the typed text.
        text = texts[-1].split("\n\n")[-1] if texts else ""
        words = text.split(" ")
        word = words[0]
        if word == "tool":
            say("Let me look. ", "m1")
            update({"sessionUpdate": "tool_call", "toolCallId": "read-1", "title": "Read notes.txt", "kind": "read",
                    "status": "pending", "rawInput": {"path": "notes.txt"}})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "read-1", "status": "in_progress"})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "read-1", "status": "completed", "content": [
                {"type": "content", "content": {"type": "text", "text": "the notes"}},
                {"type": "diff", "path": "notes.txt", "newText": "new"},
                {"type": "terminal", "terminalId": "terminal-1"}]})
            say("Done.", "m2")
            end(identifier)
        elif word == "mcp":
            update({"sessionUpdate": "tool_call", "toolCallId": "mcp_blender_scene_info-1700000000001",
                    "title": "scene_info (blender MCP Server)", "kind": "other", "status": "in_progress",
                    "rawInput": {"detail": "full"}})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "mcp_blender_scene_info-1700000000001",
                    "status": "completed", "rawOutput": {"objects": 3}})
            update({"sessionUpdate": "tool_call", "toolCallId": "shell-2", "title": "echo scene_info",
                    "kind": "execute", "status": "in_progress", "rawInput": {"command": "echo scene_info"}})
            update({"sessionUpdate": "tool_call_update", "toolCallId": "shell-2", "status": "failed",
                    "rawOutput": "exit code 1"})
            update({"sessionUpdate": "tool_call", "toolCallId": "web-3", "title": "Fetching example.com",
                    "kind": "fetch"})
            update({"sessionUpdate": "tool_call", "toolCallId": "odd-4", "title": "Something else",
                    "kind": "mystery", "status": "completed"})
            end(identifier)
        elif word == "plan":
            update({"sessionUpdate": "plan", "entries": [
                {"content": "Read the  sketch", "priority": "high", "status": "pending"},
                {"content": "Draw the roof", "priority": "medium", "status": "pending"}]})
            update({"sessionUpdate": "plan", "entries": [
                {"content": "Read the  sketch", "priority": "high", "status": "completed"},
                {"content": "Draw the roof", "priority": "medium", "status": "in_progress"}]})
            say("Working through it.")
            end(identifier)
        elif word == "ask":
            kind = words[1] if len(words) > 1 else "command"
            call = {"toolCallId": "run-%d" % turn, "title": "echo hi", "kind": "execute",
                    "rawInput": {"command": "echo hi"}}
            if kind == "mcp":
                call = {"toolCallId": "blender__execute_python-17", "title": "execute_python (blender MCP Server)",
                        "kind": "other", "rawInput": {"code": "print(1)"}}
            elif kind == "trusted":
                call = {"toolCallId": "blender__draw_stroke-5", "title": "draw_stroke (blender MCP Server)",
                        "kind": "other", "rawInput": {"points": []}}
            ask("perm-%d" % turn, call,
                [{"optionId": "once", "name": "Allow", "kind": "allow_once"}] if kind == "norejects" else None)
            answer = answer_to("perm-%d" % turn)
            Path("decision-%d.json" % turn).write_text(json.dumps(answer))
            outcome = answer.get("result", {}).get("outcome", {})
            allowed = outcome.get("outcome") == "selected" and outcome.get("optionId") in ("once", "always")
            update({"sessionUpdate": "tool_call", **call, "status": "completed" if allowed else "failed"})
            say("Finished." if allowed else "Not run.")
            end(identifier)
        elif word == "withdraw":
            ask("perm-w", {"toolCallId": "run-w", "title": "echo hi", "kind": "execute"})
            emit({"method": "$/cancel_request", "params": {"requestId": "perm-w"}})
            Path("decision-w.json").write_text(json.dumps(answer_to("perm-w")))
            say("Moving on.")
            end(identifier)
        elif word == "wait":
            say("Working on it")
            awaited(lambda message: message.get("method") == "session/cancel")
            respond(identifier, {"stopReason": "cancelled"})
        elif word == "late":
            say("Working on it")
            awaited(lambda message: message.get("method") == "session/cancel")
            ask("perm-late", {"toolCallId": "blender__draw_stroke-9", "title": "draw_stroke (blender MCP Server)",
                              "kind": "other"})
            Path("decision-late.json").write_text(json.dumps(answer_to("perm-late")))
            respond(identifier, {"stopReason": "cancelled"})
        elif word == "hang":
            say("Working on it")
            while True:
                receive()
        elif word == "think":
            update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "hmm"}})
            while not flag("go"):
                time.sleep(0.01)
            say("Thought it through.")
            end(identifier)
        elif word == "other":
            update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "not for you"}},
                   session="someone-else")
            say("For you.")
            end(identifier)
        elif word == "files":
            emit({"id": "fs-1", "method": "fs/read_text_file",
                  "params": {"sessionId": state["session"], "path": "notes.txt"}})
            Path("fs-reply.json").write_text(json.dumps(answer_to("fs-1")))
            say("I cannot read files here.")
            end(identifier)
        elif word == "mode":
            state["mode"] = words[1]
            update({"sessionUpdate": "current_mode_update", "currentModeId": words[1]})
            end(identifier)
        elif word == "options":
            state["effort"] = "high"
            update({"sessionUpdate": "config_option_update", "configOptions": config_options()})
            end(identifier)
        elif word in ("length", "steps", "refuse"):
            end(identifier, {"length": "max_tokens", "steps": "max_turn_requests", "refuse": "refusal"}[word])
        elif word == "error":
            fail(identifier, -32603, "The model is overloaded")
        elif word == "signedout":
            state["signed"] = False
            fail(identifier, -32000, "Authentication required")
        elif word == "die":
            say("Half a")
            sys.stderr.write("fatal: out of memory\n")
            sys.stderr.flush()
            raise SystemExit(3)
        else:
            reply = "Hello there, " + text
            say(reply[: len(reply) // 2], "m1")
            say(reply[len(reply) // 2 :], "m1")
            end(identifier)

    def handle(message):
        method = message.get("method")
        identifier = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            respond(identifier, {"protocolVersion": 9 if flag("old-protocol") else 1,
                                 "agentCapabilities": capabilities(), "authMethods": methods(),
                                 "agentInfo": {"name": "stand-in", "title": "Stand-in", "version": "1.5.25"}})
        elif method == "authenticate":
            if flag("auth-fails"):
                fail(identifier, -32603, "The browser window was closed")
            else:
                state["signed"] = True
                respond(identifier, {})
        elif method in ("session/new", "session/resume", "session/load"):
            open_session(identifier, method, params)
        elif method == "session/set_config_option":
            if flag("set-fails"):
                fail(identifier, -32602, "That value is not offered")
            else:
                state[{"model": "model", "approval": "mode", "thinking": "effort"}[params["configId"]]] = params["value"]
                respond(identifier, {"configOptions": config_options()})
        elif method == "session/set_model":
            state["model"] = params["modelId"]
            respond(identifier, {})
        elif method == "session/set_mode":
            state["mode"] = params["modeId"]
            respond(identifier, {})
        elif method == "logout":
            state["signed"] = False
            respond(identifier, {})
        elif method == "session/cancel":
            state["cancelled"] = True
        elif method == "session/prompt":
            prompt(identifier, params)

    try:
        while True:
            handle(receive())
    except StopIteration:
        pass
    """)

SERVERS: tuple[str, ...] = ("blender", "rhino")


def module(name: str, path: str) -> ModuleType:
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: result}):
        spec.loader.exec_module(result)
    return result


def load_agent() -> dict[str, ModuleType]:
    """The agent modules an ACP session needs, loaded by file as a stand-in package."""
    package: ModuleType = ModuleType("_chat")
    setattr(package, "__path__", [])
    loaded: dict[str, ModuleType] = {"_chat": package}
    name: str
    for name in ("transcript", "attachments", "provider", "jsonrpc", "acp"):
        with patch.dict(sys.modules, loaded):
            loaded["_chat." + name] = module("_chat." + name, f"app/drawing_app/agent/{name}.py")
    return loaded


def at(value: object, *path: str | int) -> object:
    """A value inside decoded JSON, by keys and positions."""
    step: str | int
    for step in path:
        if isinstance(step, int):
            assert isinstance(value, list), value
            value = value[step]
        else:
            assert isinstance(value, dict), value
            value = value[step]
    return value


class IdentifyTests(unittest.TestCase):
    """Which tool calls count as one of this app's MCP tools."""

    def setUp(self) -> None:
        self.acp: ModuleType = load_agent()["_chat.acp"]
        self.trusted: frozenset[ToolName] = frozenset(
            {
                ("blender", "scene_info"),
                ("blender", "draw_stroke"),
                ("blender", "rhino_sync_info"),
                ("blender", "get_context"),
                ("rhino", "get_context"),
                ("rhino", "list_slots"),
            }
        )

    def identify(self, call: dict[str, object]) -> ToolName | None:
        return cast("ToolName | None", self.acp.identify(call, SERVERS, self.trusted))

    def test_the_tools_own_name_identifies_it(self) -> None:
        cases: tuple[tuple[str, ToolName], ...] = (
            ("mcp__blender__execute_python", ("blender", "execute_python")),
            ("mcp_rhino_run_python", ("rhino", "run_python")),
            ("blender__scene_info", ("blender", "scene_info")),
            ("blender_draw_stroke", ("blender", "draw_stroke")),
            ("blender.scene_info", ("blender", "scene_info")),
            ("blender/scene_info", ("blender", "scene_info")),
            ("rhino:list_slots", ("rhino", "list_slots")),
            # A bare name: only a tool that needs no approval, and only when one server has it.
            ("scene_info", ("blender", "scene_info")),
            # A bare name that starts with another server's name is still the tool it is.
            ("rhino_sync_info", ("blender", "rhino_sync_info")),
        )
        name: str
        expected: ToolName
        for name, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(self.identify({"name": name}), expected)

    def test_the_calls_id_identifies_it_without_its_counter(self) -> None:
        cases: tuple[tuple[str, ToolName], ...] = (
            ("blender__draw_stroke-1700000000000", ("blender", "draw_stroke")),
            ("scene_info-12", ("blender", "scene_info")),
            ("scene_info_3", ("blender", "scene_info")),
            ("mcp__rhino__list_slots-123e4567-e89b-12d3-a456-426614174000", ("rhino", "list_slots")),
            ("blender__scene_info-a1b2c3d4", ("blender", "scene_info")),
            ("mcp_blender_execute_python", ("blender", "execute_python")),
        )
        identifier: str
        expected: ToolName
        for identifier, expected in cases:
            with self.subTest(identifier=identifier):
                self.assertEqual(self.identify({"toolCallId": identifier, "kind": "execute"}), expected)

    def test_metadata_and_a_whole_title_identify_it(self) -> None:
        self.assertEqual(
            self.identify({"_meta": {"serverName": "rhino", "toolName": "run_python"}}), ("rhino", "run_python")
        )
        self.assertEqual(
            self.identify({"_meta": {"server_name": "blender", "tool_name": "scene_info"}}), ("blender", "scene_info")
        )
        self.assertEqual(
            self.identify({"title": "execute_python (blender MCP Server)", "kind": "other"}),
            ("blender", "execute_python"),
        )
        self.assertEqual(self.identify({"title": "scene_info", "kind": "other"}), ("blender", "scene_info"))
        self.assertEqual(self.identify({"title": "rhino__list_slots", "kind": "read"}), ("rhino", "list_slots"))
        # Everything the call says about itself agrees.
        agreeing: dict[str, object] = {
            "name": "scene_info",
            "toolCallId": "mcp_blender_scene_info-17",
            "title": "scene_info (blender MCP Server)",
            "kind": "other",
            "_meta": {"toolName": "scene_info"},
        }
        self.assertEqual(self.identify(agreeing), ("blender", "scene_info"))
        # One server's name is not read as the start of another's.
        self.assertEqual(
            self.acp.identify({"name": "rhino_8__list"}, ("rhino", "rhino_8"), frozenset()), ("rhino_8", "list")
        )

    def test_free_text_never_identifies_a_tool(self) -> None:
        refused: tuple[dict[str, object], ...] = (
            {},
            # A command line that merely contains a tool's name.
            {"toolCallId": "shell-1", "title": "echo scene_info", "kind": "execute"},
            {"toolCallId": "shell-1", "title": "echo scene_info", "kind": "other"},
            {"title": "please run scene_info now", "kind": "other"},
            # A command, an edit, a deletion, or a move whose title is exactly a tool's name.
            {"toolCallId": "run_shell_command-17", "title": "scene_info", "kind": "execute"},
            {"toolCallId": "write_file-3", "title": "blender__draw_stroke", "kind": "edit"},
            {"title": "scene_info (blender MCP Server)", "kind": "delete"},
            {"title": "scene_info", "kind": "move"},
            # A title alone, with no kind to say what the call does.
            {"title": "scene_info"},
            # What the call was given is never read.
            {"toolCallId": "call-9", "kind": "other", "rawInput": {"tool": "mcp__blender__scene_info"}},
            {"toolCallId": "call-9", "kind": "other", "rawInput": {"command": "scene_info"}},
            # A tool that needs approval has no bare name here.
            {"name": "execute_python"},
            # Two servers have a tool of this name.
            {"name": "get_context"},
            # The agent says another server owns the tool.
            {"name": "scene_info", "_meta": {"serverName": "elsewhere", "toolName": "scene_info"}},
            {"toolCallId": "scene_info-1", "title": "scene_info (elsewhere MCP Server)", "kind": "other"},
            {"name": "elsewhere__scene_info"},
            {"name": "blender__"},
            {"name": "blender__two words"},
            # A call that names two different tools names none.
            {"name": "blender__execute_python", "toolCallId": "scene_info-3"},
            {"name": "blender__run_python", "_meta": {"serverName": "rhino", "toolName": "run_python"}},
            {"toolCallId": "scene_info-3", "title": "draw_stroke (blender MCP Server)", "kind": "other"},
        )
        call: dict[str, object]
        for call in refused:
            with self.subTest(call=call):
                self.assertIsNone(self.identify(call))
        # The same name is told apart once its server is named.
        self.assertEqual(self.identify({"name": "rhino__get_context"}), ("rhino", "get_context"))


class AcpSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        loaded: dict[str, ModuleType] = load_agent()
        self.acp: ModuleType = loaded["_chat.acp"]
        self.provider: ModuleType = loaded["_chat.provider"]
        self.attachments: ModuleType = loaded["_chat.attachments"]
        self.folder: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.folder.name)
        (self.root / "agent.py").write_text(FAKE_AGENT, encoding="utf-8")
        self.sessions: list[AcpSession] = []
        # The saved model, mode, and effort the launch carries.
        self.saved: tuple[str, str, str] = ("", "", "")

    def tearDown(self) -> None:
        session: AcpSession
        for session in self.sessions:
            session.close()
        self.folder.cleanup()

    def launch(self) -> Launch:
        servers: tuple[object, ...] = (
            self.provider.McpServer(
                "blender", "python", ("-I", "server.py"), {"DRAWING_BRIDGE_PORT": "4100", "DRAWING_BRIDGE_TOKEN": "t"}
            ),
            self.provider.McpServer("rhino", "python", ("rhino.py",)),
        )
        return cast(
            "Launch",
            self.provider.Launch(
                command=[sys.executable, str(self.root / "agent.py")],
                cwd=str(self.root),
                system_prompt="You are inside a drawing app.",
                model=self.saved[0],
                permission_mode=self.saved[1],
                effort=self.saved[2],
                servers=servers,
                trusted_tools=frozenset(
                    {("blender", "scene_info"), ("blender", "draw_stroke"), ("rhino", "list_slots")}
                ),
            ),
        )

    def session(self, prepare: Callable[[], Launch] | None = None) -> AcpSession:
        session: AcpSession = cast("AcpSession", self.acp.AcpSession(prepare or self.launch))
        self.sessions.append(session)
        return session

    def flag(self, *names: str) -> None:
        name: str
        for name in names:
            (self.root / name).write_text("1", encoding="utf-8")

    def wait(self, session: AcpSession, condition: Callable[[], bool]) -> None:
        deadline: float = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            session.poll()
            if condition():
                return
            time.sleep(0.01)
        self.fail("Timed out; transcript: " + repr(session.transcript.entries))

    def ready(self, session: AcpSession) -> None:
        """Start the program and wait for its session."""
        session.warm()
        self.wait(session, lambda: session.account.signed_in is True and bool(session.conversation_id))

    def turn(self, session: AcpSession, message: str) -> None:
        """Send a message and wait for the turn to end."""
        session.send(message)
        self.wait(session, lambda: session.status == "idle")

    def entries(self, session: AcpSession, kind: str) -> list[object]:
        found: list[object] = []
        entry: object
        for entry in session.transcript.entries:
            if type(entry).__name__ == kind:
                found.append(entry)
        return found

    def texts(self, session: AcpSession, kind: str = "AssistantText") -> list[str]:
        found: list[str] = []
        entry: object
        for entry in self.entries(session, kind):
            found.append(str(getattr(entry, "text")))
        return found

    def notices(self, session: AcpSession) -> list[str]:
        return self.texts(session, "Notice")

    def read(self, name: str) -> object:
        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def received(self, method: str) -> list[object]:
        """The parameters of every message with this method the stand-in has taken, oldest first."""
        log: Path = self.root / "received.jsonl"
        found: list[object] = []
        if not log.exists():
            return found
        line: str
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                message: object = json.loads(line)
            except ValueError:
                # A line still being written.
                continue
            if isinstance(message, dict) and message.get("method") == method:
                found.append(message.get("params"))
        return found

    def test_handshake_opens_a_session_and_reads_what_it_offers(self) -> None:
        session: AcpSession = self.session()
        self.ready(session)
        self.assertEqual(session.version, "1.5.25")
        self.assertEqual(session.conversation_id, "session-1")
        self.assertEqual((session.account.signed_in, session.account.email, session.account.plan), (True, "", ""))
        self.assertEqual((session.status, session.transcript.entries, session.servers), ("idle", [], {}))
        values: list[tuple[str, str, str]] = []
        choice: object
        for choice in session.models:
            values.append((getattr(choice, "value"), getattr(choice, "label"), getattr(choice, "description")))
        self.assertEqual(
            values,
            [
                ("default", "Default", "Use your Antigravity settings"),
                ("gemini-pro", "Gemini Pro", "Most capable"),
                ("gemini-flash", "Gemini Flash", "Fast"),
            ],
        )
        self.assertEqual(session.model, "gemini-pro")
        self.assertEqual(session.modes, (("default", "Ask first"), ("auto_edit", "Edit automatically")))
        self.assertEqual(session.mode, "default")
        levels: tuple[tuple[str, str], ...] = (("low", "Low"), ("medium", "Medium"), ("high", "High"))
        self.assertEqual(
            (session.efforts(""), session.efforts("gemini-flash"), session.effort), (levels, levels, "medium")
        )
        self.assertEqual(self.read("arguments.json"), ["acp"])
        hello: object = self.received("initialize")[0]
        self.assertEqual(at(hello, "protocolVersion"), 1)
        self.assertEqual(
            at(hello, "clientCapabilities"), {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}
        )
        self.assertEqual(at(hello, "clientInfo", "name"), "drawing_intelligence")
        opened: object = self.received("session/new")[0]
        self.assertEqual(
            opened,
            {
                "cwd": str(self.root),
                "mcpServers": [
                    {
                        "name": "blender",
                        "command": "python",
                        "args": ["-I", "server.py"],
                        "env": [
                            {"name": "DRAWING_BRIDGE_PORT", "value": "4100"},
                            {"name": "DRAWING_BRIDGE_TOKEN", "value": "t"},
                        ],
                    },
                    {"name": "rhino", "command": "python", "args": ["rhino.py"], "env": []},
                ],
            },
        )
        # A second warm changes nothing.
        session.warm()
        self.assertEqual(len(self.received("session/new")), 1)

    def test_reply_streams_into_one_entry_and_instructions_go_once(self) -> None:
        session: AcpSession = self.session()
        session.send("  draw a cube  ")
        self.assertEqual(session.status, "starting")
        # A second message waits its turn.
        session.send("too soon")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.texts(session), ["Hello there, draw a cube"])
        self.assertFalse(getattr(self.entries(session, "AssistantText")[0], "streaming"))
        self.assertEqual(self.texts(session, "UserMessage"), ["draw a cube"])
        self.assertEqual(
            self.read("prompt-1.json"),
            [
                {"type": "text", "text": "<app-instructions>\nYou are inside a drawing app.\n</app-instructions>"},
                {"type": "text", "text": "draw a cube"},
            ],
        )
        self.assertNotIn("systemPrompt", cast(dict[str, object], self.received("session/new")[0]))
        self.turn(session, "again")
        self.assertEqual(self.texts(session), ["Hello there, draw a cube", "Hello there, again"])
        self.assertEqual(self.read("prompt-2.json"), [{"type": "text", "text": "again"}])
        self.assertEqual(at(self.received("session/prompt")[1], "sessionId"), "session-1")
        self.assertEqual(len(self.received("initialize")), 1)
        # Nothing is sent for an empty message.
        session.send("   ")
        self.assertEqual((session.status, len(self.texts(session, "UserMessage"))), ("idle", 2))

    def test_instructions_travel_with_the_session_when_the_agent_takes_them(self) -> None:
        self.flag("system-prompt")
        session: AcpSession = self.session()
        self.turn(session, "hello")
        self.assertEqual(
            at(self.received("session/new")[0], "systemPrompt"),
            {"mode": "append", "content": [{"type": "text", "text": "You are inside a drawing app."}]},
        )
        self.assertEqual(self.read("prompt-1.json"), [{"type": "text", "text": "hello"}])

    def test_attachments_travel_as_text_and_pictures(self) -> None:
        session: AcpSession = self.session()
        note: Attachment = cast("Attachment", self.attachments.text("notes.txt", "remember the roof"))
        picture: Attachment = cast("Attachment", self.attachments.image("sketch.png", b"\x89PNG", "image/png"))
        session.attach(note)
        session.attach(picture)
        self.turn(session, "what is this")
        blocks: object = self.read("prompt-1.json")
        self.assertEqual(
            at(blocks, 1, "text"),
            '<attachment name="notes.txt">\nremember the roof\n</attachment>\n\n'
            '<attachment name="sketch.png" />\n\nwhat is this',
        )
        self.assertEqual(
            at(blocks, 2),
            {"type": "image", "data": base64.b64encode(b"\x89PNG").decode("ascii"), "mimeType": "image/png"},
        )
        self.assertEqual(getattr(self.entries(session, "UserMessage")[0], "attachments"), ["notes.txt", "sketch.png"])
        self.assertEqual(session.attachments, [])
        self.assertEqual(self.notices(session), [])
        # A picture alone is a message too.
        session.attach(picture)
        self.turn(session, "")
        self.assertEqual(at(self.read("prompt-2.json"), 0, "text"), '<attachment name="sketch.png" />')
        _index: int
        for _index in range(int(self.attachments.MAX_ATTACHMENTS)):
            session.attach(note)
        with self.assertRaises(self.attachments.AttachmentError):
            session.attach(note)
        session.detach(0)
        session.detach(99)
        self.assertEqual(len(session.attachments), int(self.attachments.MAX_ATTACHMENTS) - 1)

    def test_pictures_are_left_out_when_the_agent_takes_none(self) -> None:
        self.flag("no-images")
        session: AcpSession = self.session()
        session.attach(cast("Attachment", self.attachments.image("sketch.png", b"\x89PNG", "image/png")))
        self.turn(session, "look")
        blocks: object = self.read("prompt-1.json")
        self.assertEqual(len(cast(list[object], blocks)), 2)
        self.assertEqual(at(blocks, 1, "text"), '<attachment name="sketch.png" />\n\nlook')
        self.assertEqual(self.notices(session), ["Antigravity does not take pictures here; they were left out."])
        self.assertEqual(self.texts(session), ["Hello there, look"])

    def test_tool_calls_are_named_by_kind_and_break_the_text(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "tool please")
        self.assertEqual(self.texts(session), ["Let me look. ", "Done."])
        tool: object = self.entries(session, "ToolCall")[0]
        self.assertEqual(
            (getattr(tool, "name"), getattr(tool, "input"), getattr(tool, "status"), getattr(tool, "result")),
            ("Read", {"description": "Read notes.txt"}, "done", "the notes\nnotes.txt"),
        )
        kinds: list[str] = []
        entry: object
        for entry in session.transcript.entries:
            kinds.append(type(entry).__name__)
        self.assertEqual(kinds, ["UserMessage", "AssistantText", "ToolCall", "AssistantText"])

    def test_app_tools_are_shown_under_their_own_names(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "mcp")
        shown: list[tuple[object, object, object, object]] = []
        tool: object
        for tool in self.entries(session, "ToolCall"):
            shown.append(
                (getattr(tool, "name"), getattr(tool, "input"), getattr(tool, "status"), getattr(tool, "result"))
            )
        self.assertEqual(
            shown,
            [
                ("mcp__blender__scene_info", {"detail": "full"}, "done", '{"objects": 3}'),
                # A command that mentions a tool is still a command.
                ("Run command", {"command": "echo scene_info"}, "error", "exit code 1"),
                # Left running by the agent when its turn ended.
                ("Fetch", {"description": "Fetching example.com"}, "stopped", ""),
                ("Tool", {"description": "Something else"}, "done", ""),
            ],
        )

    def test_plan_is_rewritten_in_place(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "plan")
        self.assertEqual(self.texts(session), ["- Read the sketch ✓\n- Draw the roof", "Working through it."])

    def test_permission_allow_deny_and_always(self) -> None:
        session: AcpSession = self.session()
        session.send("ask")
        self.wait(session, lambda: session.status == "waiting")
        approval: object = self.entries(session, "Approval")[0]
        self.assertEqual(
            (getattr(approval, "tool_name"), getattr(approval, "input"), getattr(approval, "description")),
            ("Run command", {"command": "echo hi"}, "echo hi"),
        )
        session.answer(str(getattr(approval, "request_id")), "allow")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(
            at(self.read("decision-1.json"), "result"), {"outcome": {"outcome": "selected", "optionId": "once"}}
        )
        self.assertEqual(getattr(approval, "status"), "allowed")
        self.assertEqual(getattr(self.entries(session, "ToolCall")[0], "status"), "done")
        # Answering twice does nothing.
        session.answer(str(getattr(approval, "request_id")), "deny")
        self.assertEqual(getattr(approval, "status"), "allowed")
        session.send("ask")
        self.wait(session, lambda: session.status == "waiting")
        second: object = self.entries(session, "Approval")[1]
        session.answer(str(getattr(second, "request_id")), "deny")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(at(self.read("decision-2.json"), "result", "outcome", "optionId"), "no")
        self.assertEqual(getattr(second, "status"), "denied")
        self.assertEqual(getattr(self.entries(session, "ToolCall")[1], "status"), "error")
        # A tool of the app that needs approval is asked about under its own name.
        session.send("ask mcp")
        self.wait(session, lambda: session.status == "waiting")
        third: object = self.entries(session, "Approval")[2]
        self.assertEqual(
            (getattr(third, "tool_name"), getattr(third, "input"), getattr(third, "description")),
            ("mcp__blender__execute_python", {"code": "print(1)"}, "execute_python (blender MCP Server)"),
        )
        session.answer(str(getattr(third, "request_id")), "always")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(at(self.read("decision-3.json"), "result", "outcome", "optionId"), "always")
        self.assertEqual(getattr(third, "status"), "always")
        # Allowed for the rest of the chat: no new prompt is shown.
        self.turn(session, "ask mcp")
        self.assertEqual(at(self.read("decision-4.json"), "result", "outcome", "optionId"), "once")
        self.assertEqual(len(self.entries(session, "Approval")), 3)
        # A new chat forgets that.
        session.reset()
        session.send("ask mcp")
        self.wait(session, lambda: session.status == "waiting")
        self.assertEqual(len(self.entries(session, "Approval")), 1)

    def test_trusted_tool_is_allowed_without_asking(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "ask trusted")
        self.assertEqual(self.entries(session, "Approval"), [])
        self.assertEqual(
            at(self.read("decision-1.json"), "result"), {"outcome": {"outcome": "selected", "optionId": "once"}}
        )
        tool: object = self.entries(session, "ToolCall")[0]
        self.assertEqual((getattr(tool, "name"), getattr(tool, "status")), ("mcp__blender__draw_stroke", "done"))

    def test_deny_without_a_reject_option_withdraws_the_request(self) -> None:
        session: AcpSession = self.session()
        session.send("ask norejects")
        self.wait(session, lambda: session.status == "waiting")
        approval: object = self.entries(session, "Approval")[0]
        session.answer(str(getattr(approval, "request_id")), "deny")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(at(self.read("decision-1.json"), "result"), {"outcome": {"outcome": "cancelled"}})
        self.assertEqual(getattr(approval, "status"), "denied")

    def test_request_taken_back_by_the_agent_is_cancelled(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "withdraw")
        self.assertEqual(getattr(self.entries(session, "Approval")[0], "status"), "cancelled")
        self.assertEqual(at(self.read("decision-w.json"), "error", "code"), -32800)
        self.assertEqual(self.texts(session), ["Moving on."])

    def test_stop_cancels_the_turn_and_its_requests(self) -> None:
        session: AcpSession = self.session()
        session.send("ask")
        self.wait(session, lambda: session.status == "waiting")
        session.interrupt()
        self.assertEqual(session.status, "stopping")
        approval: object = self.entries(session, "Approval")[0]
        self.assertEqual(getattr(approval, "status"), "cancelled")
        # A second stop while stopping does nothing.
        session.interrupt()
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(at(self.read("decision-1.json"), "result"), {"outcome": {"outcome": "cancelled"}})
        self.assertEqual(self.received("session/cancel"), [{"sessionId": "session-1"}])
        self.assertEqual(self.notices(session)[-1], "Stopped.")
        session.send("wait")
        self.wait(session, lambda: self.texts(session)[-1:] == ["Working on it"])
        session.interrupt()
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.notices(session), ["Stopped.", "Stopped."])
        self.assertFalse(getattr(self.entries(session, "AssistantText")[-1], "streaming"))
        # The same program carries the conversation on.
        self.turn(session, "again")
        self.assertEqual(self.texts(session)[-1], "Hello there, again")
        self.assertEqual(len(self.received("initialize")), 1)

    def test_ignored_stop_closes_the_program_after_the_grace(self) -> None:
        self.flag("resume")
        session: AcpSession = self.session()
        session.send("hang")
        self.wait(session, lambda: self.texts(session) == ["Working on it"])
        with patch.object(self.acp, "STOP_GRACE", 0.2):
            session.interrupt()
            started: float = time.monotonic()
            self.wait(session, lambda: session.status == "idle")
        self.assertGreaterEqual(time.monotonic() - started, 0.2)
        self.assertEqual(self.notices(session), ["Stopped."])
        self.assertEqual(session.conversation_id, "session-1")
        # The next message starts the program again and carries the conversation on, without new instructions.
        self.turn(session, "again")
        self.assertEqual(at(self.received("session/resume")[0], "sessionId"), "session-1")
        self.assertEqual(self.read("prompt-1.json"), [{"type": "text", "text": "again"}])
        self.assertEqual(self.texts(session)[-1], "Hello there, again")

    def test_nothing_is_allowed_while_stopping(self) -> None:
        session: AcpSession = self.session()
        session.send("late")
        self.wait(session, lambda: self.texts(session) == ["Working on it"])
        session.interrupt()
        self.wait(session, lambda: session.status == "idle")
        # Even a tool that needs no approval is not allowed once the turn is being stopped.
        self.assertEqual(at(self.read("decision-late.json"), "result"), {"outcome": {"outcome": "cancelled"}})
        self.assertEqual(self.entries(session, "Approval"), [])
        self.assertEqual(self.notices(session), ["Stopped."])

    def test_stop_before_the_session_is_open(self) -> None:
        session: AcpSession = self.session()
        session.send("hello")
        self.assertEqual(session.status, "starting")
        session.interrupt()
        self.assertEqual((session.status, self.notices(session)), ("idle", ["Stopped."]))
        self.assertEqual(self.texts(session), [])
        self.turn(session, "hello again")
        self.assertEqual(self.texts(session), ["Hello there, hello again"])

    def test_signed_out_start_then_sign_in(self) -> None:
        self.flag("signed-out")
        session: AcpSession = self.session()
        session.warm()
        self.wait(session, lambda: session.account.signed_in is False)
        # A quiet start says nothing; the panel shows its sign-in button from the account alone.
        self.assertEqual((session.transcript.entries, session.status, session.conversation_id), ([], "idle", ""))
        session.send("hello")
        self.wait(session, lambda: session.status == "idle")
        notice: object = self.entries(session, "Notice")[0]
        self.assertEqual((getattr(notice, "text"), getattr(notice, "error")), ("Sign in to Google to start.", True))
        self.assertEqual(self.texts(session), [])
        session.sign_in()
        self.assertTrue(session.signing_in)
        self.assertEqual(
            self.notices(session)[-1],
            "Finish signing in to Google in your browser. This chat updates when you are done.",
        )
        # A second click while signing in does nothing.
        session.sign_in()
        self.wait(session, lambda: session.account.signed_in is True)
        self.assertFalse(session.signing_in)
        self.assertEqual(self.received("authenticate"), [{"methodId": "oauth-personal"}])
        self.turn(session, "hello")
        self.assertEqual(self.texts(session), ["Hello there, hello"])

    def test_sign_in_starts_the_program_and_a_message_waits_for_it(self) -> None:
        self.flag("signed-out", "no-personal")
        session: AcpSession = self.session()
        session.sign_in()
        self.assertTrue(session.signing_in)
        session.send("hello")
        self.assertEqual(session.status, "starting")
        self.wait(session, lambda: session.status == "idle")
        # Without the personal sign-in, the first method that is neither a key nor a terminal is used.
        self.assertEqual(self.received("authenticate"), [{"methodId": "oauth-business"}])
        self.assertEqual((session.signing_in, session.account.signed_in), (False, True))
        self.assertEqual(self.texts(session), ["Hello there, hello"])

    def test_failed_sign_in_and_no_way_to_sign_in(self) -> None:
        self.flag("signed-out", "auth-fails")
        session: AcpSession = self.session()
        session.sign_in()
        session.send("hello")
        self.wait(session, lambda: not session.signing_in and session.status == "idle")
        failure: object = self.entries(session, "Notice")[-1]
        self.assertEqual(
            (getattr(failure, "text"), getattr(failure, "error")),
            ("Sign-in did not finish: The browser window was closed", True),
        )
        self.assertEqual(self.texts(session), [])
        session.close()
        # Only a terminal sign-in is offered: authenticate cannot run it.
        self.flag("only-terminal")
        other: AcpSession = self.session()
        other.sign_in()
        self.wait(other, lambda: bool(self.notices(other)))
        self.assertEqual(
            self.notices(other),
            ["Antigravity did not offer a way to sign in from here. Run agy in a terminal once to sign in."],
        )
        self.assertFalse(other.signing_in)
        self.assertEqual(len(self.received("authenticate")), 1)

    def test_sign_in_without_a_method_checks_whether_someone_is_signed_in(self) -> None:
        self.flag("no-methods")
        session: AcpSession = self.session()
        session.sign_in()
        session.send("hello")
        self.wait(session, lambda: session.status == "idle" and bool(self.texts(session)))
        self.assertEqual(
            self.notices(session),
            ["Antigravity did not offer a way to sign in from here. Run agy in a terminal once to sign in."],
        )
        self.assertEqual((session.signing_in, session.account.signed_in), (False, True))
        self.assertEqual(self.texts(session), ["Hello there, hello"])
        self.assertEqual(self.received("authenticate"), [])

    def test_sign_out_needs_the_agents_help(self) -> None:
        session: AcpSession = self.session()
        session.sign_out()
        self.assertEqual(self.notices(session), ["Wait for Antigravity to connect before signing out."])
        self.ready(session)
        session.sign_out()
        self.assertEqual(self.notices(session)[-1], "Run agy in a terminal and type /logout to sign out.")
        self.assertIs(session.account.signed_in, True)
        session.send("wait")
        self.wait(session, lambda: bool(self.texts(session)))
        session.sign_out()
        self.assertEqual(self.notices(session)[-1], "Stop the current reply before signing out.")
        self.assertEqual(self.received("logout"), [])

    def test_sign_out_through_the_agent(self) -> None:
        self.flag("logout")
        session: AcpSession = self.session()
        self.ready(session)
        session.sign_out()
        self.wait(session, lambda: session.account.signed_in is False)
        self.assertEqual(self.notices(session), ["Signed out of Google."])
        self.assertEqual(session.conversation_id, "")
        self.turn(session, "hello")
        self.assertEqual(self.notices(session)[-1], "Sign in to Google to start.")

    def test_saved_choices_are_made_through_config_options(self) -> None:
        self.saved = ("gemini-flash", "auto_edit", "high")
        session: AcpSession = self.session()
        self.ready(session)
        self.wait(
            session, lambda: (session.model, session.mode, session.effort) == ("gemini-flash", "auto_edit", "high")
        )
        self.assertEqual(
            self.received("session/set_config_option"),
            [
                {"sessionId": "session-1", "configId": "model", "value": "gemini-flash"},
                {"sessionId": "session-1", "configId": "approval", "value": "auto_edit"},
                {"sessionId": "session-1", "configId": "thinking", "value": "high"},
            ],
        )
        session.set_effort("low")
        self.wait(session, lambda: session.effort == "low")
        # A value the agent does not offer, and the value already in use, ask for nothing.
        session.set_model("no-such-model")
        session.set_effort("low")
        # "Default" goes back to what the session opened with.
        session.set_model("default")
        self.wait(session, lambda: session.model == "gemini-pro")
        # A mode the agent itself calls "default" is asked for like any other.
        session.set_mode("default")
        self.wait(session, lambda: session.mode == "default")
        self.assertEqual(len(self.received("session/set_config_option")), 6)
        self.assertEqual(at(self.received("session/set_config_option")[5], "value"), "default")
        self.assertEqual(self.notices(session), [])

    def test_saved_choices_are_made_through_the_older_fields(self) -> None:
        self.flag("legacy")
        self.saved = ("gemini-flash", "auto_edit", "high")
        session: AcpSession = self.session()
        self.ready(session)
        self.wait(session, lambda: (session.model, session.mode) == ("gemini-flash", "auto_edit"))
        self.assertEqual(self.received("session/set_model"), [{"sessionId": "session-1", "modelId": "gemini-flash"}])
        self.assertEqual(self.received("session/set_mode"), [{"sessionId": "session-1", "modeId": "auto_edit"}])
        self.assertEqual(self.received("session/set_config_option"), [])
        # No thinking levels are offered this way; a model without a name is shown by its id.
        self.assertEqual((session.efforts(""), session.effort), ((), ""))
        self.assertEqual(getattr(session.models[2], "label"), "gemini-flash")
        self.assertEqual(session.modes, (("default", "Ask first"), ("auto_edit", "Edit automatically")))
        # The agent changes its own mode.
        self.turn(session, "mode default")
        self.assertEqual(session.mode, "default")

    def test_agent_changes_its_own_settings(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "options")
        self.assertEqual(session.effort, "high")
        self.turn(session, "mode auto_edit")
        self.assertEqual(session.mode, "auto_edit")

    def test_refused_change_is_reported_and_nothing_offered_is_fine(self) -> None:
        self.flag("set-fails")
        session: AcpSession = self.session()
        self.ready(session)
        session.set_effort("high")
        self.wait(session, lambda: bool(self.notices(session)))
        self.assertEqual(self.notices(session), ["Antigravity: That value is not offered"])
        self.assertEqual(session.effort, "medium")
        session.close()
        # An agent that offers nothing to choose still chats.
        self.flag("bare")
        bare: AcpSession = self.session()
        self.turn(bare, "hello")
        self.assertEqual((bare.models, bare.modes, bare.efforts(""), bare.mode, bare.effort), ([], (), (), "", ""))
        bare.set_model("gemini-flash")
        bare.set_mode("auto_edit")
        self.assertEqual(self.texts(bare), ["Hello there, hello"])

    def test_history_conversation_is_resumed(self) -> None:
        self.flag("resume", "load")
        session: AcpSession = self.session()
        session.resume("session-9")
        self.assertEqual(session.conversation_id, "session-9")
        self.turn(session, "hello")
        resumed: object = self.received("session/resume")[0]
        self.assertEqual((at(resumed, "sessionId"), at(resumed, "cwd")), ("session-9", str(self.root)))
        self.assertEqual(len(cast(list[object], at(resumed, "mcpServers"))), 2)
        self.assertEqual((self.received("session/new"), self.received("session/load")), ([], []))
        # The conversation was instructed when it began.
        self.assertEqual(self.read("prompt-1.json"), [{"type": "text", "text": "hello"}])
        self.assertEqual(at(self.received("session/prompt")[0], "sessionId"), "session-9")
        self.assertEqual((session.conversation_id, self.notices(session)), ("session-9", []))

    def test_history_conversation_is_loaded_without_showing_it_again(self) -> None:
        self.flag("load")
        session: AcpSession = self.session()
        session.resume("session-9")
        self.turn(session, "hello")
        self.assertEqual(at(self.received("session/load")[0], "sessionId"), "session-9")
        self.assertEqual(self.texts(session), ["Hello there, hello"])
        self.assertEqual(self.entries(session, "ToolCall"), [])
        self.assertEqual(session.conversation_id, "session-9")

    def test_agent_that_cannot_reopen_starts_a_new_conversation(self) -> None:
        session: AcpSession = self.session()
        session.resume("session-9")
        self.turn(session, "hello")
        self.assertEqual(
            self.notices(session), ["Antigravity cannot reopen earlier conversations, so this chat starts a new one."]
        )
        self.assertEqual(session.conversation_id, "session-1")
        self.assertEqual(len(cast(list[object], self.read("prompt-1.json"))), 2)
        self.assertEqual(self.texts(session), ["Hello there, hello"])

    def test_failed_resume_falls_back_to_a_new_conversation(self) -> None:
        self.flag("resume", "resume-fails")
        session: AcpSession = self.session()
        session.resume("gone")
        self.turn(session, "hello")
        self.assertEqual(
            self.notices(session), ["The earlier conversation could not be reopened, so this message starts a new one."]
        )
        self.assertEqual(session.conversation_id, "session-1")
        self.assertEqual(len(cast(list[object], self.read("prompt-1.json"))), 2)
        self.assertEqual(self.texts(session), ["Hello there, hello"])

    def test_session_that_cannot_open_is_reported(self) -> None:
        self.flag("new-fails")
        session: AcpSession = self.session()
        self.turn(session, "hello")
        failure: object = self.entries(session, "Notice")[0]
        self.assertEqual(
            (getattr(failure, "text"), getattr(failure, "error")),
            ("Antigravity: The workspace cannot be opened", True),
        )
        self.assertIsNone(session.account.signed_in)

    def test_requests_this_app_does_not_serve_are_refused(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "files")
        reply: object = self.read("fs-reply.json")
        self.assertEqual(at(reply, "error"), {"code": -32601, "message": "Not supported by this app."})
        self.assertEqual((self.notices(session), self.texts(session)), ([], ["I cannot read files here."]))

    def test_stop_reasons_and_errors(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "length")
        self.turn(session, "steps")
        self.turn(session, "refuse")
        self.turn(session, "error")
        self.assertEqual(
            self.notices(session),
            [
                "The reply was cut off at the length limit.",
                "Antigravity stopped after its step limit.",
                "Antigravity declined to answer.",
                "Antigravity: The model is overloaded",
            ],
        )
        errors: list[bool] = []
        notice: object
        for notice in self.entries(session, "Notice"):
            errors.append(bool(getattr(notice, "error")))
        self.assertEqual(errors, [False, False, False, True])
        self.assertIs(session.account.signed_in, True)
        # The sign-in ran out during a turn.
        self.turn(session, "signedout")
        self.assertEqual(self.notices(session)[-1], "Antigravity: Authentication required")
        self.assertIs(session.account.signed_in, False)

    def test_thinking_and_updates_for_another_session(self) -> None:
        session: AcpSession = self.session()
        session.send("think")
        self.wait(session, lambda: session.transcript.thinking)
        self.assertEqual(session.status, "working")
        self.flag("go")
        self.wait(session, lambda: session.status == "idle")
        self.assertFalse(session.transcript.thinking)
        self.turn(session, "other")
        self.assertEqual(self.texts(session), ["Thought it through.", "For you."])

    def test_program_exit_mid_turn_is_reported(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "die")
        notice: object = self.entries(session, "Notice")[-1]
        self.assertEqual(getattr(notice, "text"), "Antigravity exited (code 3).\nfatal: out of memory")
        self.assertTrue(getattr(notice, "error"))
        self.assertEqual(self.texts(session), ["Half a"])
        self.assertFalse(getattr(self.entries(session, "AssistantText")[0], "streaming"))
        self.assertEqual(session.conversation_id, "session-1")

    def test_unsupported_protocol_version_is_reported(self) -> None:
        self.flag("old-protocol")
        session: AcpSession = self.session()
        self.turn(session, "hello")
        self.assertEqual(self.notices(session), ["Antigravity uses a protocol version this app does not support (9)."])
        self.assertEqual(self.received("session/new"), [])

    def test_missing_program_and_one_that_cannot_start(self) -> None:
        found: list[bool] = [False]

        def prepare() -> Launch:
            if not found[0]:
                raise self.provider.LaunchError("Antigravity was not found.")
            return self.launch()

        session: AcpSession = self.session(prepare)
        session.warm()
        self.assertEqual((session.missing_cli, session.transcript.entries), (True, []))
        session.send("hello")
        self.assertEqual((session.status, self.notices(session)), ("idle", ["Antigravity was not found."]))
        session.sign_in()
        self.assertFalse(session.signing_in)
        found[0] = True
        self.turn(session, "hello")
        self.assertFalse(session.missing_cli)
        self.assertEqual(self.texts(session), ["Hello there, hello"])

        def broken() -> Launch:
            return cast("Launch", self.provider.Launch(command=[str(self.root / "missing.exe")], cwd=str(self.root)))

        other: AcpSession = self.session(broken)
        other.warm()
        self.assertEqual(other.transcript.entries, [])
        other.send("hello")
        self.assertEqual(other.status, "idle")
        self.assertTrue(self.notices(other)[0].startswith("Antigravity could not start: "))
        self.assertFalse(other.missing_cli)

    def test_relaunch_carries_the_conversation_on(self) -> None:
        self.flag("resume")
        session: AcpSession = self.session()
        # Nothing runs yet, so there is nothing to restart.
        session.relaunch()
        self.assertEqual(self.received("initialize"), [])
        self.turn(session, "hello")
        session.relaunch()
        self.wait(session, lambda: len(self.received("session/resume")) == 1)
        self.assertEqual(at(self.received("session/resume")[0], "sessionId"), "session-1")
        self.assertEqual(len(self.received("initialize")), 2)
        # A running turn finishes first.
        session.send("wait")
        self.wait(session, lambda: self.texts(session)[-1:] == ["Working on it"])
        session.relaunch()
        self.assertEqual(len(self.received("initialize")), 2)
        session.interrupt()
        self.wait(session, lambda: len(self.received("session/resume")) == 2)
        self.assertEqual((session.status, self.notices(session)), ("idle", ["Stopped."]))
        self.turn(session, "again")
        self.assertEqual(self.texts(session)[-1], "Hello there, again")
        self.assertEqual(len(self.received("session/new")), 1)

    def test_tool_ids_of_another_run_are_new_calls(self) -> None:
        self.flag("resume")
        session: AcpSession = self.session()
        self.turn(session, "tool")
        session.relaunch()
        self.wait(session, lambda: len(self.received("session/resume")) == 1)
        # The restarted program numbers its calls from the start again.
        self.turn(session, "tool")
        statuses: list[object] = []
        tool: object
        for tool in self.entries(session, "ToolCall"):
            statuses.append(getattr(tool, "status"))
        self.assertEqual(statuses, ["done", "done"])

    def test_new_chat_forgets_the_conversation(self) -> None:
        session: AcpSession = self.session()
        self.turn(session, "hello")
        session.attach(cast("Attachment", self.attachments.text("notes.txt", "x")))
        session.reset()
        self.assertEqual((session.transcript.entries, session.conversation_id, session.attachments), ([], "", []))
        self.assertEqual((session.status, session.model), ("idle", ""))
        self.turn(session, "hello")
        # A new program and a new session, instructed again.
        self.assertEqual(len(self.received("session/new")), 2)
        self.assertEqual(len(cast(list[object], self.read("prompt-1.json"))), 2)


if __name__ == "__main__":
    unittest.main()
