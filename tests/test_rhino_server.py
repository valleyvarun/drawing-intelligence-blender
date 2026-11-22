"""The chat's Rhino MCP server (agent/rhino_server.py) without Rhino: a stand-in router and the app's bridge."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import IO, Any, cast
from unittest.mock import patch

ROOT: Path = Path(__file__).resolve().parents[1]
SERVER: Path = ROOT / "app/drawing_app/agent/rhino_server.py"
JsonObject = dict[str, object]

# McNeel's router as far as the server cares: a tool list, list_slots, and tools that report their arguments.
ROUTER: str = textwrap.dedent("""
    import json, sys
    from pathlib import Path

    state = Path(sys.argv[1])
    TOOLS = [
        {"name": "list_slots", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "spawn_slot", "inputSchema": {"type": "object", "properties": {"version": {}}}},
        {"name": "run_python", "inputSchema": {"type": "object", "properties": {"script": {}, "slot": {}}}},
        {"name": "get_context", "inputSchema": {"type": "object", "properties": {"slot": {}}}},
        {"name": "about", "inputSchema": {"type": "object", "properties": {}}},
    ]

    def emit(message):
        sys.stdout.write(json.dumps(message) + "\\n")
        sys.stdout.flush()

    def note(name, entry):
        with open(state / name, "a") as log:
            log.write(json.dumps(entry) + "\\n")

    for raw in sys.stdin:
        message = json.loads(raw)
        method = message.get("method")
        if "id" not in message:
            note("notifications.jsonl", message)
            continue
        identifier = message["id"]
        if method == "initialize":
            emit({"jsonrpc": "2.0", "id": identifier, "result": {
                "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "stand-in-router", "version": "1"}}})
        elif method == "tools/list":
            emit({"jsonrpc": "2.0", "id": identifier, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            name = message["params"]["name"]
            arguments = message["params"].get("arguments", {})
            note("calls.jsonl", {"id": identifier, "name": name, "arguments": arguments})
            if name == "list_slots":
                listed = (state / "slots.json").read_text()
                emit({"jsonrpc": "2.0", "id": identifier, "result": {"content": [{"type": "text", "text": listed}]}})
            elif name == "quit":
                raise SystemExit(3)
            else:
                # A notification first, as a tool reporting progress sends one: it has to reach the client too.
                emit({"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info", "data": name}})
                emit({"jsonrpc": "2.0", "id": identifier, "result": {
                    "content": [{"type": "text", "text": json.dumps(arguments, sort_keys=True)}]}})
        else:
            emit({"jsonrpc": "2.0", "id": identifier, "error": {"code": -32601, "message": "Method not found"}})
    """)


def module(name: str, path: str) -> ModuleType:
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: result}):
        spec.loader.exec_module(result)
    return result


class Client:
    """Claude Code's side of the server: JSON lines in, JSON lines out."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process: subprocess.Popen[bytes] = process
        self.lines: queue.Queue[bytes] = queue.Queue()
        self.notifications: list[JsonObject] = []
        self.next: int = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        stream: IO[bytes] | None = self.process.stdout
        assert stream is not None
        raw: bytes
        for raw in stream:
            self.lines.put(raw)

    def send(self, message: JsonObject) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        self.process.stdin.flush()

    def ask(self, method: str, params: JsonObject | None = None) -> JsonObject:
        """The reply to one request; notifications that arrive before it are kept."""
        self.next += 1
        message: JsonObject = {"jsonrpc": "2.0", "id": self.next, "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)
        deadline: float = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            try:
                reply: JsonObject = json.loads(self.lines.get(timeout=0.2).decode("utf-8"))
            except queue.Empty:
                continue
            if reply.get("id") == self.next:
                return reply
            self.notifications.append(reply)
        raise AssertionError(f"No reply to {method}")

    def call(self, name: str, arguments: JsonObject | None = None) -> JsonObject:
        """A tool call's result."""
        params: JsonObject = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        return cast(JsonObject, self.ask("tools/call", params)["result"])

    def told(self, name: str, arguments: JsonObject | None = None) -> JsonObject:
        """The arguments the router received, which the stand-in reports back."""
        content: list[JsonObject] = cast(list[JsonObject], self.call(name, arguments)["content"])
        return cast(JsonObject, json.loads(str(content[0]["text"])))


class RelayTests(unittest.TestCase):
    def setUp(self) -> None:
        package: ModuleType = ModuleType("_relay")
        setattr(package, "__path__", [])
        transcript: ModuleType = module("_relay.transcript", "app/drawing_app/agent/transcript.py")
        with patch.dict(sys.modules, {"_relay": package, "_relay.transcript": transcript}):
            self.bridge_module: ModuleType = module("_relay.bridge", "app/drawing_app/agent/bridge.py")
        self.folder: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.state: Path = Path(self.folder.name)
        (self.state / "router.py").write_text(ROUTER, encoding="utf-8")
        self.slots([("otter", 111), ("lynx", 222)])
        # What the application says about the sync; None stands for an app from before it could say.
        self.link: JsonObject | None = {"live": True, "process": 222, "document": "house.3dm"}
        self.asked: int = 0
        self.bridge: Any = self.bridge_module.Bridge(self.handle)
        self.bridge.start()
        self.pumping: bool = True
        self.pump: threading.Thread = threading.Thread(target=self.run_pump, daemon=True)
        self.pump.start()
        self.processes: list[subprocess.Popen[bytes]] = []

    def tearDown(self) -> None:
        process: subprocess.Popen[bytes]
        for process in self.processes:
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            process.wait(timeout=20)
            if process.stdout is not None:
                process.stdout.close()
        self.pumping = False
        self.pump.join(timeout=5)
        self.bridge.stop()
        self.folder.cleanup()

    def run_pump(self) -> None:
        while self.pumping:
            self.bridge.pump()
            time.sleep(0.005)

    def handle(self, method: str, params: JsonObject) -> JsonObject:
        if method != "rhino_link" or self.link is None:
            raise ValueError(f"Unknown bridge method: {method}")
        self.asked += 1
        return self.link

    def slots(self, rhinos: list[tuple[str, int]]) -> None:
        payload: list[JsonObject] = [{"slotId": name, "pid": pid, "version": "8"} for name, pid in rhinos]
        (self.state / "slots.json").write_text(json.dumps({"payload": payload}), encoding="utf-8")

    def server(self, port: int | None = None, wait: float = 0.3) -> Client:
        """The server with a stand-in router; `wait` is how long it waits for a missing Rhino to announce itself."""
        env: dict[str, str] = dict(os.environ)
        env.update(
            {
                "DRAWING_BRIDGE_PORT": str(self.bridge.port if port is None else port),
                "DRAWING_BRIDGE_TOKEN": self.bridge.token,
                "DRAWING_RHINO_ANNOUNCE_WAIT": str(wait),
            }
        )
        command: list[str] = [sys.executable, "-I", str(SERVER)]
        command += [sys.executable, "-I", str(self.state / "router.py"), str(self.state)]
        process: subprocess.Popen[bytes] = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env
        )
        self.processes.append(process)
        return Client(process)

    def calls(self, name: str) -> list[JsonObject]:
        """What the router was asked to do, from its own record."""
        path: Path = self.state / "calls.jsonl"
        found: list[JsonObject] = []
        line: str
        for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
            entry: JsonObject = json.loads(line)
            if entry["name"] == name:
                found.append(entry)
        return found

    def test_messages_pass_through_and_calls_go_to_the_syncing_rhino(self) -> None:
        client: Client = self.server()
        initialized: JsonObject = client.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        info: JsonObject = cast(JsonObject, cast(JsonObject, initialized["result"])["serverInfo"])
        self.assertEqual(info["name"], "stand-in-router")
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools: list[JsonObject] = cast(list[JsonObject], cast(JsonObject, client.ask("tools/list")["result"])["tools"])
        self.assertEqual(len(tools), 5)
        self.assertEqual(cast(JsonObject, client.ask("resources/list")["error"])["code"], -32601)
        # No Rhino named: the one whose process syncs with the drawing, as the router calls it.
        self.assertEqual(client.told("run_python", {"script": "x = 1"}), {"script": "x = 1", "slot": "lynx"})
        self.assertEqual(client.told("get_context"), {"slot": "lynx"})
        self.assertEqual(client.told("get_context", {"slot": None}), {"slot": "lynx"})
        # A Rhino that is named is the caller's choice.
        self.assertEqual(client.told("run_python", {"script": "y", "slot": "otter"}), {"script": "y", "slot": "otter"})
        # Tools that take no Rhino are left as they are.
        self.assertEqual(client.told("about"), {})
        self.assertEqual(client.told("spawn_slot", {"version": "8"}), {"version": "8"})
        listed: list[JsonObject] = cast(list[JsonObject], client.call("list_slots")["content"])
        self.assertEqual(len(cast(list[object], json.loads(str(listed[0]["text"]))["payload"])), 2)
        # The router's notifications reach the client, and the client's reach the router.
        self.assertEqual(
            [cast(JsonObject, note["params"])["data"] for note in client.notifications],
            ["run_python", "get_context", "get_context", "run_python", "about", "spawn_slot"],
        )
        notes: str = (self.state / "notifications.jsonl").read_text(encoding="utf-8")
        self.assertIn("notifications/initialized", notes)
        # The server asked the router for its Rhinos under ids of its own; the client's request kept its number.
        asked: list[object] = [entry["id"] for entry in self.calls("list_slots")]
        self.assertEqual([item for item in asked if isinstance(item, int)], [client.next])
        own: list[object] = [item for item in asked if isinstance(item, str)]
        self.assertEqual(len(own), 3)
        self.assertTrue(all(str(item).startswith("drawing-intelligence-") for item in own))

    def test_a_rhino_without_its_mcp_server_is_reported_not_replaced(self) -> None:
        self.link = {"live": True, "process": 333, "document": "tower.3dm"}
        client: Client = self.server()
        client.ask("tools/list")
        refused: JsonObject = client.call("run_python", {"script": "x = 1"})
        self.assertIs(refused["isError"], True)
        text: str = str(cast(list[JsonObject], refused["content"])[0]["text"])
        self.assertIn("MCPStart", text)
        self.assertIn('"tower.3dm", process 333', text)
        # Nothing reached the router, which would have chosen another Rhino or started a new one.
        self.assertEqual(self.calls("run_python"), [])
        # Looking at the Rhinos, and starting one on purpose, still work.
        self.assertIn("content", client.call("list_slots"))
        self.assertEqual(client.told("spawn_slot", {"version": "8"}), {"version": "8"})
        # Once the user has started the MCP server there, the same call goes through.
        self.slots([("otter", 111), ("fox", 333)])
        self.assertEqual(client.told("run_python", {"script": "x = 1"}), {"script": "x = 1", "slot": "fox"})

    def test_without_a_live_sync_the_router_decides(self) -> None:
        link: JsonObject | None
        for link in (
            {"live": False, "process": 0, "document": ""},
            # Syncing, but the application could not tell from which process.
            {"live": True, "process": 0, "document": "house.3dm"},
            # An application from before it answered this question.
            None,
        ):
            with self.subTest(link=link):
                self.link = link
                client: Client = self.server()
                self.assertEqual(client.told("run_python", {"script": "x"}), {"script": "x"})

    def test_a_rhino_that_announces_itself_a_moment_later_is_waited_for(self) -> None:
        # Rhino's MCP server announces itself every 15 seconds: missing from one list, it can be in the next.
        self.link = {"live": True, "process": 333, "document": "tower.3dm"}
        client: Client = self.server(wait=20.0)
        client.ask("tools/list")
        threading.Timer(0.8, self.slots, args=([("otter", 111), ("fox", 333)],)).start()
        started: float = time.monotonic()
        self.assertEqual(client.told("get_context"), {"slot": "fox"})
        self.assertLess(time.monotonic() - started, 10.0)
        # The router was asked for its Rhinos until the syncing one appeared, and the call was sent once.
        self.assertGreaterEqual(len([entry for entry in self.calls("list_slots") if isinstance(entry["id"], str)]), 2)
        self.assertEqual(len(self.calls("get_context")), 1)

    def test_no_rhino_within_reach_is_reported_and_none_is_opened_unasked(self) -> None:
        self.link = {"live": False, "process": 0, "document": ""}
        self.slots([])
        client: Client = self.server()
        client.ask("tools/list")
        refused: JsonObject = client.call("get_context")
        self.assertIs(refused["isError"], True)
        text: str = str(cast(list[JsonObject], refused["content"])[0]["text"])
        self.assertIn("MCPStart", text)
        self.assertIn("spawn_slot", text)
        # The router was not asked: with no Rhino it would have opened one, which needs the user's approval.
        self.assertEqual(self.calls("get_context"), [])
        self.assertEqual(client.told("spawn_slot", {"version": "8"}), {"version": "8"})
        # With a Rhino to work in, the router decides as usual.
        self.slots([("otter", 111)])
        self.assertEqual(client.told("get_context"), {})

    def test_before_the_router_lists_its_tools_all_but_slot_tools_are_aimed(self) -> None:
        client: Client = self.server()
        self.assertEqual(client.told("get_context"), {"slot": "lynx"})
        self.assertEqual(client.told("spawn_slot", {"version": "9"}), {"version": "9"})
        self.assertIn("content", client.call("list_slots"))
        self.assertEqual(
            [entry["arguments"] for entry in self.calls("list_slots") if isinstance(entry["id"], int)], [{}]
        )

    def test_the_sync_is_asked_about_once_for_a_burst_of_calls(self) -> None:
        client: Client = self.server()
        _index: int
        for _index in range(4):
            self.assertEqual(client.told("get_context"), {"slot": "lynx"})
        self.assertEqual(self.asked, 1)

    def test_an_unreachable_application_leaves_the_router_alone(self) -> None:
        closed: socket.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        closed.bind(("127.0.0.1", 0))
        port: int = int(closed.getsockname()[1])
        closed.close()
        client: Client = self.server(port)
        self.assertEqual(client.told("run_python", {"script": "x"}), {"script": "x"})

    def test_the_server_ends_with_the_router_and_with_its_input(self) -> None:
        client: Client = self.server()
        client.ask("tools/list")
        client.send({"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "quit"}})
        self.assertEqual(client.process.wait(timeout=20), 3)
        other: Client = self.server()
        other.ask("tools/list")
        assert other.process.stdin is not None
        other.process.stdin.close()
        self.assertEqual(other.process.wait(timeout=20), 0)


class BusyApplicationTests(unittest.TestCase):
    """An application that is running but does not answer: the call is not sent anywhere."""

    def setUp(self) -> None:
        self.server: ModuleType = module("_rhino_server", "app/drawing_app/agent/rhino_server.py")
        self.listener: socket.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(2)
        self.addCleanup(self.listener.close)
        environment: dict[str, str] = {
            "DRAWING_BRIDGE_PORT": str(self.listener.getsockname()[1]),
            "DRAWING_BRIDGE_TOKEN": "token",
        }
        self.enterContext(patch.dict(os.environ, environment))
        self.enterContext(patch.object(self.server, "BRIDGE_WAIT", 0.2))

    def test_silence_is_busy_and_the_call_is_answered_here(self) -> None:
        sync: Any = self.server.Sync()
        with self.assertRaises(self.server.Busy):
            sync.link()
        router: SimpleNamespace = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO())
        output: io.BytesIO = io.BytesIO()
        relay: Any = self.server.Relay(router, output, sync)
        call: JsonObject = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "run_python"}}
        relay.handle((json.dumps(call) + "\n").encode("utf-8"))
        reply: JsonObject = json.loads(output.getvalue().decode("utf-8"))
        result: JsonObject = cast(JsonObject, reply["result"])
        self.assertEqual((reply["id"], result["isError"]), (7, True))
        self.assertIn("Try the call again", str(cast(list[JsonObject], result["content"])[0]["text"]))
        self.assertEqual(router.stdin.getvalue(), b"")
        # A call that names its Rhino does not depend on the application.
        named: JsonObject = {**call, "params": {"name": "run_python", "arguments": {"slot": "otter"}}}
        relay.handle((json.dumps(named) + "\n").encode("utf-8"))
        self.assertEqual(json.loads(router.stdin.getvalue().decode("utf-8")), named)

    def test_a_router_that_does_not_list_its_rhinos_is_reported(self) -> None:
        # The application answers at once (nothing syncs); the router never answers the question about its Rhinos.
        sync: SimpleNamespace = SimpleNamespace(link=lambda: {"live": False, "process": 0, "document": ""})
        router: SimpleNamespace = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO())
        output: io.BytesIO = io.BytesIO()
        relay: Any = self.server.Relay(router, output, sync)
        call: JsonObject = {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "get_context"}}
        with patch.object(self.server, "ROUTER_WAIT", 0.2):
            relay.handle((json.dumps(call) + "\n").encode("utf-8"))
        result: JsonObject = cast(JsonObject, json.loads(output.getvalue().decode("utf-8"))["result"])
        self.assertIs(result["isError"], True)
        self.assertIn("did not list its Rhinos", str(cast(list[JsonObject], result["content"])[0]["text"]))
        # Only the question reached the router, not the call.
        asked: JsonObject = json.loads(router.stdin.getvalue().decode("utf-8"))
        self.assertEqual(cast(JsonObject, asked["params"])["name"], "list_slots")


if __name__ == "__main__":
    unittest.main()
