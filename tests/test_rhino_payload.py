"""Rhino sync requests decoded and checked, and the bridge's waiting requests, without Blender."""

from __future__ import annotations

import base64
import importlib.util
import struct
import sys
import threading
import unittest
from concurrent.futures import Future
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import Any, cast
from unittest.mock import patch

ROOT: Path = Path(__file__).resolve().parents[1]
JsonObject = dict[str, object]


def module(name: str, path: str) -> ModuleType:
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: result}):
        spec.loader.exec_module(result)
    return result


def floats(*values: float) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}f", *values)).decode("ascii")


def integers(*values: int) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}i", *values)).decode("ascii")


def shorts(*values: int) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}H", *values)).decode("ascii")


SQUARE: str = floats(0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0)
UP: str = floats(0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1)


def load_payload() -> ModuleType:
    """payload.py on its own; it stays in sys.modules so numpy is imported only once."""
    name: str = "_rhino_payload_test"
    if name in sys.modules:
        return sys.modules[name]
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / "app/drawing_app/rhino/payload.py")
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    sys.modules[name] = result
    spec.loader.exec_module(result)
    return result


class PayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.payload: ModuleType = load_payload()

    def decode(self, **params: object) -> Any:
        request: JsonObject = {"session": "s1"}
        request.update(params)
        return self.payload.decode(request)

    def test_mesh_arrays(self) -> None:
        batch: Any = self.decode(
            begin=True,
            commit=True,
            source="house.3dm",
            meshes=[
                {
                    "key": "a",
                    "hash": "h1",
                    "v": SQUARE,
                    "n": UP,
                    "f": integers(0, 1, 2, 0, 2, 3),
                    "e": integers(0, 1, 2, 3),
                    "slots": shorts(0, 1),
                    "colors": [[1, 0, 0, 1], [0, 0, 1, 0.5]],
                }
            ],
        )
        self.assertTrue(batch.begin and batch.commit and not batch.end and not batch.close)
        self.assertEqual(batch.source, "house.3dm")
        mesh: Any = batch.meshes[0]
        self.assertEqual((mesh.key, mesh.digest), ("a", "h1"))
        self.assertEqual(mesh.vertices.shape, (4, 3))
        self.assertEqual(mesh.normals.shape, (4, 3))
        self.assertEqual(mesh.triangles.tolist(), [[0, 1, 2], [0, 2, 3]])
        self.assertEqual(mesh.edges.tolist(), [[0, 1], [2, 3]])
        self.assertEqual(mesh.slots.tolist(), [0, 1])
        self.assertEqual(mesh.colors, ((1.0, 0.0, 0.0, 1.0), (0.0, 0.0, 1.0, 0.5)))

    def test_degenerate_faces_and_edges_are_dropped(self) -> None:
        mesh: Any = self.decode(
            meshes=[
                {
                    "key": "a",
                    "v": SQUARE,
                    "f": integers(0, 1, 1, 0, 2, 3, 2, 2, 2),
                    "e": integers(1, 1, 0, 3),
                    "slots": shorts(0, 5, 0),
                    "colors": [[1, 1, 1, 1], [0, 0, 0, 1]],
                }
            ]
        ).meshes[0]
        self.assertEqual(mesh.triangles.tolist(), [[0, 2, 3]])
        # The slot follows its triangle and is limited to the colours sent.
        self.assertEqual(mesh.slots.tolist(), [1])
        self.assertEqual(mesh.edges.tolist(), [[0, 3]])

    def test_optional_parts(self) -> None:
        mesh: Any = self.decode(meshes=[{"key": "points", "v": SQUARE, "n": floats(0, 0, 1)}]).meshes[0]
        # Normals must match the vertices one to one; slots must match the triangles.
        self.assertIsNone(mesh.normals)
        self.assertIsNone(mesh.slots)
        self.assertEqual((len(mesh.triangles), len(mesh.edges)), (0, 0))
        self.assertEqual(mesh.colors, ())

    def test_objects(self) -> None:
        matrix: list[float] = [1, 0, 0, 5, 0, 1, 0, 6, 0, 0, 1, 7, 0, 0, 0, 1]
        batch: Any = self.decode(
            objects=[
                {"id": "a", "hash": "h", "name": "Wall", "layer": "Walls::Glass", "colors": [[2, -1, 0.5, 1]]},
                {"id": "b", "mesh": "def:1", "matrix": matrix},
            ],
            remove=["c"],
            remove_meshes=["def:2"],
            end=True,
        )
        first: Any = batch.objects[0]
        self.assertEqual((first.id, first.name, first.layer, first.mesh), ("a", "Wall", "Walls::Glass", "a"))
        self.assertIsNone(first.matrix)
        self.assertEqual(first.colors, ((1.0, 0.0, 0.5, 1.0),))
        second: Any = batch.objects[1]
        self.assertEqual((second.mesh, second.matrix), ("def:1", tuple(float(value) for value in matrix)))
        self.assertEqual((batch.remove, batch.remove_meshes, batch.end), (("c",), ("def:2",), True))

    def test_rejected_requests(self) -> None:
        cases: list[JsonObject] = [
            {"session": ""},
            {"meshes": [{"key": "a", "v": SQUARE, "f": integers(0, 1, 4)}]},
            {"meshes": [{"key": "a", "v": SQUARE, "e": integers(0, -1)}]},
            {"meshes": [{"key": "a", "v": floats(0, 0)}]},
            {"meshes": [{"key": "a", "v": floats(0, float("nan"), 0)}]},
            {"meshes": [{"key": "a", "v": "not base64!"}]},
            {"meshes": [{"v": SQUARE}]},
            {"meshes": "a"},
            {"objects": [{"id": "a", "matrix": [1, 2, 3]}]},
            {"objects": [{"id": "a", "colors": [[1, 1, 1]]}]},
            {"objects": [{"name": "no id"}]},
            {"remove": [3]},
        ]
        case: JsonObject
        for case in cases:
            with self.subTest(case=case), self.assertRaises(self.payload.PayloadError):
                self.decode(**case)


class WaitingRequestTests(unittest.TestCase):
    """A handler that raises Pending keeps its request until it has an answer."""

    def setUp(self) -> None:
        package: ModuleType = ModuleType("_rhino_bridge")
        setattr(package, "__path__", [])
        transcript: ModuleType = module("_rhino_bridge.transcript", "app/drawing_app/agent/transcript.py")
        with patch.dict(sys.modules, {"_rhino_bridge": package, "_rhino_bridge.transcript": transcript}):
            self.bridge_module: ModuleType = module("_rhino_bridge.bridge", "app/drawing_app/agent/bridge.py")
        self.news: list[str] = []
        self.asked: int = 0
        self.bridge: Any = self.bridge_module.Bridge(self.handle)

    def handle(self, method: str, params: JsonObject) -> JsonObject:
        if method == "wait":
            self.asked += 1
            if not self.news:
                raise self.bridge_module.Pending()
            return {"news": self.news.pop(0)}
        return {"echo": params.get("value")}

    def request(self, method: str, value: object = None) -> Future[JsonObject]:
        entry: Any = self.bridge_module.Request(method, {"value": value}, Future())
        cast(Any, self.bridge)._requests.put(entry)
        return cast("Future[JsonObject]", entry.result)

    def test_waiting_request_is_asked_again(self) -> None:
        waiting: Future[JsonObject] = self.request("wait")
        # Nothing to report: not an answer, so no redraw is caused and the request stays queued.
        self.assertEqual(self.bridge.pump(), 0)
        self.assertEqual(self.bridge.pump(), 0)
        self.assertFalse(waiting.done())
        self.assertEqual(self.asked, 2)
        self.news.append("resend")
        self.assertEqual(self.bridge.pump(), 1)
        self.assertEqual(waiting.result(timeout=1.0), {"news": "resend"})

    def test_other_requests_pass_a_waiting_one(self) -> None:
        waiting: Future[JsonObject] = self.request("wait")
        answers: list[Future[JsonObject]] = [self.request("echo", index) for index in range(6)]
        # The waiting request takes none of the four answers a pump may give.
        self.assertEqual(self.bridge.pump(), 4)
        self.assertEqual(self.bridge.pump(), 2)
        self.assertEqual([answer.result(timeout=1.0)["echo"] for answer in answers], [0, 1, 2, 3, 4, 5])
        self.assertFalse(waiting.done())

    def test_stop_releases_waiting_requests(self) -> None:
        waiting: Future[JsonObject] = self.request("wait")
        self.bridge.pump()
        released: threading.Event = threading.Event()
        waiting.add_done_callback(lambda _future: released.set())
        self.bridge.stop()
        self.assertTrue(released.wait(1.0))
        self.assertIsInstance(waiting.exception(), RuntimeError)

    def test_abandoned_waiting_request_is_dropped(self) -> None:
        waiting: Future[JsonObject] = self.request("wait")
        self.bridge.pump()
        waiting.cancel()
        self.bridge.pump()
        self.news.append("late")
        self.assertEqual(self.bridge.pump(), 0)
        self.assertEqual(self.news, ["late"])


if __name__ == "__main__":
    unittest.main()
