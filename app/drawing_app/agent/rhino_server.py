"""Rhino MCP server for the chat: McNeel's router, aimed at the Rhino that syncs with the drawing.

Claude Code starts this script as the `rhino` MCP server, with the router's command line as arguments.
Every message goes on unchanged in both directions, with one exception: a tool call that names no
Rhino (`slot`) is given the Rhino whose model is live-synced into the drawing, which the application
knows by its process id. Left alone, the router would choose among the open Rhinos, and start a new,
empty one when the syncing Rhino has not started its MCP server; here such a call is answered with
what the user has to do instead. While nothing syncs, calls reach the router as they are, unless it
knows no Rhino at all: opening one is left to spawn_slot, which the user approves.

Like mcp_server.py, this uses only the standard library and reaches the application over its bridge.
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import IO, BinaryIO, TypeAlias

JsonObject: TypeAlias = dict[str, object]

# Tools about the Rhinos themselves, which are never aimed. Of the others, those that take a `slot` are,
# as the router's tool list says; until it has been seen, all are taken to.
UNAIMED: frozenset[str] = frozenset(("list_slots", "spawn_slot", "close_slot"))
# Ids of this script's own requests to the router; Claude Code's are numbers.
PRIVATE: str = "drawing-intelligence-"
# How long the application's answer about the sync is reused, and how long each wait may take.
LINK_AGE: float = 1.0
BRIDGE_WAIT: float = 15.0
ROUTER_WAIT: float = 60.0
# A Rhino's MCP server announces itself to the routers every 15 seconds, so a Rhino missing from the
# router's list may be in it a moment later: the list is asked for again, this often, for this long
# (DRAWING_RHINO_ANNOUNCE_WAIT changes it), before a call is answered with "start the MCP server".
ANNOUNCE_WAIT: float = float(os.environ.get("DRAWING_RHINO_ANNOUNCE_WAIT", "") or 20.0)
ANNOUNCE_STEP: float = 2.0
NO_SERVER: str = (
    'Rhino\'s MCP server is not running in the Rhino that syncs with this drawing ("{document}", process '
    "{process}), so nothing was done. Tell the user to run the MCPStart command in that Rhino (Enter accepts the "
    'port), or to turn on "Load MCP server at startup" in the Rhino MCP plug-in\'s options, and then to ask '
    "again. Do not start another Rhino for this."
)
NO_RHINO: str = (
    "No Rhino has its MCP server running, so nothing was done. If the user has Rhino open, tell them to run the "
    "MCPStart command there (Enter accepts the port) and then to ask again. Only if the user wants a new Rhino "
    "opened, call spawn_slot; the user is asked first."
)
BUSY: str = "Drawing Intelligence did not say in time which Rhino is syncing, so nothing was done. Try the call again."
SILENT: str = "The Rhino MCP router did not list its Rhinos in time, so nothing was done. Try the call again."


class Busy(Exception):
    """The application is running but did not answer in time."""


class Silent(Exception):
    """The router did not answer this script's own question in time."""


def _mcp_server() -> ModuleType:
    """mcp_server.py, for the bridge's address; in isolated mode the script's folder is not on the path."""
    name: str = "drawing_mcp_server"
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, Path(__file__).with_name("mcp_server.py"))
    assert spec is not None and spec.loader is not None
    module: ModuleType = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Sync:
    """Which Rhino syncs with the drawing, asked of the application over its bridge."""

    def __init__(self) -> None:
        self._server: ModuleType = _mcp_server()
        self._answer: JsonObject | None = None
        self._asked: float = 0.0

    def link(self) -> JsonObject | None:
        """{"live", "process", "document"}; None when the application cannot be reached. Raises Busy."""
        if self._asked and time.monotonic() - self._asked < LINK_AGE:
            return self._answer
        self._answer = self._ask()
        self._asked = time.monotonic()
        return self._answer

    def _ask(self) -> JsonObject | None:
        try:
            port: int
            token: str
            port, token = self._server.bridge_address()
            link: socket.socket = socket.create_connection(("127.0.0.1", port), timeout=5.0)
        # No application, or it is closing: the router works on its own.
        except (OSError, self._server.BridgeUnavailable):
            return None
        try:
            link.settimeout(BRIDGE_WAIT)
            message: JsonObject = {"token": token, "id": 1, "method": "rhino_link", "params": {}}
            link.sendall((json.dumps(message) + "\n").encode("utf-8"))
            with link.makefile("rb") as stream:
                line: bytes = stream.readline()
        except TimeoutError as error:
            raise Busy() from error
        except OSError:
            return None
        finally:
            link.close()
        try:
            reply: object = json.loads(line.decode("utf-8"))
        except ValueError:
            return None
        result: object = reply.get("result") if isinstance(reply, dict) else None
        # An application from before this request existed answers with an error.
        return result if isinstance(result, dict) else None


class Relay:
    """Messages between Claude Code and the router, with tool calls aimed at the syncing Rhino."""

    def __init__(self, router: subprocess.Popen[bytes], output: BinaryIO, sync: Sync) -> None:
        self._router: subprocess.Popen[bytes] = router
        self._output: BinaryIO = output
        self._sync: Sync = sync
        self._to_client: threading.Lock = threading.Lock()
        self._to_router: threading.Lock = threading.Lock()
        # Replies awaited to this script's own requests, by id.
        self._replies: dict[str, queue.Queue[JsonObject]] = {}
        self._requests: int = 0
        # Ids of Claude Code's tools/list requests, and the tools their answers show to take a `slot`.
        self._listings: set[object] = set()
        self._aimed: set[str] | None = None

    # ----------------------------------------------------------------------
    # Router to Claude Code
    # ----------------------------------------------------------------------

    def pump_router(self) -> None:
        """Pass the router's messages on; runs on its own thread until the router ends."""
        stream: IO[bytes] | None = self._router.stdout
        assert stream is not None
        raw: bytes
        for raw in stream:
            # Only an awaited reply is looked at; everything else, such as a viewport picture, goes on as it is.
            message: JsonObject | None = _decode(raw) if self._replies or self._listings else None
            identifier: object = message.get("id") if message is not None else None
            if message is not None and isinstance(identifier, str) and identifier.startswith(PRIVATE):
                waiting: queue.Queue[JsonObject] | None = self._replies.get(identifier)
                if waiting is not None:
                    waiting.put(message)
                continue
            if message is not None and "method" not in message and isinstance(identifier, (int, str)):
                if identifier in self._listings:
                    self._listings.discard(identifier)
                    self._learn(message.get("result"))
            self._send_client(raw)

    def _learn(self, result: object) -> None:
        """Remember which tools take a `slot`, from the router's own tool list."""
        tools: object = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list):
            return
        aimed: set[str] = set()
        tool: object
        for tool in tools:
            schema: object = tool.get("inputSchema") if isinstance(tool, dict) else None
            properties: object = schema.get("properties") if isinstance(schema, dict) else None
            name: object = tool.get("name") if isinstance(tool, dict) else None
            if isinstance(properties, dict) and "slot" in properties and isinstance(name, str):
                aimed.add(name)
        self._aimed = aimed

    def _send_client(self, raw: bytes) -> None:
        with self._to_client:
            self._output.write(raw if raw.endswith(b"\n") else raw + b"\n")
            self._output.flush()

    # ----------------------------------------------------------------------
    # Claude Code to router
    # ----------------------------------------------------------------------

    def handle(self, raw: bytes) -> None:
        """One message from Claude Code: passed on, aimed at the syncing Rhino, or answered here."""
        message: JsonObject | None = _decode(raw)
        if message is None:
            self._send_router(raw)
            return
        method: object = message.get("method")
        listing: object = message.get("id")
        if method == "tools/list" and isinstance(listing, (int, str)):
            self._listings.add(listing)
        params: object = message.get("params")
        if method != "tools/call" or "id" not in message or not isinstance(params, dict):
            self._send_router(raw)
            return
        name: object = params.get("name")
        arguments: object = params.get("arguments")
        named: object = arguments.get("slot") if isinstance(arguments, dict) else None
        if not isinstance(name, str) or named or not self._takes_slot(name):
            self._send_router(raw)
            return
        try:
            link: JsonObject | None = self._sync.link()
            process: object = link.get("process") if link is not None else None
            syncing: int = 0
            if link is not None and link.get("live") is True and isinstance(process, int) and process > 0:
                syncing = process
            rhinos: list[JsonObject] = self._reachable(syncing)
        except Busy:
            self._answer(message.get("id"), BUSY)
            return
        except Silent:
            self._answer(message.get("id"), SILENT)
            return
        if link is None or not syncing:
            # Nothing syncs, or it cannot be told from where: the router chooses among the Rhinos it knows.
            # With none, it would open one; that is left to spawn_slot, which the user approves.
            if rhinos:
                self._send_router(raw)
            else:
                self._answer(message.get("id"), NO_RHINO)
            return
        slot: str = ""
        entry: JsonObject
        for entry in rhinos:
            if entry.get("pid") == syncing and isinstance(entry.get("slotId"), str):
                slot = str(entry["slotId"])
        if not slot:
            self._answer(message.get("id"), NO_SERVER.format(document=link.get("document") or "?", process=syncing))
            return
        aimed: JsonObject = dict(arguments) if isinstance(arguments, dict) else {}
        aimed["slot"] = slot
        changed: JsonObject = dict(message)
        changed["params"] = {**params, "arguments": aimed}
        self._send_router((json.dumps(changed) + "\n").encode("utf-8"))

    def _takes_slot(self, name: str) -> bool:
        """Whether a call of this tool without a `slot` is to be aimed at the syncing Rhino."""
        return name not in UNAIMED and (self._aimed is None or name in self._aimed)

    def _reachable(self, process: int) -> list[JsonObject]:
        """The router's Rhinos, once the one with this process id (for 0: any Rhino) is among them.

        A Rhino that is missing is waited for as long as its next announcement can take; the list is
        then returned without it.
        """
        deadline: float = time.monotonic() + ANNOUNCE_WAIT
        while True:
            rhinos: list[JsonObject] = self._rhinos()
            found: bool = bool(rhinos)
            if process:
                found = False
                entry: JsonObject
                for entry in rhinos:
                    found = found or entry.get("pid") == process
            remaining: float = deadline - time.monotonic()
            if found or remaining <= 0.0:
                return rhinos
            time.sleep(min(ANNOUNCE_STEP, remaining))

    def _rhinos(self) -> list[JsonObject]:
        """The Rhinos the router knows ({"slotId", "pid", ...}), asked under an id of this script's own."""
        self._requests += 1
        identifier: str = f"{PRIVATE}{self._requests}"
        waiting: queue.Queue[JsonObject] = queue.Queue()
        self._replies[identifier] = waiting
        request: JsonObject = {
            "jsonrpc": "2.0",
            "id": identifier,
            "method": "tools/call",
            "params": {"name": "list_slots", "arguments": {}},
        }
        try:
            self._send_router((json.dumps(request) + "\n").encode("utf-8"))
            reply: JsonObject = waiting.get(timeout=ROUTER_WAIT)
        except queue.Empty as error:
            raise Silent() from error
        finally:
            self._replies.pop(identifier, None)
        rhinos: list[JsonObject] = []
        entry: object
        for entry in _slots(reply.get("result")):
            if isinstance(entry, dict):
                rhinos.append(entry)
        return rhinos

    def _answer(self, identifier: object, text: str) -> None:
        """A tool result made here: the call did not reach the router."""
        result: JsonObject = {"content": [{"type": "text", "text": text}], "isError": True}
        reply: JsonObject = {"jsonrpc": "2.0", "id": identifier, "result": result}
        self._send_client((json.dumps(reply) + "\n").encode("utf-8"))

    def _send_router(self, raw: bytes) -> None:
        stream: IO[bytes] | None = self._router.stdin
        assert stream is not None
        with self._to_router:
            try:
                stream.write(raw if raw.endswith(b"\n") else raw + b"\n")
                stream.flush()
            # The router ended; pump_router ends this process.
            except OSError:
                pass


def _decode(raw: bytes) -> JsonObject | None:
    try:
        message: object = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    return message if isinstance(message, dict) else None


def _slots(result: object) -> list[object]:
    """The Rhinos in a list_slots result: text content holding {"payload": [{"slotId", "pid", ...}]}."""
    content: object = result.get("content") if isinstance(result, dict) else None
    block: object
    for block in content if isinstance(content, list) else []:
        text: object = block.get("text") if isinstance(block, dict) else None
        if not isinstance(text, str):
            continue
        try:
            listed: object = json.loads(text)
        except ValueError:
            continue
        payload: object = listed.get("payload") if isinstance(listed, dict) else None
        if isinstance(payload, list):
            return payload
    return []


def main() -> int:
    command: list[str] = sys.argv[1:]
    if not command:
        sys.stderr.write("Usage: rhino_server.py <router> [arguments]\n")
        return 2
    try:
        router: subprocess.Popen[bytes] = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as error:
        sys.stderr.write(f"The Rhino MCP router could not start: {error}\n")
        return 1
    relay: Relay = Relay(router, sys.stdout.buffer, Sync())

    def from_router() -> None:
        try:
            relay.pump_router()
        finally:
            # The router ended: so does this server, though the main thread still waits for input.
            os._exit(router.wait())

    threading.Thread(target=from_router, daemon=True, name="rhino-router").start()
    raw: bytes
    for raw in sys.stdin.buffer:
        if raw.strip():
            relay.handle(raw)
    # Claude Code closed the server: the router ends when its input closes.
    try:
        if router.stdin is not None:
            router.stdin.close()
        router.wait(timeout=10.0)
    except (OSError, subprocess.TimeoutExpired):
        router.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
