"""Rhino MCP for the chat, without Blender: finding McNeel's router, and telling which process a sync comes from."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import IO, Any, cast
from unittest.mock import patch

ROOT: Path = Path(__file__).resolve().parents[1]
JsonObject = dict[str, object]

# Connects to the given port, reports its own port, and stays until its input closes.
CLIENT: str = (
    "import socket, sys\n"
    "link = socket.create_connection(('127.0.0.1', int(sys.argv[1])))\n"
    "print(link.getsockname()[1], flush=True)\n"
    "sys.stdin.read()\n"
)


def module(name: str, path: str) -> ModuleType:
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: result}):
        spec.loader.exec_module(result)
    return result


class RouterDiscoveryTests(unittest.TestCase):
    """rhino_mcp.find: the router of the Rhino-MCP-Platform package, as Rhino's package manager lays it out."""

    def setUp(self) -> None:
        self.rhino_mcp: ModuleType = module("_rhino_mcp", "app/drawing_app/agent/rhino_mcp.py")
        self.folder: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.roaming: Path = Path(self.folder.name) / "roaming"
        self.roaming.mkdir()
        # Only this folder is searched: no real Rhino packages, and no override.
        self.enterContext(patch.dict(os.environ, {"APPDATA": str(self.roaming), "DRAWING_RHINO_MCP": ""}))

    def package(self, rhino: str) -> Path:
        return self.roaming / "McNeel" / "Rhinoceros" / "packages" / rhino / "Rhino-MCP-Platform"

    def router(self, rhino: str, version: str, processor: str = "win-x64") -> Path:
        path: Path = self.package(rhino) / version / "router" / processor / "rhino-mcp-router.exe"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return path

    def test_nothing_installed_is_not_found(self) -> None:
        self.assertIsNone(self.rhino_mcp.find())
        # Other packages, and a package folder without a router, are not the Rhino MCP.
        (self.roaming / "McNeel" / "Rhinoceros" / "packages" / "8.0" / "LunchBox" / "1.0.0").mkdir(parents=True)
        (self.package("8.0") / "0.4.0").mkdir(parents=True)
        self.assertIsNone(self.rhino_mcp.find())

    @unittest.skipUnless(sys.platform == "win32", "Rhino's packages folder is searched on Windows")
    def test_manifest_names_the_version_rhino_uses(self) -> None:
        current: Path = self.router("8.0", "0.4.0")
        self.router("8.0", "0.5.0")
        (self.package("8.0") / "manifest.txt").write_text("0.4.0\n", encoding="utf-8")
        self.assertEqual(self.rhino_mcp.find(), [str(current)])

    @unittest.skipUnless(sys.platform == "win32", "Rhino's packages folder is searched on Windows")
    def test_newest_version_is_used_without_a_usable_manifest(self) -> None:
        self.router("8.0", "0.4.0")
        newest: Path = self.router("8.0", "0.10.0")
        self.assertEqual(self.rhino_mcp.find(), [str(newest)])
        # A manifest naming a version that is gone falls back to the newest too.
        (self.package("8.0") / "manifest.txt").write_text("0.9.0", encoding="utf-8")
        self.assertEqual(self.rhino_mcp.find(), [str(newest)])

    @unittest.skipUnless(sys.platform == "win32", "Rhino's packages folder is searched on Windows")
    def test_rhino_8_is_preferred_and_another_rhino_is_named(self) -> None:
        nine: Path = self.router("9.0", "0.6.0")
        # Only Rhino 9 has the package: the router is told to start that Rhino.
        self.assertEqual(self.rhino_mcp.find(), [str(nine), "-v", "9"])
        eight: Path = self.router("8.0", "0.4.0")
        self.assertEqual(self.rhino_mcp.find(), [str(eight)])

    @unittest.skipUnless(sys.platform == "win32", "Rhino's packages folder is searched on Windows")
    def test_processor_folder(self) -> None:
        x64: Path = self.router("8.0", "0.4.0")
        # The module's own `platform`: loading it apart from the app leaves it a private copy.
        with patch.object(self.rhino_mcp.platform, "machine", return_value="ARM64"):
            # An ARM computer runs the x64 router when there is no ARM one.
            self.assertEqual(self.rhino_mcp.find(), [str(x64)])
            arm: Path = self.router("8.0", "0.4.0", "win-arm64")
            self.assertEqual(self.rhino_mcp.find(), [str(arm)])
        self.assertEqual(self.rhino_mcp.find(), [str(x64)])

    def test_override_names_the_router_or_switches_it_off(self) -> None:
        self.router("8.0", "0.4.0")
        chosen: Path = Path(self.folder.name) / "my-router.exe"
        chosen.write_bytes(b"")
        with patch.dict(os.environ, {"DRAWING_RHINO_MCP": str(chosen)}):
            self.assertEqual(self.rhino_mcp.find(), [str(chosen)])
        stand_in: Path = Path(self.folder.name) / "router.py"
        stand_in.write_text("", encoding="utf-8")
        with patch.dict(os.environ, {"DRAWING_RHINO_MCP": str(stand_in)}):
            self.assertEqual(self.rhino_mcp.find(), [sys.executable, "-I", str(stand_in)])
        with patch.dict(os.environ, {"DRAWING_RHINO_MCP": "off"}):
            self.assertIsNone(self.rhino_mcp.find())
        with patch.dict(os.environ, {"DRAWING_RHINO_MCP": str(Path(self.folder.name) / "missing.exe")}):
            self.assertIsNone(self.rhino_mcp.find())

    def test_tools_that_need_no_approval_only_look(self) -> None:
        allowed: list[str] = self.rhino_mcp.allowed_tools()
        self.assertIn("mcp__rhino__list_slots", allowed)
        self.assertIn("mcp__rhino__get_viewport_image", allowed)
        # Anything that runs code or changes the document asks the user.
        name: str
        for name in ("run_python", "run_csharp", "run_command", "open_doc", "save_doc", "close_doc", "spawn_slot"):
            self.assertNotIn(f"mcp__rhino__{name}", allowed)
        self.assertEqual(self.rhino_mcp.hidden_tools(), ["mcp__rhino__ask_user"])
        self.assertIn("rhino_sync_info", self.rhino_mcp.PROMPT)
        self.assertIn("Rhino-MCP-Platform", self.rhino_mcp.MISSING_PROMPT)


@unittest.skipUnless(sys.platform == "win32", "Connection owners are read from Windows")
class ConnectionOwnerTests(unittest.TestCase):
    """peer.owner and peer.alive against real local connections."""

    def setUp(self) -> None:
        self.peer: ModuleType = module("_peer", "app/drawing_app/agent/peer.py")
        self.server: socket.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(4)
        self.addCleanup(self.server.close)
        self.port: int = int(self.server.getsockname()[1])

    def test_own_connection_and_unknown_ports(self) -> None:
        client: socket.socket = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(client.close)
        accepted: socket.socket
        accepted, address = self.server.accept()
        self.addCleanup(accepted.close)
        self.assertEqual(self.peer.owner(int(address[1]), self.port), os.getpid())
        # The same ports the other way round are the server's end, which nobody asked about.
        self.assertEqual(self.peer.owner(self.port, self.port), 0)
        self.assertTrue(self.peer.alive(os.getpid()))
        # An unknown process is taken as running: a sync is not called dead on a guess.
        self.assertTrue(self.peer.alive(0))

    def test_another_process_is_named_and_seen_to_end(self) -> None:
        child: subprocess.Popen[bytes] = subprocess.Popen(
            [sys.executable, "-I", "-c", CLIENT, str(self.port)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        try:
            accepted: socket.socket
            accepted, address = self.server.accept()
            self.addCleanup(accepted.close)
            self.assertEqual(self.peer.owner(int(address[1]), self.port), child.pid)
            self.assertTrue(self.peer.alive(child.pid))
        finally:
            stream: IO[bytes] | None
            for stream in (child.stdin, child.stdout):
                if stream is not None:
                    stream.close()
            child.wait(timeout=10)
        self.assertFalse(self.peer.alive(child.pid))


class BridgeCallerTests(unittest.TestCase):
    """A handler can tell which connection its request came in on."""

    def setUp(self) -> None:
        package: ModuleType = ModuleType("_caller")
        setattr(package, "__path__", [])
        transcript: ModuleType = module("_caller.transcript", "app/drawing_app/agent/transcript.py")
        with patch.dict(sys.modules, {"_caller": package, "_caller.transcript": transcript}):
            self.bridge_module: ModuleType = module("_caller.bridge", "app/drawing_app/agent/bridge.py")
        self.peer: ModuleType = module("_peer", "app/drawing_app/agent/peer.py")
        self.seen: list[Any] = []
        self.bridge: Any = self.bridge_module.Bridge(self.handle)
        self.bridge.start()
        self.pumping: bool = True
        self.pump: threading.Thread = threading.Thread(target=self.run_pump, daemon=True)
        self.pump.start()

    def tearDown(self) -> None:
        self.pumping = False
        self.pump.join(timeout=5)
        self.bridge.stop()

    def run_pump(self) -> None:
        while self.pumping:
            self.bridge.pump()
            time.sleep(0.005)

    def handle(self, method: str, params: JsonObject) -> JsonObject:
        self.seen.append(self.bridge_module.caller())
        return {}

    def test_caller_is_known_inside_the_handler_only(self) -> None:
        self.assertIsNone(self.bridge_module.caller())
        client: socket.socket = socket.create_connection(("127.0.0.1", self.bridge.port))
        self.addCleanup(client.close)
        stream: Any = client.makefile("rwb")
        self.addCleanup(stream.close)
        message: JsonObject = {"token": self.bridge.token, "id": 1, "method": "who", "params": {}}
        stream.write((json.dumps(message) + "\n").encode("utf-8"))
        stream.flush()
        self.assertEqual(cast(JsonObject, json.loads(stream.readline().decode("utf-8")))["result"], {})
        caller: Any = self.seen[0]
        self.assertEqual((caller.port, caller.bridge_port), (client.getsockname()[1], self.bridge.port))
        self.assertIsNone(self.bridge_module.caller())
        if sys.platform == "win32":
            # This is how the Rhino that syncs is told from other Rhinos.
            self.assertEqual(self.peer.owner(caller.port, caller.bridge_port), os.getpid())
        # A request queued in-process, as tests and the app itself make them, has no caller.
        entry: Any = self.bridge_module.Request("direct", {}, self.bridge_module.Future())
        self.bridge._requests.put(entry)
        entry.result.result(timeout=5.0)
        self.assertIsNone(self.seen[1])


if __name__ == "__main__":
    unittest.main()
