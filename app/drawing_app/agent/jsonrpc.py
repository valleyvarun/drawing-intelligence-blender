"""A child process that speaks JSON-RPC 2.0 as one JSON object per line on its standard input and output.

Codex's app-server and Antigravity's ACP server are both driven this way. Reader threads only queue what
arrives; the owner takes it on its own thread with take(). Pure Python, without Blender.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
from collections import deque
from typing import IO, Literal, TypeAlias

from .transcript import JsonObject

# What the reader threads queue: a decoded JSON line, or the process's exit code.
Item: TypeAlias = tuple[Literal["message"], JsonObject] | tuple[Literal["exit"], int]


class Peer:
    """One running process and the requests still waiting for its answer."""

    def __init__(self, name: str, versioned: bool = True) -> None:
        # Names the reader threads, for debugging.
        self._name: str = name
        # Whether messages carry "jsonrpc": "2.0"; Codex's app-server leaves it out.
        self._versioned: bool = versioned
        self._process: subprocess.Popen[bytes] | None = None
        self._queue: queue.Queue[Item] = queue.Queue()
        self._errors: deque[str] = deque(maxlen=40)
        self._requests: int = 0
        # Request id -> its method, until the process replies.
        self._pending: dict[int, str] = {}
        # Counts starts and stops, so an owner can tell that what it took came from an earlier process.
        self.generation: int = 0

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self, command: list[str], cwd: str, environment: dict[str, str]) -> None:
        """Start the process; raises OSError when it cannot be started."""
        self.close()
        process: subprocess.Popen[bytes] = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._process = process
        self._queue = queue.Queue()
        self._errors.clear()
        threading.Thread(
            target=self._read, args=(process, self._queue), daemon=True, name=self._name + "-stdout"
        ).start()
        threading.Thread(target=self._read_errors, args=(process,), daemon=True, name=self._name + "-stderr").start()

    def request(self, method: str, params: JsonObject) -> int:
        """Send a request; its answer comes back from take() with the same id."""
        self._requests += 1
        identifier: int = self._requests
        self._pending[identifier] = method
        self.write({"id": identifier, "method": method, "params": params})
        return identifier

    def notify(self, method: str, params: JsonObject) -> None:
        self.write({"method": method, "params": params})

    def respond(self, identifier: object, result: JsonObject) -> None:
        """Answer a request the process made."""
        self.write({"id": identifier, "result": result})

    def refuse(self, identifier: object, code: int, message: str) -> None:
        """Answer a request the process made with an error."""
        self.write({"id": identifier, "error": {"code": code, "message": message}})

    def answered(self, identifier: object) -> str:
        """The method of one of this peer's requests, taken off the waiting list; empty for any other id."""
        if isinstance(identifier, bool) or not isinstance(identifier, int):
            return ""
        return self._pending.pop(identifier, "")

    def write(self, message: JsonObject) -> None:
        """Send one message; raises OSError when the process is gone."""
        process: subprocess.Popen[bytes] | None = self._process
        if process is None or process.stdin is None:
            raise OSError("the process is not running")
        framed: JsonObject = {"jsonrpc": "2.0", **message} if self._versioned else message
        process.stdin.write((json.dumps(framed) + "\n").encode("utf-8"))
        process.stdin.flush()

    def take(self, budget: int = 400) -> list[Item]:
        """What has arrived since the last call, oldest first."""
        items: list[Item] = []
        _index: int
        for _index in range(budget):
            try:
                items.append(self._queue.get_nowait())
            except queue.Empty:
                break
        return items

    def errors(self, count: int = 6) -> str:
        """The last lines the process wrote to its error output."""
        return "\n".join(list(self._errors)[-count:]).strip()

    def close(self) -> None:
        """Stop the process and forget what was waiting; output still queued by its readers is dropped."""
        process: subprocess.Popen[bytes] | None = self._process
        self._process = None
        self._queue = queue.Queue()
        self._pending.clear()
        self.generation += 1
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                process.kill()

    def _read(self, process: subprocess.Popen[bytes], target: queue.Queue[Item]) -> None:
        stream: IO[bytes] | None = process.stdout
        if stream is None:
            return
        raw: bytes
        with stream:
            for raw in stream:
                line: str = raw.decode("utf-8", "replace").strip()
                if not line.startswith("{"):
                    continue
                try:
                    decoded: object = json.loads(line)
                except ValueError:
                    continue
                if isinstance(decoded, dict):
                    target.put(("message", decoded))
        target.put(("exit", process.wait()))

    def _read_errors(self, process: subprocess.Popen[bytes]) -> None:
        stream: IO[bytes] | None = process.stderr
        if stream is None:
            return
        raw: bytes
        with stream:
            for raw in stream:
                self._errors.append(raw.decode("utf-8", "replace").rstrip())
