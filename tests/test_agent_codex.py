"""Codex chat session, driven by a stand-in app-server that speaks Codex's JSON-RPC lines."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import textwrap
import time
import tomllib
import unittest
from collections.abc import Callable, Sequence
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, TypeAlias, cast
from unittest.mock import patch

if TYPE_CHECKING:
    from drawing_app.agent.attachments import Attachment
    from drawing_app.agent.codex import CodexSession
    from drawing_app.agent.provider import Launch, McpServer, ModelChoice

JsonObject: TypeAlias = dict[str, object]

ROOT: Path = Path(__file__).resolve().parents[1]

# A minimal Codex app-server: handshake, account, models, threads, and turns scripted by the message's words.
FAKE_SERVER: str = textwrap.dedent("""
    import json, sys
    from pathlib import Path

    with open("starts.jsonl", "a") as log:
        log.write(json.dumps(sys.argv[1:]) + "\\n")

    def efforts(*levels):
        return [{"reasoningEffort": level, "description": ""} for level in levels]

    MODELS = [
        {"id": "gpt-hidden", "model": "gpt-hidden", "displayName": "Hidden", "description": "Internal",
         "hidden": True, "isDefault": False, "defaultReasoningEffort": "low",
         "supportedReasoningEfforts": efforts("low")},
        {"id": "gpt-main", "model": "gpt-main", "displayName": "GPT Main", "description": "For complex work",
         "hidden": False, "isDefault": True, "defaultReasoningEffort": "medium",
         "supportedReasoningEfforts": efforts("low", "medium", "high", "medium")},
        {"id": "gpt-small", "model": "gpt-small", "displayName": "", "description": "Fast",
         "hidden": False, "isDefault": False, "defaultReasoningEffort": "low",
         "supportedReasoningEfforts": efforts("low", "high")},
    ]
    state = {"signed": not Path("signed-out").exists(), "thread": "", "turns": 0, "items": 0, "asks": 0}
    lines = iter(sys.stdin)

    def emit(message):
        sys.stdout.write(json.dumps(message) + "\\n")
        sys.stdout.flush()

    def notify(method, params):
        emit({"method": method, "params": params, "emittedAtMs": 1})

    def reply(message, result):
        emit({"id": message["id"], "result": result})

    def refuse(message, text, code=-32600):
        emit({"id": message["id"], "error": {"code": code, "message": text}})

    def read():
        message = json.loads(next(lines))
        with open("received.jsonl", "a") as log:
            log.write(json.dumps(message) + "\\n")
        return message

    def ask(identifier, method, params):
        # Ask the app something and return its answer; its other requests are served meanwhile.
        emit({"id": identifier, "method": method, "params": params})
        while True:
            message = read()
            if "method" not in message and message.get("id") == identifier:
                with open("answers.jsonl", "a") as log:
                    log.write(json.dumps({"method": method, "answer": message}) + "\\n")
                notify("serverRequest/resolved", {"threadId": state["thread"], "requestId": identifier})
                return message
            serve(message)

    def interrupted(answered=True):
        # Serve requests until the app interrupts the turn.
        while True:
            message = read()
            if message.get("method") == "turn/interrupt":
                if answered:
                    reply(message, {})
                    return
                continue
            serve(message)

    def started(turn, item):
        notify("item/started", {"item": item, "threadId": state["thread"], "turnId": turn, "startedAtMs": 1})

    def completed(turn, item):
        notify("item/completed", {"item": item, "threadId": state["thread"], "turnId": turn, "completedAtMs": 2})

    def did(turn, item, **result):
        # One piece of work from its start to its end.
        state["items"] += 1
        item = dict(item, id="item-%d" % state["items"])
        started(turn, dict(item, status="inProgress"))
        completed(turn, dict(item, **result))

    def say(turn, text, kind="agentMessage"):
        state["items"] += 1
        identifier = "msg-%d" % state["items"]
        started(turn, {"type": kind, "id": identifier, "text": ""})
        delta = "item/agentMessage/delta" if kind == "agentMessage" else "item/plan/delta"
        for part in (text[: len(text) // 2], text[len(text) // 2 :]):
            notify(delta, {"threadId": state["thread"], "turnId": turn, "itemId": identifier, "delta": part})
        completed(turn, {"type": kind, "id": identifier, "text": text})

    def finish(turn, status="completed", error=None):
        notify("turn/completed", {"threadId": state["thread"],
                                  "turn": {"id": turn, "items": [], "status": status, "error": error}})

    def approval(turn, server, tool, arguments, question=None):
        # An MCP tool call that Codex asks about before it runs, as codex-cli 0.157 does.
        state["items"] += 1
        call = {"type": "mcpToolCall", "id": "call-%d" % state["items"], "server": server, "tool": tool,
                "arguments": arguments}
        started(turn, dict(call, status="inProgress"))
        state["asks"] += 1
        answer = ask(state["asks"] - 1, "mcpServer/elicitation/request", {
            "threadId": state["thread"], "turnId": turn, "serverName": server, "mode": "form",
            "_meta": {"codex_approval_kind": "mcp_tool_call", "persist": ["session", "always"],
                      "tool_description": "Does something", "tool_params": arguments},
            "message": question or 'Allow the %s MCP server to run tool "%s"?' % (server, tool),
            "requestedSchema": {"type": "object", "properties": {}}})
        if answer["result"]["action"] == "accept":
            completed(turn, dict(call, status="completed", result={"content": [{"type": "text", "text": "ran"}]}))
        else:
            completed(turn, dict(call, status="failed", error={"message": "user rejected MCP tool call"}))

    def turn(message):
        if Path("turn-fails").exists():
            refuse(message, "turn refused")
            return
        state["turns"] += 1
        name = "turn-%d" % state["turns"]
        thread = state["thread"]
        reply(message, {"turn": {"id": name, "items": [], "status": "inProgress", "error": None}})
        notify("turn/started", {"threadId": thread, "turn": {"id": name, "items": [], "status": "inProgress"}})
        entries = message["params"]["input"]
        for entry in entries:
            if entry["type"] == "localImage":
                picture = Path(entry["path"])
                Path("picture.json").write_text(json.dumps(
                    {"path": str(picture), "suffix": picture.suffix, "bytes": picture.read_bytes().hex()}))
        words = entries[0]["text"].split("\\n\\n")[-1]
        parts = words.split()
        if words.startswith("tools"):
            started(name, {"type": "reasoning", "id": "think-1", "summary": [], "content": []})
            completed(name, {"type": "reasoning", "id": "think-1", "summary": [], "content": []})
            did(name, {"type": "commandExecution", "command": "dir", "cwd": "."},
                status="completed", aggregatedOutput="notes.txt", exitCode=0)
            did(name, {"type": "fileChange", "changes": [
                {"path": "a.txt", "kind": {"type": "add"}, "diff": "+a"},
                {"path": "b.txt", "kind": {"type": "update"}, "diff": ""}]}, status="completed")
            did(name, {"type": "mcpToolCall", "server": "blender", "tool": "scene_info", "arguments": {}},
                status="completed", result={"content": [{"type": "text", "text": "3 strokes"}]})
            did(name, {"type": "mcpToolCall", "server": "blender", "tool": "draw_stroke",
                       "arguments": {"kind": "pipe"}}, status="failed", error={"message": "the app is busy"})
            did(name, {"type": "mcpToolCall", "server": "rhino", "tool": "run_python",
                       "arguments": {"script": "print(1)"}}, status="completed",
                result={"content": [{"type": "text", "text": "Traceback"}], "isError": True})
            did(name, {"type": "commandExecution", "command": "del notes.txt", "cwd": "."},
                status="declined", aggregatedOutput=None)
            did(name, {"type": "webSearch", "query": "blender pipes"})
            did(name, {"type": "imageView", "path": "sketch.png"})
            did(name, {"type": "contextCompaction"})
            did(name, {"type": "userMessage", "content": []})
            say(name, "Done with the tools")
            finish(name)
        elif words.startswith("approve"):
            # "approve <server> <tool>", or "approve-unnamed" for a question that does not name the tool.
            server = parts[1] if len(parts) > 1 else "blender"
            tool = parts[2] if len(parts) > 2 else "execute_python"
            approval(name, server, tool, {"code": "print(1)"}, "Allow this?" if parts[0].endswith("unnamed") else None)
            say(name, "Done with the tool")
            finish(name)
        elif words == "command":
            item = {"type": "commandExecution", "id": "cmd-item", "command": "del notes.txt", "cwd": "."}
            started(name, dict(item, status="inProgress"))
            answer = ask("cmd-1", "item/commandExecution/requestApproval", {
                "threadId": thread, "turnId": name, "itemId": "cmd-item", "command": "del notes.txt",
                "reason": "needs to write outside the sandbox", "startedAtMs": 1})
            status = "declined" if answer["result"]["decision"] == "decline" else "completed"
            completed(name, dict(item, status=status, aggregatedOutput=""))
            say(name, "Command handled")
            finish(name)
        elif words == "patch":
            item = {"type": "fileChange", "id": "patch-item",
                    "changes": [{"path": "plan.md", "kind": {"type": "add"}, "diff": "+plan"}]}
            started(name, dict(item, status="inProgress"))
            answer = ask(7, "item/fileChange/requestApproval", {
                "threadId": thread, "turnId": name, "itemId": "patch-item", "reason": "writes a file",
                "startedAtMs": 1})
            status = "declined" if answer["result"]["decision"] == "decline" else "completed"
            completed(name, dict(item, status=status))
            say(name, "Patch handled")
            finish(name)
        elif words == "unsupported":
            ask(20, "item/tool/requestUserInput", {"threadId": thread, "turnId": name, "itemId": "q",
                                                   "isBlocking": True, "questions": []})
            ask(21, "mcpServer/elicitation/request", {
                "threadId": thread, "serverName": "blender", "mode": "form", "message": "Your name?",
                "requestedSchema": {"type": "object", "properties": {"name": {"type": "string"}}}})
            ask(22, "item/permissions/requestApproval", {"threadId": thread, "turnId": name, "itemId": "p",
                                                         "cwd": ".", "permissions": {}, "startedAtMs": 1})
            ask(23, "item/tool/call", {"threadId": thread, "turnId": name, "callId": "c", "tool": "x",
                                       "arguments": {}})
            say(name, "Carried on")
            finish(name)
        elif words in ("wait", "ignore"):
            started(name, {"type": "agentMessage", "id": "slow", "text": ""})
            notify("item/agentMessage/delta", {"threadId": thread, "turnId": name, "itemId": "slow",
                                               "delta": "Working on it"})
            interrupted(answered=words == "wait")
            finish(name, "interrupted")
        elif words == "pending":
            # A question the app never answers: the turn is interrupted instead.
            call = {"type": "mcpToolCall", "id": "call-pending", "server": "blender", "tool": "execute_python",
                    "arguments": {"code": "print(2)"}}
            started(name, dict(call, status="inProgress"))
            emit({"id": 40, "method": "mcpServer/elicitation/request", "params": {
                "threadId": thread, "turnId": name, "serverName": "blender", "mode": "form",
                "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_params": {"code": "print(2)"}},
                "message": 'Allow the blender MCP server to run tool "execute_python"?',
                "requestedSchema": {"type": "object", "properties": {}}}})
            interrupted()
            notify("serverRequest/resolved", {"threadId": thread, "requestId": 40})
            finish(name, "interrupted")
        elif words == "exit":
            notify("item/agentMessage/delta", {"threadId": thread, "turnId": name, "itemId": "last",
                                               "delta": "About to"})
            sys.stderr.write("boom\\n")
            sys.stderr.flush()
            sys.exit(3)
        elif words == "fail":
            notify("error", {"threadId": thread, "turnId": name, "willRetry": True,
                             "error": {"message": "reconnecting"}})
            notify("error", {"threadId": thread, "turnId": name, "willRetry": False,
                             "error": {"message": "quota exceeded"}})
            finish(name, "failed", {"message": "quota exceeded", "codexErrorInfo": "usageLimitExceeded"})
        elif words == "unauthorized":
            state["signed"] = False
            finish(name, "failed", {"message": "sign in again", "codexErrorInfo": "unauthorized"})
        elif words == "foreign":
            notify("item/agentMessage/delta", {"threadId": "another-thread", "turnId": "x", "itemId": "ghost",
                                               "delta": "not for this chat"})
            say(name, "Only this")
            finish(name)
        elif words == "plan":
            say(name, "1. Look\\n2. Draw", kind="plan")
            say(name, "Planned")
            finish(name)
        elif words == "reroute":
            notify("model/rerouted", {"threadId": thread, "turnId": name, "fromModel": "gpt-main",
                                      "toModel": "gpt-safe", "reason": "highRiskCyberActivity"})
            notify("thread/settings/updated", {"threadId": thread,
                                               "threadSettings": {"model": "gpt-safe", "effort": "low"}})
            say(name, "Rerouted")
            finish(name)
        else:
            say(name, "Hello there, " + words)
            finish(name)

    def serve(message):
        method = message.get("method")
        params = message.get("params") or {}
        if "id" not in message:
            return
        if method == "initialize":
            if Path("old-codex").exists():
                refuse(message, "this client is not supported")
                return
            reply(message, {
                "userAgent": "drawing_intelligence/0.999.1 (Windows 10.0.26300; x86_64) (drawing_intelligence; 1.0.0)",
                "codexHome": "home", "platformFamily": "windows", "platformOs": "windows"})
            notify("remoteControl/status/changed", {"status": "disabled"})
            notify("account/updated", {"authMode": "chatgpt", "planType": "plus"})
        elif method == "account/read":
            custom = Path("account.json")
            if custom.exists():
                reply(message, json.loads(custom.read_text()))
            elif state["signed"]:
                reply(message, {"account": {"type": "chatgpt", "email": "artist@example.com", "planType": "plus"},
                                "requiresOpenaiAuth": True})
            else:
                reply(message, {"account": None, "requiresOpenaiAuth": True})
        elif method == "model/list":
            reply(message, {"data": MODELS, "nextCursor": None})
        elif method == "thread/start":
            state["thread"] = "thread-1"
            settings = Path("settings-model.txt")
            model = settings.read_text() if settings.exists() else "gpt-main"
            reply(message, {"thread": {"id": "thread-1", "turns": []}, "model": model, "modelProvider": "openai",
                            "reasoningEffort": "medium"})
            notify("thread/started", {"thread": {"id": "thread-1"}})
            for name, status in (("blender", "starting"), ("blender", "ready"), ("rhino", "failed"), ("", "ready")):
                notify("mcpServer/startupStatus/updated",
                       {"threadId": "thread-1", "name": name, "status": status, "error": None})
        elif method == "thread/resume":
            if Path("no-resume").exists():
                refuse(message, "no rollout found for thread id " + params["threadId"])
                return
            state["thread"] = params["threadId"]
            reply(message, {"thread": {"id": params["threadId"], "turns": []}, "model": "gpt-small",
                            "modelProvider": "openai", "reasoningEffort": "high"})
        elif method == "turn/start":
            turn(message)
        elif method == "turn/interrupt":
            reply(message, {})
        elif method == "account/login/start":
            reply(message, {"type": "chatgpt", "loginId": "login-1", "authUrl": "https://auth.example.com/login?id=1"})
            if Path("login-fails").exists():
                notify("account/login/completed", {"loginId": "login-1", "success": False, "error": "denied"})
            else:
                state["signed"] = True
                notify("account/login/completed", {"loginId": "login-1", "success": True, "error": None})
        elif method == "account/logout":
            state["signed"] = False
            reply(message, {})
            notify("account/updated", {"authMode": None, "planType": None})
        else:
            refuse(message, "Method not found", -32601)

    try:
        while True:
            serve(read())
    except StopIteration:
        pass
    """)


def module(name: str, path: str) -> ModuleType:
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: result}):
        spec.loader.exec_module(result)
    return result


def load_agent(names: Sequence[str]) -> dict[str, ModuleType]:
    """Agent modules loaded by file into a stand-in package, each after the ones it imports."""
    package: ModuleType = ModuleType("_chat")
    setattr(package, "__path__", [])
    loaded: dict[str, ModuleType] = {"_chat": package}
    name: str
    for name in names:
        with patch.dict(sys.modules, loaded):
            loaded["_chat." + name] = module("_chat." + name, f"app/drawing_app/agent/{name}.py")
    return loaded


def at(value: object, *path: str | int) -> object:
    """The value at a path of keys and indexes in decoded JSON."""
    current: object = value
    key: str | int
    for key in path:
        if isinstance(key, int):
            assert isinstance(current, list)
            current = current[key]
        else:
            assert isinstance(current, dict)
            current = current[key]
    return current


class CodexSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        loaded: dict[str, ModuleType] = load_agent(("transcript", "attachments", "provider", "jsonrpc", "codex"))
        self.attachments: ModuleType = loaded["_chat.attachments"]
        self.provider: ModuleType = loaded["_chat.provider"]
        self.codex: ModuleType = loaded["_chat.codex"]
        self.folder: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.folder.name)
        (self.root / "codex.py").write_text(FAKE_SERVER, encoding="utf-8")
        self.sessions: list[CodexSession] = []
        # Sign-in pages the session asked to open; no browser opens in these tests.
        self.opened: list[str] = []

    def tearDown(self) -> None:
        session: CodexSession
        for session in self.sessions:
            session.close()
        self.folder.cleanup()

    def launch(
        self,
        model: str = "",
        permission_mode: str = "",
        effort: str = "",
        servers: tuple[McpServer, ...] = (),
        trusted: frozenset[tuple[str, str]] = frozenset(),
    ) -> Launch:
        return cast(
            "Launch",
            self.provider.Launch(
                command=[sys.executable, str(self.root / "codex.py")],
                cwd=str(self.root),
                system_prompt="You are inside a drawing app.",
                model=model,
                permission_mode=permission_mode,
                effort=effort,
                servers=servers,
                trusted_tools=trusted,
            ),
        )

    def session(self, prepare: Callable[[], Launch] | None = None) -> CodexSession:
        session: CodexSession = cast(
            "CodexSession", self.codex.CodexSession(prepare or self.launch, open_url=self.opened.append)
        )
        self.sessions.append(session)
        return session

    def wait(self, session: CodexSession, condition: Callable[[], bool]) -> None:
        deadline: float = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            session.poll()
            if condition():
                return
            time.sleep(0.01)
        self.fail(f"Timed out ({session.status}); transcript: {session.transcript.entries!r}")

    def reply(self, session: CodexSession, message: str, count: int = 1) -> None:
        """Send a message and wait for the turn to end with this many pieces of text in the transcript."""
        session.send(message)
        self.wait(session, lambda: session.status == "idle" and len(self.entries(session, "AssistantText")) == count)

    def entries(self, session: CodexSession, kind: str) -> list[object]:
        found: list[object] = []
        entry: object
        for entry in session.transcript.entries:
            if type(entry).__name__ == kind:
                found.append(entry)
        return found

    def notices(self, session: CodexSession) -> list[tuple[str, bool]]:
        found: list[tuple[str, bool]] = []
        entry: object
        for entry in self.entries(session, "Notice"):
            found.append((getattr(entry, "text"), getattr(entry, "error")))
        return found

    def lines(self, name: str) -> list[JsonObject]:
        """What the stand-in wrote to one of its logs, a JSON value per line."""
        path: Path = self.root / name
        found: list[JsonObject] = []
        line: str
        for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
            decoded: object = json.loads(line)
            found.append(decoded if isinstance(decoded, dict) else {"value": decoded})
        return found

    def received(self, method: str) -> list[JsonObject]:
        """The parameters of each message of this kind the stand-in received."""
        found: list[JsonObject] = []
        message: JsonObject
        for message in self.lines("received.jsonl"):
            if message.get("method") == method:
                found.append(cast(JsonObject, message.get("params")))
        return found

    def answers(self) -> list[tuple[object, object]]:
        """The method of each question the stand-in asked, with the result or error the app gave."""
        found: list[tuple[object, object]] = []
        entry: JsonObject
        for entry in self.lines("answers.jsonl"):
            answer: JsonObject = cast(JsonObject, entry["answer"])
            found.append((entry["method"], answer.get("result", answer.get("error"))))
        return found

    def test_handshake_names_the_app_and_fills_version_account_and_models(self) -> None:
        session: CodexSession = self.session()
        self.assertEqual((session.mode, session.status, session.conversation_id), ("", "idle", ""))
        session.warm()
        self.wait(session, lambda: bool(session.models) and session.account.signed_in is not None)
        self.assertTrue(session.running)
        self.assertEqual((session.status, session.transcript.entries, session.missing_cli), ("idle", [], False))
        self.assertEqual(session.version, "0.999.1")
        self.assertEqual(
            (session.account.email, session.account.plan, session.account.signed_in),
            ("artist@example.com", "ChatGPT Plus", True),
        )
        # The hidden model is left out, and "Default" comes first.
        described: list[tuple[str, str, str, tuple[str, ...], str, bool, str]] = []
        choice: ModelChoice
        for choice in session.models:
            described.append(
                (
                    choice.value,
                    choice.label,
                    choice.description,
                    choice.efforts,
                    choice.resolved,
                    choice.default,
                    choice.default_effort,
                )
            )
        self.assertEqual(
            described,
            [
                ("default", "Default", "Use your Codex settings", (), "", False, ""),
                ("gpt-main", "GPT Main", "For complex work", ("low", "medium", "high"), "gpt-main", True, "medium"),
                ("gpt-small", "gpt-small", "Fast", ("low", "high"), "gpt-small", False, "low"),
            ],
        )
        self.assertEqual(session.efforts(""), (("low", "Low"), ("medium", "Medium"), ("high", "High")))
        self.assertEqual(session.efforts("gpt-small"), (("low", "Low"), ("high", "High")))
        self.assertEqual(session.modes, (("default", "Ask before edits"), ("acceptEdits", "Edit workspace files")))
        self.assertEqual((session.mode, session.effort, session.model), ("default", "", ""))
        self.assertEqual(self.lines("starts.jsonl"), [{"value": ["app-server", "--listen", "stdio://"]}])
        self.assertEqual(
            self.received("initialize"),
            [
                {
                    "clientInfo": {"name": "drawing_intelligence", "title": "Drawing Intelligence", "version": "1.0.0"},
                    "capabilities": {"experimentalApi": False, "requestAttestation": False},
                }
            ],
        )
        self.wait(session, lambda: len(self.received("account/read")) == 2)
        messages: list[JsonObject] = self.lines("received.jsonl")
        methods: list[object] = []
        message: JsonObject
        for message in messages:
            methods.append(message.get("method"))
            # Codex's lines carry no JSON-RPC version.
            self.assertNotIn("jsonrpc", message)
        # The account is read again when Codex says it changed.
        self.assertEqual(methods, ["initialize", "initialized", "account/read", "model/list", "account/read"])
        self.assertEqual(self.received("account/read")[0], {"refreshToken": False})
        self.assertNotIn("id", messages[1])
        # Nothing was said in the chat, and no model was called.
        self.assertEqual((session.transcript.entries, self.received("thread/start")), ([], []))

    def account_of(self, answer: JsonObject) -> tuple[str, str, bool | None]:
        """The account a new session shows when Codex answers account/read with this."""
        (self.root / "account.json").write_text(json.dumps(answer), encoding="utf-8")
        session: CodexSession = self.session()
        session.warm()
        self.wait(session, lambda: session.account.signed_in is not None)
        session.close()
        return session.account.email, session.account.plan, session.account.signed_in

    def test_account_with_an_api_key_and_codex_that_needs_no_sign_in(self) -> None:
        key: JsonObject = {"account": {"type": "apiKey"}, "requiresOpenaiAuth": True}
        self.assertEqual(self.account_of(key), ("", "API key", True))
        # Another model provider is set up in Codex: there is nothing to sign in to.
        self.assertEqual(self.account_of({"account": None, "requiresOpenaiAuth": False}), ("", "", True))
        self.assertEqual(self.account_of({"account": None, "requiresOpenaiAuth": True}), ("", "", False))
        unknown: JsonObject = {"type": "chatgpt", "email": "artist@example.com", "planType": "unknown"}
        self.assertEqual(
            self.account_of({"account": unknown, "requiresOpenaiAuth": True}), ("artist@example.com", "", True)
        )
        business: JsonObject = {"type": "chatgpt", "email": None, "planType": "self_serve_business_usage_based"}
        self.assertEqual(
            self.account_of({"account": business, "requiresOpenaiAuth": True}),
            ("", "ChatGPT Self Serve Business Usage Based", True),
        )

    def test_mcp_servers_are_settings_codex_reads_as_toml(self) -> None:
        blender: McpServer = cast(
            "McpServer",
            self.provider.McpServer(
                "blender",
                r"C:\Program Files\Drawing Intelligence\engine\python.exe",
                ("-I", r"C:\Users\Ada Lovelace\app\mcp_server.py"),
                {"DRAWING_APP_CONFIG": r'C:\Users\Ada "Countess" Lovelace\config', "NOTE": "é 漢字 \x7f tab\there"},
            ),
        )
        rhino: McpServer = cast("McpServer", self.provider.McpServer("rhino", "router.exe"))
        arguments: list[str] = self.codex.server_arguments([blender, rhino])
        self.assertEqual((len(arguments), arguments[0], arguments[2]), (4, "-c", "-c"))
        key: str
        value: str
        key, value = arguments[1].split("=", 1)
        self.assertEqual(key, "mcp_servers.blender")
        self.assertNotIn("\n", value)
        self.assertEqual(
            tomllib.loads("server = " + value)["server"],
            {
                "command": blender.command,
                "args": list(blender.args),
                "env": blender.env,
                "enabled": True,
                "startup_timeout_sec": 30,
            },
        )
        key, value = arguments[3].split("=", 1)
        self.assertEqual(key, "mcp_servers.rhino")
        self.assertEqual(
            tomllib.loads("server = " + value)["server"],
            {"command": "router.exe", "args": [], "env": {}, "enabled": True, "startup_timeout_sec": 30},
        )
        self.assertEqual(self.codex.server_arguments([]), [])
        # The settings reach the process whole, past the command line's own quoting.
        session: CodexSession = self.session(lambda: self.launch(servers=(blender, rhino)))
        session.warm()
        self.wait(session, lambda: bool(session.models))
        self.assertEqual(self.lines("starts.jsonl"), [{"value": ["app-server", "--listen", "stdio://", *arguments]}])

    def test_reply_streams_into_one_text_with_the_thread_and_turn_settings(self) -> None:
        session: CodexSession = self.session(
            lambda: self.launch(model="gpt-small", permission_mode="acceptEdits", effort="high")
        )
        picture: Attachment = self.attachments.image("sketch.png", b"\x89PNG fake", "image/png", "C:/art/sketch.png")
        notes: Attachment = self.attachments.text("Scene summary", '{"objects": 3}')
        session.attach(picture)
        session.attach(notes)
        session.send("  draw a cube  ")
        self.assertEqual((session.status, session.attachments), ("starting", []))
        # A second message has to wait for the first.
        session.send("and a sphere")
        self.wait(session, lambda: session.status == "idle")
        texts: list[object] = self.entries(session, "AssistantText")
        self.assertEqual(len(texts), 1)
        self.assertEqual(
            (getattr(texts[0], "text"), getattr(texts[0], "streaming")), ("Hello there, draw a cube", False)
        )
        users: list[object] = self.entries(session, "UserMessage")
        self.assertEqual(len(users), 1)
        self.assertEqual(
            (getattr(users[0], "text"), getattr(users[0], "attachments")),
            ("draw a cube", ["sketch.png", "Scene summary"]),
        )
        self.assertEqual(
            (session.conversation_id, session.model, session.mode), ("thread-1", "gpt-small", "acceptEdits")
        )
        # The thread reports its effort; the servers it started are known by Claude Code's words.
        self.assertEqual(session.effort, "medium")
        self.assertEqual(session.servers, {"blender": "connected", "rhino": "failed"})
        self.assertEqual(
            self.received("thread/start"),
            [
                {
                    "cwd": str(self.root),
                    "approvalPolicy": "on-request",
                    "sandbox": "workspace-write",
                    "developerInstructions": "You are inside a drawing app.",
                }
            ],
        )
        turn: JsonObject = self.received("turn/start")[0]
        self.assertEqual(
            (turn["threadId"], turn["approvalPolicy"], turn["model"], turn["effort"]),
            ("thread-1", "on-request", "gpt-small", "high"),
        )
        self.assertEqual(
            turn["sandboxPolicy"],
            {
                "type": "workspaceWrite",
                "writableRoots": [str(self.root)],
                "networkAccess": False,
                "excludeTmpdirEnvVar": False,
                "excludeSlashTmp": False,
            },
        )
        # Text attachments travel in the message; the picture is a file Codex reads.
        self.assertEqual(
            at(turn, "input", 0),
            {
                "type": "text",
                "text": '<attachment name="sketch.png" path="C:/art/sketch.png" />\n\n'
                '<attachment name="Scene summary">\n{"objects": 3}\n</attachment>\n\ndraw a cube',
                "text_elements": [],
            },
        )
        self.assertEqual((len(cast(list[object], turn["input"])), at(turn, "input", 1, "type")), (2, "localImage"))
        seen: JsonObject = json.loads((self.root / "picture.json").read_text())
        self.assertEqual((seen["path"], seen["suffix"]), (at(turn, "input", 1, "path"), ".png"))
        self.assertEqual(bytes.fromhex(cast(str, seen["bytes"])), b"\x89PNG fake")
        written: Path = Path(cast(str, seen["path"]))
        self.assertTrue(written.is_file())
        # The same process and thread carry the conversation on.
        self.reply(session, "again", 2)
        self.assertEqual((len(self.received("thread/start")), len(self.received("turn/start"))), (1, 2))
        self.assertEqual((len(self.lines("starts.jsonl")), self.notices(session)), (1, []))
        session.close()
        # The pictures written for Codex go with its process.
        self.assertFalse(written.parent.exists())

    def test_default_settings_read_only_and_leave_the_model_to_codex(self) -> None:
        session: CodexSession = self.session()
        self.reply(session, "hello")
        self.assertEqual(at(self.received("thread/start"), 0, "sandbox"), "read-only")
        turn: JsonObject = self.received("turn/start")[0]
        self.assertEqual(turn["sandboxPolicy"], {"type": "readOnly", "networkAccess": False})
        self.assertNotIn("model", turn)
        # No effort was chosen: the answering model's own default is named.
        self.assertEqual(turn["effort"], "medium")
        self.assertEqual((session.model, session.mode), ("gpt-main", "default"))
        # Choices made in the panel apply from the next turn.
        session.set_mode("acceptEdits")
        session.set_effort("high")
        session.set_model("gpt-small")
        self.reply(session, "second", 2)
        turn = self.received("turn/start")[1]
        self.assertEqual(
            (turn["model"], turn["effort"], at(turn, "sandboxPolicy", "type")), ("gpt-small", "high", "workspaceWrite")
        )
        self.assertEqual((session.model, session.mode), ("gpt-small", "acceptEdits"))
        # A turn's model stays in force in Codex, so "Default" names the model of Codex's settings again.
        session.set_model("default")
        session.set_effort("default")
        session.set_mode("")
        self.reply(session, "third", 3)
        turn = self.received("turn/start")[2]
        self.assertEqual(
            (turn["model"], turn["effort"], at(turn, "sandboxPolicy", "type")), ("gpt-main", "medium", "readOnly")
        )
        self.reply(session, "fourth", 4)
        self.assertNotIn("model", self.received("turn/start")[3])
        self.assertEqual((session.model, self.notices(session)), ("gpt-main", []))

    def test_settings_model_the_account_is_not_offered_gives_way_once(self) -> None:
        (self.root / "settings-model.txt").write_text("gpt-secret", encoding="utf-8")
        session: CodexSession = self.session()
        self.reply(session, "hello")
        self.assertEqual(at(self.received("turn/start"), 0, "model"), "gpt-main")
        self.assertEqual(
            self.notices(session),
            [
                (
                    "Your Codex settings ask for gpt-secret, which this account can't use, so GPT Main answers "
                    "instead. Pick a model from the menu to change it.",
                    False,
                )
            ],
        )
        self.assertEqual(session.model, "gpt-main")
        self.reply(session, "again", 2)
        self.assertEqual(at(self.received("turn/start"), 1, "model"), "gpt-main")
        self.assertEqual(len(self.notices(session)), 1)
        # A model picked from the menu is used as it is.
        session.set_model("gpt-small")
        self.reply(session, "small", 3)
        self.assertEqual(at(self.received("turn/start"), 2, "model"), "gpt-small")

    def test_work_codex_does_is_shown_by_kind(self) -> None:
        session: CodexSession = self.session()
        self.reply(session, "tools please")
        shown: list[tuple[str, object, str, str]] = []
        entry: object
        for entry in self.entries(session, "ToolCall"):
            shown.append(
                (getattr(entry, "name"), getattr(entry, "input"), getattr(entry, "status"), getattr(entry, "result"))
            )
        self.assertEqual(
            shown,
            [
                ("Run command", {"command": "dir"}, "done", "notes.txt"),
                ("Edit files", {"description": "a.txt, b.txt"}, "done", ""),
                ("mcp__blender__scene_info", {}, "done", "3 strokes"),
                ("mcp__blender__draw_stroke", {"kind": "pipe"}, "error", "the app is busy"),
                ("mcp__rhino__run_python", {"script": "print(1)"}, "error", "Traceback"),
                ("Run command", {"command": "del notes.txt"}, "error", ""),
                ("Search the web", {"query": "blender pipes"}, "done", ""),
                ("View image", {"path": "sketch.png"}, "done", ""),
                ("Context compaction", {}, "done", ""),
            ],
        )
        # Reasoning and the echo of the user's message add nothing to the transcript.
        kinds: list[str] = []
        for entry in session.transcript.entries:
            kinds.append(type(entry).__name__)
        self.assertEqual(kinds, ["UserMessage", *["ToolCall"] * 9, "AssistantText"])
        self.assertFalse(session.transcript.thinking)
        self.assertEqual(getattr(self.entries(session, "AssistantText")[0], "text"), "Done with the tools")

    def test_mcp_tool_prompts_allow_deny_and_always(self) -> None:
        session: CodexSession = self.session()
        session.send("approve")
        self.wait(session, lambda: session.status == "waiting")
        approval: object = self.entries(session, "Approval")[0]
        # Codex names the tool only in its question.
        self.assertEqual(
            (getattr(approval, "tool_name"), getattr(approval, "input"), getattr(approval, "description")),
            (
                "mcp__blender__execute_python",
                {"code": "print(1)"},
                'Allow the blender MCP server to run tool "execute_python"?',
            ),
        )
        self.assertEqual(getattr(self.entries(session, "ToolCall")[0], "status"), "running")
        session.answer(getattr(approval, "request_id"), "allow")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.answers(), [("mcpServer/elicitation/request", {"action": "accept", "content": None})])
        tool: object = self.entries(session, "ToolCall")[0]
        self.assertEqual(
            (getattr(tool, "name"), getattr(tool, "status"), getattr(tool, "result")),
            ("mcp__blender__execute_python", "done", "ran"),
        )
        self.assertEqual(getattr(approval, "status"), "allowed")
        # Answering twice, or an unknown prompt, sends nothing.
        session.answer(getattr(approval, "request_id"), "deny")
        session.answer("no-such-prompt", "allow")
        session.send("approve")
        self.wait(session, lambda: session.status == "waiting")
        second: object = self.entries(session, "Approval")[1]
        session.answer(getattr(second, "request_id"), "deny")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.answers()[1], ("mcpServer/elicitation/request", {"action": "decline", "content": None}))
        self.assertEqual(getattr(second, "status"), "denied")
        denied: object = self.entries(session, "ToolCall")[1]
        self.assertEqual(
            (getattr(denied, "status"), getattr(denied, "result")), ("error", "user rejected MCP tool call")
        )
        session.send("approve")
        self.wait(session, lambda: session.status == "waiting")
        third: object = self.entries(session, "Approval")[2]
        session.answer(getattr(third, "request_id"), "always")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(
            self.answers()[2],
            ("mcpServer/elicitation/request", {"action": "accept", "content": None, "_meta": {"persist": "session"}}),
        )
        self.assertEqual(getattr(third, "status"), "always")
        # Allowed for the rest of the chat: a Codex that asks again is answered without a prompt.
        session.send("approve")
        self.wait(session, lambda: len(self.answers()) == 4 and session.status == "idle")
        self.assertEqual(self.answers()[3], ("mcpServer/elicitation/request", {"action": "accept", "content": None}))
        self.assertEqual(len(self.entries(session, "Approval")), 3)
        # Another tool of the same server still asks, and a new chat forgets what was allowed.
        session.send("approve blender delete_objects")
        self.wait(session, lambda: session.status == "waiting")
        self.assertEqual(getattr(self.entries(session, "Approval")[3], "tool_name"), "mcp__blender__delete_objects")
        session.reset()
        self.assertEqual((session.transcript.entries, session.conversation_id, session.running), ([], "", False))
        session.send("approve")
        self.wait(session, lambda: session.status == "waiting")
        self.assertEqual(len(self.entries(session, "Approval")), 1)

    def test_tools_that_need_no_approval_are_accepted_without_asking(self) -> None:
        trusted: frozenset[tuple[str, str]] = frozenset({("blender", "draw_stroke"), ("rhino", "get_context")})
        session: CodexSession = self.session(lambda: self.launch(trusted=trusted))
        self.reply(session, "approve blender draw_stroke")
        self.assertEqual(self.answers(), [("mcpServer/elicitation/request", {"action": "accept", "content": None})])
        self.assertEqual(self.entries(session, "Approval"), [])
        self.assertEqual(getattr(self.entries(session, "ToolCall")[0], "status"), "done")
        # The same tool name on another server is not the app's tool.
        session.send("approve other draw_stroke")
        self.wait(session, lambda: session.status == "waiting")
        asked: object = self.entries(session, "Approval")[0]
        self.assertEqual(getattr(asked, "tool_name"), "mcp__other__draw_stroke")
        session.answer(getattr(asked, "request_id"), "deny")
        self.wait(session, lambda: session.status == "idle")

    def test_question_that_does_not_name_its_tool_is_matched_to_the_running_call(self) -> None:
        trusted: frozenset[tuple[str, str]] = frozenset({("blender", "draw_stroke")})
        session: CodexSession = self.session(lambda: self.launch(trusted=trusted))
        session.send("approve-unnamed blender execute_python")
        self.wait(session, lambda: session.status == "waiting")
        asked: object = self.entries(session, "Approval")[0]
        self.assertEqual(
            (getattr(asked, "tool_name"), getattr(asked, "description")),
            ("mcp__blender__execute_python", "Allow this?"),
        )
        session.answer(getattr(asked, "request_id"), "always")
        self.wait(session, lambda: session.status == "idle")
        # The call Codex announced tells which tool it is, for trusting it too.
        self.reply(session, "approve-unnamed blender draw_stroke", 2)
        self.reply(session, "approve-unnamed blender execute_python", 3)
        self.assertEqual(len(self.entries(session, "Approval")), 1)
        self.assertEqual(len(self.answers()), 3)

    def test_command_and_file_prompts(self) -> None:
        session: CodexSession = self.session()
        session.send("command")
        self.wait(session, lambda: session.status == "waiting")
        command: object = self.entries(session, "Approval")[0]
        self.assertEqual(
            (getattr(command, "tool_name"), getattr(command, "input"), getattr(command, "description")),
            ("Run command", {"command": "del notes.txt"}, "needs to write outside the sandbox"),
        )
        # Codex's request ids can be text as well as numbers.
        self.assertEqual(getattr(command, "request_id"), '"cmd-1"')
        session.answer(getattr(command, "request_id"), "always")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.answers(), [("item/commandExecution/requestApproval", {"decision": "acceptForSession"})])
        self.assertEqual(
            (getattr(command, "status"), getattr(self.entries(session, "ToolCall")[0], "status")), ("always", "done")
        )
        session.send("patch")
        self.wait(session, lambda: session.status == "waiting")
        patch_prompt: object = self.entries(session, "Approval")[1]
        self.assertEqual(
            (getattr(patch_prompt, "tool_name"), getattr(patch_prompt, "input"), getattr(patch_prompt, "description")),
            ("Edit files", {"description": "plan.md"}, "writes a file"),
        )
        session.answer(getattr(patch_prompt, "request_id"), "deny")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.answers()[1], ("item/fileChange/requestApproval", {"decision": "decline"}))
        self.assertEqual(
            (getattr(patch_prompt, "status"), getattr(self.entries(session, "ToolCall")[1], "status")),
            ("denied", "error"),
        )
        session.send("command")
        self.wait(session, lambda: session.status == "waiting")
        session.answer(getattr(self.entries(session, "Approval")[2], "request_id"), "allow")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.answers()[2], ("item/commandExecution/requestApproval", {"decision": "accept"}))

    def test_questions_the_panel_cannot_show_are_declined_and_said(self) -> None:
        session: CodexSession = self.session()
        self.reply(session, "unsupported")
        self.assertEqual(
            self.answers(),
            [
                ("item/tool/requestUserInput", {"answers": {}}),
                ("mcpServer/elicitation/request", {"action": "decline", "content": None}),
                ("item/permissions/requestApproval", {"permissions": {}, "scope": "turn"}),
                (
                    "item/tool/call",
                    {
                        "code": -32601,
                        "message": "This request is not supported by this app. Ask the user in chat instead.",
                    },
                ),
            ],
        )
        said: tuple[str, bool] = (
            "Codex asked for something this panel cannot show. Ask it to continue in chat.",
            False,
        )
        self.assertEqual(self.notices(session), [said] * 4)
        self.assertEqual(self.entries(session, "Approval"), [])
        self.assertEqual(getattr(self.entries(session, "AssistantText")[0], "text"), "Carried on")

    def test_interrupt_stops_the_turn_and_codex_keeps_running(self) -> None:
        session: CodexSession = self.session()
        session.interrupt()
        self.assertEqual(session.transcript.entries, [])
        session.send("wait")
        self.wait(session, lambda: bool(self.entries(session, "AssistantText")) and session.status == "working")
        text: object = self.entries(session, "AssistantText")[0]
        self.wait(session, lambda: getattr(text, "text") == "Working on it")
        self.assertTrue(getattr(text, "streaming"))
        session.interrupt()
        self.assertEqual(session.status, "stopping")
        # Asking twice interrupts once.
        session.interrupt()
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.received("turn/interrupt"), [{"threadId": "thread-1", "turnId": "turn-1"}])
        self.assertEqual(self.notices(session), [("Stopped.", False)])
        self.assertFalse(getattr(text, "streaming"))
        self.assertTrue(session.running)
        self.reply(session, "after", 2)
        self.assertEqual(len(self.received("thread/start")), 1)

    def test_interrupt_codex_ignores_closes_it_and_the_thread_is_carried_on(self) -> None:
        session: CodexSession = self.session()
        with patch.object(self.codex, "STOP_GRACE", 0.2):
            session.send("ignore")
            self.wait(session, lambda: session.status == "working" and bool(self.entries(session, "AssistantText")))
            session.interrupt()
            self.assertEqual(session.status, "stopping")
            self.wait(session, lambda: session.status == "idle")
        self.assertFalse(session.running)
        self.assertEqual(self.notices(session), [("Stopped.", False)])
        self.assertEqual(session.conversation_id, "thread-1")
        self.reply(session, "after", 2)
        self.assertEqual(at(self.received("thread/resume"), 0, "threadId"), "thread-1")
        self.assertEqual(len(self.lines("starts.jsonl")), 2)

    def test_interrupt_before_the_turn_began_and_while_a_prompt_waits(self) -> None:
        session: CodexSession = self.session()
        session.send("hello")
        self.assertEqual(session.status, "starting")
        session.interrupt()
        self.assertEqual(
            (session.status, session.running, self.notices(session)), ("idle", False, [("Stopped.", False)])
        )
        time.sleep(0.2)
        session.poll()
        # The stopped process says nothing more.
        self.assertEqual(len(session.transcript.entries), 2)
        session.send("pending")
        self.wait(session, lambda: session.status == "waiting")
        asked: object = self.entries(session, "Approval")[0]
        session.interrupt()
        self.wait(session, lambda: session.status == "idle")
        # Codex withdrew its question.
        self.assertEqual(getattr(asked, "status"), "cancelled")
        session.answer(getattr(asked, "request_id"), "allow")
        self.assertEqual(self.notices(session)[-1], ("Stopped.", False))
        self.assertEqual(getattr(self.entries(session, "ToolCall")[0], "status"), "stopped")
        self.assertEqual(self.lines("answers.jsonl"), [])

    def test_sign_in_opens_codex_s_page_and_sign_out_forgets_the_account(self) -> None:
        (self.root / "signed-out").write_text("", encoding="utf-8")
        session: CodexSession = self.session()
        session.sign_out()
        self.assertEqual(self.notices(session), [("Wait for Codex to connect before signing out.", False)])
        session.warm()
        self.wait(session, lambda: session.account.signed_in is False)
        session.sign_in()
        self.assertTrue(session.signing_in)
        self.wait(session, lambda: session.account.signed_in is True)
        self.assertEqual(self.opened, ["https://auth.example.com/login?id=1"])
        self.assertEqual(self.received("account/login/start"), [{"type": "chatgpt"}])
        self.assertEqual((session.signing_in, session.account.email), (False, "artist@example.com"))
        self.assertEqual(
            self.notices(session)[1:],
            [("Finish signing in to ChatGPT in your browser. This chat updates when you are done.", False)],
        )
        # The models are read again for the account that signed in.
        self.wait(session, lambda: len(self.received("model/list")) == 2)
        self.reply(session, "hello")
        session.sign_out()
        self.wait(session, lambda: session.account.signed_in is False)
        self.assertEqual(self.notices(session)[-1], ("Signed out of ChatGPT.", False))
        self.assertEqual((session.conversation_id, session.account.email), ("", ""))
        session.send("wait")
        self.wait(session, lambda: session.status == "working")
        session.sign_out()
        self.assertEqual(self.notices(session)[-1], ("Stop the current reply before signing out.", False))
        self.assertEqual(len(self.received("account/logout")), 1)

    def test_sign_in_before_codex_runs_and_sign_in_that_fails(self) -> None:
        (self.root / "signed-out").write_text("", encoding="utf-8")
        (self.root / "login-fails").write_text("", encoding="utf-8")

        def unopened(url: str) -> bool:
            self.opened.append(url)
            return False

        session: CodexSession = cast("CodexSession", self.codex.CodexSession(self.launch, open_url=unopened))
        self.sessions.append(session)
        # Signing in starts Codex and waits for its handshake.
        session.sign_in()
        self.assertTrue(session.signing_in)
        session.sign_in()
        self.wait(session, lambda: not session.signing_in and len(self.received("account/read")) >= 3)
        self.assertEqual(len(self.received("account/login/start")), 1)
        self.assertEqual(
            self.notices(session),
            [
                ("Open this link to sign in: https://auth.example.com/login?id=1", False),
                ("Finish signing in to ChatGPT in your browser. This chat updates when you are done.", False),
                ("Sign-in did not finish: denied", True),
            ],
        )
        self.wait(session, lambda: session.account.signed_in is False)

    def test_resume_carries_a_thread_on_and_a_lost_one_starts_anew(self) -> None:
        session: CodexSession = self.session()
        session.resume("thread-old")
        self.assertEqual((session.conversation_id, session.transcript.entries), ("thread-old", []))
        self.reply(session, "carry on")
        self.assertEqual(
            self.received("thread/resume"),
            [
                {
                    "cwd": str(self.root),
                    "approvalPolicy": "on-request",
                    "sandbox": "read-only",
                    "developerInstructions": "You are inside a drawing app.",
                    "threadId": "thread-old",
                }
            ],
        )
        self.assertEqual(
            (self.received("thread/start"), at(self.received("turn/start"), 0, "threadId")), ([], "thread-old")
        )
        # The resumed thread says which model and effort it was left with.
        self.assertEqual((session.conversation_id, session.model, session.effort), ("thread-old", "gpt-small", "high"))
        self.assertNotIn("model", self.received("turn/start")[0])
        # No effort was chosen: the thread keeps its own, not the model's default ("low").
        self.assertEqual(at(self.received("turn/start"), 0, "effort"), "high")
        (self.root / "no-resume").write_text("", encoding="utf-8")
        session.resume("thread-gone")
        self.reply(session, "are you there")
        self.assertEqual(
            self.notices(session),
            [("The earlier conversation could not be reopened, so this message starts a new one.", False)],
        )
        self.assertEqual((len(self.received("thread/start")), session.conversation_id), (1, "thread-1"))
        self.assertEqual(getattr(self.entries(session, "AssistantText")[0], "text"), "Hello there, are you there")

    def test_codex_ending_mid_turn_is_said_and_the_next_message_starts_it_again(self) -> None:
        session: CodexSession = self.session()
        self.reply(session, "first")
        session.send("exit")
        self.wait(session, lambda: session.status == "idle" and not session.running)
        self.assertEqual(self.notices(session), [("Codex exited (code 3).\nboom", True)])
        self.assertEqual(session.servers, {})
        streamed: object = self.entries(session, "AssistantText")[1]
        self.assertEqual((getattr(streamed, "text"), getattr(streamed, "streaming")), ("About to", False))
        self.reply(session, "second", 3)
        self.assertEqual(at(self.received("thread/resume"), 0, "threadId"), "thread-1")
        # Closing it from here is not an error to report.
        session.close()
        time.sleep(0.2)
        session.poll()
        self.assertEqual(len(self.notices(session)), 1)

    def test_codex_that_is_missing_or_cannot_start(self) -> None:
        def missing() -> Launch:
            raise self.provider.LaunchError("Codex was not found. Install it, then try again.")

        session: CodexSession = self.session(missing)
        session.warm()
        self.assertEqual((session.missing_cli, session.transcript.entries, session.running), (True, [], False))
        session.send("hello")
        self.assertEqual(self.notices(session), [("Codex was not found. Install it, then try again.", True)])
        self.assertEqual(session.status, "idle")
        session.sign_in()
        self.assertEqual((session.signing_in, len(self.notices(session))), (False, 2))

        def broken() -> Launch:
            return cast("Launch", self.provider.Launch(command=[str(self.root / "codex.exe")], cwd=str(self.root)))

        other: CodexSession = self.session(broken)
        other.warm()
        self.assertEqual((other.missing_cli, other.transcript.entries), (False, []))
        other.send("hello")
        self.assertEqual(len(self.notices(other)), 1)
        self.assertTrue(self.notices(other)[0][0].startswith("Codex could not start: "))
        self.assertEqual((other.status, other.running), ("idle", False))

    def test_codex_that_refuses_the_handshake_or_a_turn(self) -> None:
        (self.root / "old-codex").write_text("", encoding="utf-8")
        session: CodexSession = self.session()
        session.send("hello")
        self.wait(session, lambda: session.status == "idle")
        self.assertEqual(self.notices(session), [("Codex: this client is not supported", True)])
        self.assertFalse(session.running)
        (self.root / "old-codex").unlink()
        (self.root / "turn-fails").write_text("", encoding="utf-8")
        session.send("hello")
        self.wait(session, lambda: session.status == "idle" and len(self.notices(session)) == 2)
        self.assertEqual(self.notices(session)[1], ("Codex: turn refused", True))
        self.assertTrue(session.running)
        (self.root / "turn-fails").unlink()
        self.reply(session, "hello")
        self.assertEqual(len(self.received("thread/start")), 1)

    def test_relaunch_waits_for_the_turn_and_keeps_the_thread(self) -> None:
        session: CodexSession = self.session()
        # Nothing runs yet: there is nothing to restart.
        session.relaunch()
        self.assertEqual(self.lines("starts.jsonl"), [])
        session.send("wait")
        self.wait(session, lambda: session.status == "working")
        session.relaunch()
        self.assertEqual(len(self.lines("starts.jsonl")), 1)
        session.interrupt()
        self.wait(session, lambda: session.status == "idle" and len(self.lines("starts.jsonl")) == 2)
        self.assertTrue(session.running)
        self.wait(session, lambda: bool(session.models))
        self.reply(session, "after", 2)
        self.assertEqual(at(self.received("thread/resume"), 0, "threadId"), "thread-1")
        # Idle, it restarts at once.
        session.relaunch()
        self.wait(session, lambda: len(self.lines("starts.jsonl")) == 3 and bool(session.models))
        self.assertEqual((session.conversation_id, session.status, session.running), ("thread-1", "idle", True))

    def test_failures_are_said_once_and_an_expired_sign_in_is_noticed(self) -> None:
        session: CodexSession = self.session()
        session.send("fail")
        self.wait(session, lambda: session.status == "idle" and bool(self.notices(session)))
        # A retry is not a failure, and the turn's end repeats what was already said.
        self.assertEqual(self.notices(session), [("Codex: quota exceeded", True)])
        self.assertTrue(session.account.signed_in)
        session.send("unauthorized")
        self.wait(session, lambda: session.account.signed_in is False)
        self.assertEqual(self.notices(session)[1], ("Codex: sign in again", True))
        self.assertEqual(session.status, "idle")

    def test_other_threads_plans_and_rerouted_models(self) -> None:
        session: CodexSession = self.session()
        self.reply(session, "foreign")
        self.assertEqual(getattr(self.entries(session, "AssistantText")[0], "text"), "Only this")
        self.reply(session, "plan", 3)
        texts: list[str] = []
        entry: object
        for entry in self.entries(session, "AssistantText"):
            texts.append(getattr(entry, "text"))
        self.assertEqual(texts, ["Only this", "1. Look\n2. Draw", "Planned"])
        self.reply(session, "reroute", 4)
        self.assertEqual((session.model, session.effort), ("gpt-safe", "low"))
        self.assertEqual(self.notices(session), [])

    def test_attachments_are_limited_and_empty_messages_are_not_sent(self) -> None:
        session: CodexSession = self.session()
        note: Attachment = self.attachments.text("Scene summary", "{}")
        _index: int
        for _index in range(self.attachments.MAX_ATTACHMENTS):
            session.attach(note)
        with self.assertRaises(self.attachments.AttachmentError):
            session.attach(note)
        session.detach(0)
        session.detach(99)
        self.assertEqual(len(session.attachments), self.attachments.MAX_ATTACHMENTS - 1)
        session.attachments = []
        session.send("   ")
        self.assertEqual((session.transcript.entries, session.running), ([], False))
        # A file with no words of the user's is still a message.
        broken: Attachment = cast(
            "Attachment", self.attachments.Attachment("sketch.png", "image", "not base64!", "image/png")
        )
        session.attach(broken)
        session.send("")
        self.assertEqual(len(self.notices(session)), 1)
        self.assertTrue(self.notices(session)[0][0].startswith("A picture could not be sent: "))
        self.assertEqual(session.status, "idle")
        session.attach(note)
        self.reply(session, "")
        self.assertEqual(
            at(self.received("turn/start"), 0, "input", 0, "text"),
            '<attachment name="Scene summary">\n{}\n</attachment>',
        )


if __name__ == "__main__":
    unittest.main()
