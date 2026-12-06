"""The agent chat panel without Blender: its shapes, its Markdown, kept chats, and the panel itself.

ui/chat.py is driven with the real drawing helpers (ui/paint.py over a stand-in GPU and font) and a stand-in
for the agent package, so every view is laid out and drawn as in the app, and the widgets it records are the
ones ui/overlay.py serves. Nothing here starts Blender or an assistant.
"""

from __future__ import annotations

import base64
import colorsys
import importlib.util
import json
import math
import sys
import tempfile
import time
import unittest
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, patch

if TYPE_CHECKING:
    from drawing_app.agent.attachments import Attachment
    from drawing_app.agent.conversation import Chip, Conversation, Shown
    from drawing_app.agent.history import History, Listed, SavedChat
    from drawing_app.agent.provider import Account, Choice, ModelChoice, Status
    from drawing_app.agent.transcript import Approval, ToolCall, Transcript
    from drawing_app.core.state import AppState
    from drawing_app.ui.chat import ChatPanel
    from drawing_app.ui.glyphs import Glyph
    from drawing_app.ui.richtext import Block, Layout, Run, Span
    from drawing_app.ui.vector import Mark, Point, Polyline
    from drawing_app.ui.widgets import Edit, MenuRow, Widget

ROOT: Path = Path(__file__).resolve().parents[1]
PACKAGE: str = "_panel_test"
# paint.py loads numpy; loaded here first, it is not loaded again under each test's module table.
import_module("numpy")
THEMES: tuple[str, ...] = ("white", "light", "dark")
REPLY: str = """The roof is **two pipes** meeting at the ridge, and I kept *your* colour.

### What changed
- Drew the ridge with `draw_stroke`
- Moved the camera to the front view

1. Check the overhang
2. Tell me if the pitch is right

```python
api.draw_stroke(points, kind="pipe")
```

More in the [scripting guide](https://example.com/guide)."""


@dataclass(frozen=True)
class Named:
    """An assistant as the panel names it."""

    key: str
    label: str
    account: str


NAMES: dict[str, Named] = {
    "claude": Named("claude", "Claude Code", "Claude"),
    "codex": Named("codex", "Codex", "ChatGPT"),
    "antigravity": Named("antigravity", "Antigravity", "Google"),
}


def width_of(text: str, size: float, mono: bool) -> float:
    """A stand-in font: every character is half as wide as the text is tall."""
    return len(text) * size * 0.5


class Actor:
    """Stands in for an assistant's session: what the panel reads of it."""

    def __init__(self, modules: dict[str, ModuleType]) -> None:
        provider: ModuleType = modules[PACKAGE + ".agent.provider"]
        self.transcript: Transcript = cast("Transcript", modules[PACKAGE + ".agent.transcript"].Transcript())
        self.model: str = "astra-2"
        self.version: str = "stand-in 3.2.1"
        self.missing_cli: bool = False
        self.account: Account = cast("Account", provider.Account("ada@example.com", "Pro", True))
        self.models: list[ModelChoice] = [
            cast("ModelChoice", provider.ModelChoice("default", "Default", "Astra 2 · most capable", (), "astra-2")),
            cast("ModelChoice", provider.ModelChoice("astra-2", "Astra 2", "Most capable", ("low", "medium", "high"))),
            cast("ModelChoice", provider.ModelChoice("comet", "Comet", "Fast and light", ())),
        ]
        self.signing_in: bool = False
        self.attachments: list[Attachment] = []
        self.servers: dict[str, str] = {}
        self.status: Status = "idle"
        self.conversation_id: str = ""
        self.mode: str = "default"
        self.modes: tuple[Choice, ...] = (("default", "Ask before edits"), ("acceptEdits", "Edit workspace files"))
        self.effort: str = ""
        self._levels: Callable[[list[ModelChoice], str, str], tuple[Choice, ...]] = provider.effort_choices

    def efforts(self, chosen: str) -> tuple[Choice, ...]:
        return self._levels(self.models, chosen, self.model)


class Stage:
    """What the panel asks the agent package for, held by the test."""

    def __init__(self, modules: dict[str, ModuleType]) -> None:
        self.key: str = ""
        self.actors: dict[str, Actor] = {}
        self.talks: dict[str, Conversation] = {}
        self.kept: list[Listed] = []
        self.history: bool = False
        self.choices: dict[tuple[str, str], str] = {}
        self.moving: list[float] = []
        self.rhino: str = "missing"
        name: str
        for name in NAMES:
            self.actors[name] = Actor(modules)
            self.talks[name] = cast(
                "Conversation", modules[PACKAGE + ".agent.conversation"].Conversation(self.actors[name].transcript)
            )

    def provider(self) -> str:
        return self.key

    def assistant(self, key: str = "") -> Named:
        return NAMES.get(key or self.key, NAMES["claude"])

    def session(self, key: str = "") -> Actor:
        return self.actors[self.assistant(key).key]

    def conversation(self) -> Conversation:
        return self.talks[self.assistant().key]

    def chats(self) -> list[Listed]:
        return list(self.kept)

    def history_open(self) -> bool:
        return self.history

    def animate(self, seconds: float) -> None:
        self.moving.append(seconds)

    def saved(self, key: str, name: str) -> str:
        return self.choices.get((key, name), "")

    def folder(self) -> str:
        return "C:/Drawings/House"

    def rhino_state(self) -> str:
        return self.rhino


class PanelCase(unittest.TestCase):
    """Loads the chat's modules under a private package, over a stand-in GPU, font, and agent package."""

    def setUp(self) -> None:
        self.modules: dict[str, ModuleType] = {}
        name: str
        for name in (PACKAGE, PACKAGE + ".core", PACKAGE + ".agent", PACKAGE + ".ui"):
            package: ModuleType = ModuleType(name)
            setattr(package, "__path__", [])
            self.modules[name] = package
        self.gpu: MagicMock = MagicMock()
        self.gpu.state.viewport_get.return_value = (0, 0, 600, 1800)
        self.gpu.state.scissor_get.return_value = (0, 0, 0, 0)
        self.gpu.state.blend_get.return_value = "ALPHA"
        self.blf: MagicMock = MagicMock()
        # The size the stand-in font was last set to.
        self.size: float = 13.0
        self.blf.size.side_effect = self.set_size
        self.blf.dimensions.side_effect = self.measure_text
        blender: ModuleType = ModuleType(PACKAGE + ".core.blender")
        setattr(blender, "gpu", self.gpu)
        setattr(blender, "blf", self.blf)
        setattr(blender, "bpy", MagicMock())
        setattr(blender, "batch_for_shader", MagicMock())
        setattr(blender, "Matrix", MagicMock())
        self.modules[blender.__name__] = blender
        self.state: ModuleType = self.load("core.state")
        self.app: AppState = cast("AppState", self.state.get_state())
        self.theme: ModuleType = self.load("core.theme")
        for name in ("transcript", "attachments", "history", "conversation", "provider"):
            self.load("agent." + name)
        for name in ("vector", "glyphs", "richtext", "widgets"):
            self.load("ui." + name)
        self.paint: ModuleType = self.load("ui.paint")
        setattr(self.paint, "_FONT", 0)
        setattr(self.paint, "_MONO", 0)
        # What the last draw put on the screen. Icons by name; then rectangles (x, y, w, h), text (x, baseline,
        # width) and icons (x, y, size), each with whether it was drawn inside the scrolling area.
        self.icons: list[str] = []
        self.rects: list[tuple[float, float, float, float, bool]] = []
        self.words: list[tuple[str, float, float, float, bool]] = []
        self.shapes: list[tuple[str, float, float, float, bool]] = []
        self.draw_icon: Callable[..., None] = self.paint.glyph
        self.draw_rect: Callable[..., None] = self.paint.rect
        self.draw_text: Callable[..., None] = self.paint.text
        setattr(self.paint, "glyph", self.icon)
        setattr(self.paint, "rect", self.rect)
        setattr(self.paint, "text", self.write)
        self.stage: Stage = Stage(self.modules)
        agent: ModuleType = self.modules[PACKAGE + ".agent"]
        for name in (
            "provider",
            "assistant",
            "session",
            "conversation",
            "chats",
            "history_open",
            "animate",
            "saved",
            "folder",
            "rhino_state",
        ):
            setattr(agent, name, getattr(self.stage, name))
        setattr(self.modules[PACKAGE], "agent", agent)
        self.chat: ModuleType = self.load("ui.chat")
        self.panel: ChatPanel = cast("ChatPanel", self.chat.ChatPanel())

    def load(self, short: str) -> ModuleType:
        """Load one of the app's modules from its file, among the others loaded so far."""
        name: str = f"{PACKAGE}.{short}"
        spec: ModuleSpec | None = importlib.util.spec_from_file_location(
            name, ROOT / "app/drawing_app" / (short.replace(".", "/") + ".py")
        )
        assert spec is not None and spec.loader is not None
        result: ModuleType = importlib.util.module_from_spec(spec)
        self.modules[name] = result
        with patch.dict(sys.modules, self.modules):
            spec.loader.exec_module(result)
        return result

    def part(self, short: str) -> ModuleType:
        return self.modules[f"{PACKAGE}.{short}"]

    def set_size(self, font: int, size: float) -> None:
        self.size = size

    def measure_text(self, font: int, label: str) -> tuple[float, float]:
        return (len(label) * self.size * 0.5, self.size)

    def clipped(self) -> bool:
        """Whether drawing is now kept to the scrolling area."""
        return bool(getattr(self.paint, "_CLIPS"))

    def icon(self, name: str, x: float, y: float, size: float, color: tuple[float, ...], weight: float = 0.0) -> None:
        self.icons.append(name)
        self.shapes.append((name, x, y, size, self.clipped()))
        self.draw_icon(name, x, y, size, color, weight)

    def rect(self, x: float, y: float, w: float, h: float, color: tuple[float, ...], radius: float = 0.0) -> None:
        self.rects.append((x, y, w, h, self.clipped()))
        self.draw_rect(x, y, w, h, color, radius)

    def write(
        self,
        label: str,
        x: float,
        y: float,
        size: float = 13.0,
        color: tuple[float, ...] | None = None,
        max_width: float = 0.0,
        *,
        weight: float = 0.0,
        mono: bool = False,
        slant: bool = False,
    ) -> None:
        wide: float = width_of(label, size, mono)
        self.words.append((label, x, y, min(wide, max_width) if max_width > 0.0 else wide, self.clipped()))
        self.draw_text(label, x, y, size, color, max_width, weight=weight, mono=mono, slant=slant)

    def actor(self) -> Actor:
        return self.stage.session()

    def draw(
        self,
        width: float = 270.0,
        height: float = 900.0,
        edit: Edit | None = None,
        hover: tuple[float, float] | None = None,
    ) -> dict[str, Widget]:
        """Draw the panel at (5, 5) and return its widgets by key."""
        self.blf.draw.reset_mock()
        self.icons.clear()
        self.rects.clear()
        self.words.clear()
        self.shapes.clear()
        found: dict[str, Widget] = {}
        widget: Widget
        for widget in self.panel.draw(5.0, 5.0, width, height, edit, hover):
            self.assertNotIn(widget.key, found)
            found[widget.key] = widget
        return found

    def texts(self) -> list[str]:
        """The text drawn by the last draw, in order."""
        drawn: list[str] = []
        index: int
        for index in range(len(self.blf.draw.call_args_list)):
            drawn.append(str(self.blf.draw.call_args_list[index].args[1]))
        return drawn

    @staticmethod
    def keys(found: dict[str, Widget], prefix: str) -> list[str]:
        result: list[str] = []
        key: str
        for key in found:
            if key.startswith(prefix):
                result.append(key)
        return sorted(result)

    def talk(self) -> Approval:
        """A reply in the middle of its work: a message, three steps, and a question about running code."""
        self.stage.key = "codex"
        talk: Transcript = self.actor().transcript
        talk.add_user("Draw a roof")
        first: ToolCall = talk.tool("t1", "mcp__blender__scene_info")
        first.status = "done"
        second: ToolCall = talk.tool("t2", "mcp__blender__draw_stroke")
        second.input = {"kind": "pipe"}
        third: ToolCall = talk.tool("t3", "mcp__rhino__run_python_script")
        third.status = "error"
        third.result = "Rhino is not running"
        lines: list[str] = []
        number: int
        for number in range(12):
            lines.append(f"line_{number} = api.object_info('Pipe {number}')")
        ask: Approval = talk.add_approval(
            "ask-1", "mcp__blender__execute_python", {"code": "\n".join(lines)}, "Read twelve pipes"
        )
        self.actor().status = "waiting"
        return ask

    def finish(self, ask: Approval) -> None:
        """The reply ends: the question was allowed, the running step is done, and the text and a notice came."""
        talk: Transcript = self.actor().transcript
        ask.status = "always"
        talk.tool("t2", "").status = "done"
        talk.add_text(REPLY, streaming=False)
        talk.add_notice("Rhino MCP could not start.", error=True)
        self.actor().status = "idle"


class ShapeTests(PanelCase):
    def test_paths_flatten_as_svg_reads_them(self) -> None:
        flatten: Callable[..., list[Polyline]] = self.part("ui.vector").flatten
        self.assertEqual(flatten("M2 2h10v10h-10z"), [[(2.0, 2.0), (12.0, 2.0), (12.0, 12.0), (2.0, 12.0), (2.0, 2.0)]])
        # Numbers run together as icon files write them, and pairs after a move are lines.
        self.assertEqual(flatten("M1 1 2 2l.5.5-1-1"), [[(1.0, 1.0), (2.0, 2.0), (2.5, 2.5), (1.5, 1.5)]])
        self.assertEqual(flatten("M0 0L1 0M5 5L6 5"), [[(0.0, 0.0), (1.0, 0.0)], [(5.0, 5.0), (6.0, 5.0)]])
        # A half circle keeps to its radius, ends where it says, and turns the way its flag says.
        arc: Polyline = flatten("M0 5a5 5 0 0 1 10 0")[0]
        self.assertEqual((arc[0], arc[-1]), ((0.0, 5.0), (10.0, 5.0)))
        point: Point
        for point in arc:
            self.assertAlmostEqual(math.dist(point, (5.0, 5.0)), 5.0, places=6)
        self.assertLess(min(point[1] for point in arc), 0.1)
        other: Polyline = flatten("M0 5a5 5 0 0 0 10 0")[0]
        self.assertGreater(max(point[1] for point in other), 9.9)
        # Radii too short for the chord grow until they reach.
        self.assertEqual(flatten("M0 0a1 1 0 0 1 10 0")[0][-1], (10.0, 0.0))
        curve: Polyline = flatten("M0 0C0 10 10 10 10 0")[0]
        self.assertEqual(curve[-1], (10.0, 0.0))
        self.assertGreater(len(curve), 10)
        self.assertAlmostEqual(max(point[1] for point in curve), 7.5, places=1)
        # However fine the detail asked for, a curve stays a small drawing.
        self.assertLess(len(flatten("M0 0C0 1000 1000 1000 1000 0A500 500 0 1 1 0 0", 0.0001)[0]), 200)
        self.assertEqual(flatten("not a path"), [])

    def test_every_icon_is_a_small_drawing_on_its_grid(self) -> None:
        glyphs: ModuleType = self.part("ui.glyphs")
        names: tuple[str, ...] = glyphs.names()
        for name in ("clip", "up", "stop", "copy", "thumb_up", "thumb_down", "check", "x", "history", "new_chat"):
            self.assertIn(name, names)
        name: str
        for name in names:
            shape: Glyph = glyphs.glyph(name)
            outlines: list[tuple[Point, ...]] = list(shape.strokes) + list(shape.fills)
            self.assertTrue(outlines, name)
            count: int = 0
            outline: tuple[Point, ...]
            for outline in outlines:
                self.assertGreater(len(outline), 1, name)
                count += len(outline)
                point: Point
                for point in outline:
                    self.assertTrue(-0.5 <= point[0] <= 24.5 and -0.5 <= point[1] <= 24.5, (name, point))
            self.assertLess(count, 700, name)
            self.assertIs(glyphs.glyph(name), shape)
        self.assertEqual(glyphs.glyph("no such icon").strokes, ())
        loop: tuple[Point, ...] = glyphs.loop()
        self.assertTrue(20 < len(loop) < 400, len(loop))

    def test_parts_of_a_line_and_easing(self) -> None:
        vector: ModuleType = self.part("ui.vector")
        line: Polyline = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0)]
        self.assertEqual(vector.part(line, 0.25, 0.75), [(5.0, 0.0), (10.0, 0.0), (10.0, 5.0)])
        self.assertEqual(vector.part(line, 0.0, 1.0), line)
        self.assertEqual(vector.part(line, 0.5, 0.5), [])
        self.assertEqual(vector.part([(1.0, 1.0)], 0.0, 1.0), [])
        self.assertEqual(vector.ease(0.3, 0.0, 0.2, 1.0, 0.0), 0.0)
        self.assertEqual(vector.ease(0.3, 0.0, 0.2, 1.0, 1.0), 1.0)
        before: float = 0.0
        step: int
        for step in range(1, 21):
            value: float = vector.ease(0.3, 0.0, 0.2, 1.0, step / 20)
            self.assertGreaterEqual(value, before)
            before = value
        self.assertAlmostEqual(vector.ease(0.0, 0.0, 1.0, 1.0, 0.4), 0.4, places=4)

    def test_a_wide_line_is_filled_between_its_two_edges(self) -> None:
        sides: Callable[..., tuple[Polyline, Polyline]] = self.part("ui.vector").sides
        # The left edge is to the left of the way the line runs.
        self.assertEqual(
            sides([(0.0, 0.0), (10.0, 0.0)], 1.0), ([(0.0, 1.0), (10.0, 1.0)], [(0.0, -1.0), (10.0, -1.0)])
        )
        left: Polyline
        right: Polyline
        left, right = sides([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0)], 1.0)
        # At a bend the edges meet in a mitre, so the strip between them has no gap.
        self.assertAlmostEqual(math.dist(left[1], (9.0, 1.0)), 0.0)
        self.assertAlmostEqual(math.dist(right[1], (11.0, -1.0)), 0.0)
        self.assertEqual((left[0], right[2]), ((0.0, 1.0), (11.0, 10.0)))
        # A point written twice counts once; a sharp bend's mitre is cut at three widths.
        self.assertEqual(len(sides([(0.0, 0.0), (0.0, 0.0), (5.0, 0.0)], 1.0)[0]), 2)
        self.assertEqual(sides([(3.0, 3.0), (3.0, 3.0)], 1.0), ([], []))
        left, right = sides([(0.0, 0.0), (10.0, 0.0), (0.0, 0.5)], 1.0)
        self.assertAlmostEqual(math.dist(left[1], (10.0, 0.0)), 3.0, places=6)
        left, right = sides([(0.0, 0.0), (10.0, 0.0), (0.0, 0.0)], 1.0)
        self.assertEqual((left[1], right[1]), ((10.0, 1.0), (10.0, -1.0)))
        # A wide, solid line is one filled strip with two thin smooth edges; a thin or see-through one is not.
        batch: MagicMock = cast(MagicMock, self.modules[PACKAGE + ".core.blender"].batch_for_shader)
        batch.reset_mock()
        self.paint.band([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0)], (1.0, 0.0, 1.0, 1.0), 4.0)
        kinds: list[str] = [str(call.args[1]) for call in batch.call_args_list]
        self.assertEqual(kinds, ["TRIS", "LINES", "LINES"])
        strip: dict[str, list[Point]] = batch.call_args_list[0].args[2]
        self.assertEqual(len(strip["pos"]), 6)
        self.assertEqual(batch.call_args_list[0].kwargs["indices"], [(0, 1, 3), (1, 4, 3), (1, 2, 4), (2, 5, 4)])
        # The strip stops half a pixel inside the line's edge.
        self.assertEqual((strip["pos"][0], strip["pos"][3]), ((0.0, 1.5), (0.0, -1.5)))
        batch.reset_mock()
        self.paint.band([(0.0, 0.0), (10.0, 0.0)], (1.0, 0.0, 1.0, 1.0), 2.0)
        self.paint.band([(0.0, 0.0), (10.0, 0.0)], (1.0, 0.0, 1.0, 0.5), 4.0)
        self.assertEqual([str(call.args[1]) for call in batch.call_args_list], ["LINES", "LINES"])

    def test_the_mark_turns_while_the_agent_works_and_settles_whole(self) -> None:
        vector: ModuleType = self.part("ui.vector")
        still: Mark = vector.STILL
        self.assertEqual((still.dot, still.arcs), (1.0, ((0.0, 1.0),)))
        self.assertEqual(vector.settling(vector.SETTLE), still)
        self.assertEqual(vector.settling(-1.0).arcs, ())
        early: Mark = vector.settling(0.2)
        self.assertTrue(0.0 < early.arcs[0][1] < 1.0 and early.echo == 0.0, early)
        step: int
        for step in range(40):
            mark: Mark = vector.working(step * 0.05)
            self.assertTrue(0.67 <= mark.dot <= 1.0 and mark.echo == 0.0, mark)
            length: float = 0.0
            span: tuple[float, float]
            for span in mark.arcs:
                self.assertTrue(0.0 <= span[0] < span[1] <= 1.0, mark)
                length += span[1] - span[0]
            self.assertTrue(0.03 < length < 0.63, mark)
        # One turn later the mark is where it was.
        self.assertEqual(vector.working(0.3), vector.working(0.3 + vector.TURN))


class MarkdownTests(PanelCase):
    @staticmethod
    def marks(spans: tuple[Span, ...]) -> list[tuple[str, str]]:
        """Each span's text with its styles as letters: b(old), i(talic), c(ode), l(ink)."""
        found: list[tuple[str, str]] = []
        span: Span
        for span in spans:
            style: str = ("b" if span.bold else "") + ("i" if span.italic else "") + ("c" if span.code else "")
            found.append((span.text, style + ("l" if span.link else "")))
        return found

    def test_inline_marks(self) -> None:
        inline: Callable[[str], tuple[Span, ...]] = self.part("ui.richtext").inline
        spans: tuple[Span, ...] = inline(
            "Use `draw_stroke` for **two pipes** and *your* [guide](https://example.com/a)."
        )
        self.assertEqual(
            self.marks(spans),
            [
                ("Use ", ""),
                ("draw_stroke", "c"),
                (" for ", ""),
                ("two pipes", "b"),
                (" and ", ""),
                ("your", "i"),
                (" ", ""),
                ("guide", "l"),
                (".", ""),
            ],
        )
        self.assertEqual(spans[7].link, "https://example.com/a")
        # Marks nest; stars that are not marks stay, and so does a link that is not a web address.
        self.assertEqual(self.marks(inline("**bold with `code`**")), [("bold with ", "b"), ("code", "bc")])
        self.assertEqual(self.marks(inline("2 * 3 * 4")), [("2 * 3 * 4", "")])
        self.assertEqual(self.marks(inline("[run](javascript:alert(1))")), [("[run](javascript:alert(1))", "")])
        self.assertEqual(inline(""), ())

    def test_blocks(self) -> None:
        parse: Callable[[str], list[Block]] = self.part("ui.richtext").parse
        source: str = (
            "Intro line\nsecond line\n\n### Steps\n- one\n* two\n\n1. first\n2. second\n\n"
            "```python\nprint(1)\n\nprint(2)\n```\nAfter"
        )
        blocks: list[Block] = parse(source)
        kinds: list[str] = []
        markers: list[str] = []
        groups: list[int] = []
        block: Block
        for block in blocks:
            kinds.append(block.kind)
            if block.kind == "item":
                markers.append(block.marker)
                groups.append(block.group)
        self.assertEqual(kinds, ["paragraph", "heading", "item", "item", "item", "item", "code", "paragraph"])
        self.assertEqual(markers, ["•", "•", "1.", "2."])
        self.assertEqual((groups[0], groups[2]), (groups[1], groups[3]))
        self.assertNotEqual(groups[0], groups[2])
        # A paragraph keeps its own line breaks, and code is kept as written, without its fence.
        self.assertEqual(self.marks(blocks[0].spans), [("Intro line", ""), ("\n", ""), ("second line", "")])
        self.assertEqual(self.marks(blocks[6].spans), [("print(1)\n\nprint(2)", "c")])
        self.assertEqual(self.part("ui.richtext").plain(blocks[1:4]), "Steps\n• one\n• two")
        self.assertEqual(parse(""), [])

    def test_layout_keeps_to_its_width(self) -> None:
        richtext: ModuleType = self.part("ui.richtext")
        source: str = REPLY + "\n\nA_word_far_too_long_for_any_line_of_the_panel_so_it_has_to_be_cut_somewhere_in_it"
        heights: list[float] = []
        width: float
        for width in (120.0, 200.0, 260.0):
            laid: Layout = richtext.layout(richtext.parse(source), width, width_of)
            self.assertGreater(len(laid.runs), 15)
            run: Run
            for run in laid.runs:
                self.assertLessEqual(run.x + run.width, width + 0.01, (width, run))
                self.assertTrue(0.0 <= run.y and run.y + run.height <= laid.height + 0.01, (width, run))
                self.assertEqual(run.text, run.text.rstrip())
            self.assertEqual(len(laid.boxes), 1)
            self.assertEqual((laid.boxes[0].x, laid.boxes[0].w), (0.0, width))
            heights.append(laid.height)
        # The narrower the panel, the taller the reply.
        self.assertTrue(heights[0] > heights[1] > heights[2] > 0.0, heights)
        laid = richtext.layout(richtext.parse(REPLY), 260.0, width_of)
        styles: dict[str, Run] = {}
        for run in laid.runs:
            styles[run.text] = run
        self.assertTrue(styles["two pipes"].bold and styles["your"].italic)
        self.assertTrue(styles["draw_stroke"].mono and styles["draw_stroke"].boxed)
        self.assertTrue(styles["What changed"].bold)
        self.assertEqual(styles["scripting guide"].link, "https://example.com/guide")
        self.assertTrue(styles["•"].marker and styles["2."].marker)
        self.assertTrue(styles['api.draw_stroke(points, kind="pipe")'].mono)
        # Items of one list sit closer together than paragraphs.
        tops: list[float] = [run.y for run in laid.runs if run.marker]
        self.assertAlmostEqual(tops[1] - tops[0], richtext.LINE + richtext.ITEM_GAP)
        self.assertAlmostEqual(tops[2] - tops[1], richtext.LINE + richtext.PARAGRAPH_GAP)
        self.assertEqual(richtext.layout([], 200.0, width_of).height, 0.0)

    def test_words_written_together_stay_on_one_line(self) -> None:
        richtext: ModuleType = self.part("ui.richtext")
        source: str = "More in the [scripting guide](https://example.com/guide)."

        def placed(width: float) -> dict[str, Run]:
            found: dict[str, Run] = {}
            run: Run
            for run in richtext.layout(richtext.parse(source), width, width_of).runs:
                found[run.text] = run
            return found

        # Everything fits on one line of 190; in 180 the link's last word fits but not the full stop after it.
        runs: dict[str, Run] = placed(190.0)
        self.assertEqual(sorted(runs), [".", "More in the", "scripting guide"])
        self.assertEqual(runs["."].y, runs["scripting guide"].y)
        runs = placed(180.0)
        # The full stop does not go down alone: the word it ends goes with it.
        self.assertEqual(sorted(runs), [".", "More in the", "guide", "scripting"])
        self.assertEqual((runs["scripting"].y, runs["guide"].y), (runs["More in the"].y, runs["."].y))
        self.assertGreater(runs["guide"].y, runs["scripting"].y)
        self.assertEqual(runs["guide"].x, 0.0)
        self.assertAlmostEqual(runs["."].x, runs["guide"].x + runs["guide"].width)
        self.assertEqual(runs["guide"].link, "https://example.com/guide")
        # Marks inside a word do not break it either, and a word too long for any line is still cut.
        source = "It is un**believ**able, really."
        runs = placed(100.0)
        self.assertEqual(sorted(runs), ["It is", "able,", "believ", "really.", "un"])
        self.assertEqual((runs["un"].y, runs["believ"].y), (runs["able,"].y, runs["un"].y))
        self.assertGreater(runs["un"].y, runs["It is"].y)
        self.assertGreater(runs["really."].y, runs["un"].y)
        source = "x" * 40 + "**y**"
        width: float
        for width in (60.0, 100.0):
            run: Run
            for run in richtext.layout(richtext.parse(source), width, width_of).runs:
                self.assertLessEqual(run.x + run.width, width + 0.01, run)


class KeptChatTests(PanelCase):
    def test_history_keeps_lists_and_reopens_a_chat(self) -> None:
        history_module: ModuleType = self.part("agent.history")
        conversation_module: ModuleType = self.part("agent.conversation")
        transcript_type: Callable[[], Transcript] = self.part("agent.transcript").Transcript
        folder: str
        with tempfile.TemporaryDirectory() as folder:
            history: History = history_module.History(Path(folder) / "history", ("claude", "codex", "antigravity"))
            self.assertEqual(history.chats(), [])
            talk: Transcript = transcript_type()
            talk.add_user("Draw a roof\nwith  two pipes")
            talk.add_text("Done.", streaming=False)
            talk.tool("t1", "mcp__rhino__run_python_script")
            talk.add_approval("r1", "mcp__blender__execute_python", {"code": "print(1)"}, "")
            current: Conversation = conversation_module.Conversation(talk)
            current.session_id = "thread-1"
            current.folder = "C:/Drawings"
            thumb: str = self.part("agent.attachments").thumb_text(1, 1, bytes(4))
            current.sent[1] = (conversation_module.Chip("shot.png", thumb), conversation_module.Chip("notes.txt"))
            kept: SavedChat | None = current.keep("codex")
            assert kept is not None
            self.assertEqual(
                (kept.title, kept.provider, kept.session_id), ("Draw a roof with two pipes", "codex", "thread-1")
            )
            # Unchanged, it is not kept a second time.
            self.assertIsNone(current.keep("codex"))
            history.save(kept)
            listed: list[Listed] = history.chats()
            self.assertEqual(
                [(item.id, item.title, item.provider) for item in listed], [(kept.id, kept.title, "codex")]
            )
            loaded: SavedChat | None = history.load(kept.id)
            assert loaded is not None
            self.assertEqual((loaded.session_id, loaded.folder), ("thread-1", "C:/Drawings"))
            again: Conversation = conversation_module.Conversation.reopened(loaded, transcript_type())
            shown: list[Shown] = again.entries()
            self.assertEqual([entry.kind for entry in shown], ["user", "text", "tool", "ask"])
            self.assertTrue(all(entry.id < 0 for entry in shown))
            # Nothing is left running or waiting, and what went with the message is still there.
            self.assertEqual((shown[2].status, shown[3].status), ("stopped", "cancelled"))
            self.assertEqual(shown[2].name, "Rhino · run_python_script")
            chips: tuple[Chip, ...] = shown[0].chips
            self.assertEqual([(chip.label, chip.thumb) for chip in chips], [("shot.png", thumb), ("notes.txt", "")])
            self.assertTrue(shown[0].time > 0 and shown[1].time > 0)
            self.assertEqual((again.id, again.session_id, again.folder), (kept.id, "thread-1", "C:/Drawings"))
            # Reopened and unchanged, it is not kept again; a new message is.
            self.assertIsNone(again.keep("codex"))
            again.transcript.add_user("And a chimney")
            later: SavedChat | None = again.keep("codex")
            assert later is not None
            self.assertEqual((later.id, len(later.entries)), (kept.id, 5))
            # A chat in which the user said nothing is not kept.
            quiet: Conversation = conversation_module.Conversation(transcript_type())
            quiet.transcript.add_notice("Signed in.")
            self.assertIsNone(quiet.keep("claude"))
            # Ids only name files in the folder; damaged files and other assistants do no harm.
            self.assertIsNone(history.load("../outside"))
            self.assertFalse(history_module.valid("a/b") or history_module.valid("") or history_module.valid("x" * 65))
            (Path(folder) / "history" / "broken.json").write_text("{", encoding="utf-8")
            other: dict[str, object] = {"id": "other", "provider": "someone", "title": "Other", "updated": 5}
            (Path(folder) / "history" / "other.json").write_text(json.dumps(other), encoding="utf-8")
            fresh: History = history_module.History(Path(folder) / "history", ("claude", "codex", "antigravity"))
            found: dict[str, str] = {}
            item: Listed
            for item in fresh.chats():
                found[item.id] = item.provider
            self.assertEqual(found, {kept.id: "codex", "other": "claude"})
            self.assertEqual(fresh.chats()[0].id, kept.id)
        self.assertEqual(history_module.title([]), "Conversation")
        long: str = history_module.title([{"kind": "user", "text": "word " * 40}])
        self.assertTrue(len(long) == 80 and long.endswith("…"), long)

    def test_times_as_the_panel_writes_them(self) -> None:
        conversation_module: ModuleType = self.part("agent.conversation")
        clock: Callable[[int], str] = conversation_module.clock
        when: Callable[[int, int], str] = conversation_module.when

        def at(day: int, hour: int, minute: int) -> int:
            return int(time.mktime((2026, 12, day, hour, minute, 0, 0, 0, -1)) * 1000)

        self.assertEqual(clock(at(6, 14, 5)), "2:05 PM")
        self.assertEqual(clock(at(6, 9, 7)), "9:07 AM")
        self.assertEqual(clock(at(6, 0, 0)), "12:00 AM")
        self.assertEqual(clock(at(6, 12, 30)), "12:30 PM")
        self.assertEqual(clock(0), "")
        today: int = at(6, 18, 0)
        self.assertEqual(when(at(6, 14, 5), today), "2:05 PM")
        self.assertEqual(when(at(5, 23, 59), today), "Yesterday")
        self.assertEqual(when(at(3, 8, 0), today), "3 Dec")
        self.assertEqual(when(0, today), "")

    def test_small_pictures_round_trip_and_damage_is_refused(self) -> None:
        attachments: ModuleType = self.part("agent.attachments")
        pixels: bytes = bytes(range(48))
        small: str = attachments.thumb_text(4, 3, pixels)
        self.assertTrue(small.startswith("4,3,"))
        self.assertEqual(attachments.thumb_pixels(small), (4, 3, pixels))
        # Sizes that do not fit the bytes, or the panel, make no picture.
        self.assertEqual(attachments.thumb_text(4, 3, pixels[:-1]), "")
        self.assertEqual(attachments.thumb_text(0, 3, b""), "")
        self.assertEqual(attachments.thumb_text(161, 1, bytes(161 * 4)), "")
        packed: str = small.split(",", 2)[2]
        damaged: str
        for damaged in (
            "",
            "4,3",
            "4,3,not base64!",
            "4,4," + packed,
            "a,3," + packed,
            "x" * 300_000,
            "999,999," + packed,
        ):
            self.assertIsNone(attachments.thumb_pixels(damaged), damaged[:20])
        # A file that claims one pixel but unpacks to megabytes is refused without being unpacked.
        bomb: str = "1,1," + base64.b64encode(zlib.compress(bytes(8_000_000))).decode("ascii")
        self.assertIsNone(attachments.thumb_pixels(bomb))
        picture: Attachment = attachments.image("shot.png", b"png", "image/png", thumb=small)
        self.assertEqual((picture.kind, picture.thumb), ("image", small))
        chips: tuple[Chip, ...] = self.part("agent.conversation").chips([picture, attachments.text("notes", "hi")])
        self.assertEqual([(chip.label, chip.thumb) for chip in chips], [("shot.png", small), ("notes", "")])

    def test_white_is_the_default_and_the_presets_are_shades_of_the_default_colour(self) -> None:
        state: ModuleType = self.state
        self.assertEqual((self.app.theme, self.app.agent_provider), ("white", ""))
        self.assertEqual(state.AGENT_PROVIDERS, ("claude", "codex", "antigravity"))
        presets: tuple[tuple[float, float, float], ...] = state.PRESET_COLORS
        self.assertEqual(len(presets), 6)
        self.assertEqual(presets[2], state.DEFAULT_COLOR)
        self.assertEqual(self.app.color, state.DEFAULT_COLOR)
        names: list[str] = []
        lights: list[float] = []
        base: tuple[float, float, float] = colorsys.rgb_to_hls(*state.linear_to_srgb(state.DEFAULT_COLOR))
        color: tuple[float, float, float]
        for color in presets:
            shown: tuple[float, float, float] = state.linear_to_srgb(color)
            names.append("".join(f"{round(channel * 255):02X}" for channel in shown))
            shade: tuple[float, float, float] = colorsys.rgb_to_hls(*shown)
            # The same violet, only lighter or darker.
            self.assertAlmostEqual(shade[0], base[0], places=2)
            self.assertAlmostEqual(shade[2], base[2], places=2)
            lights.append(shade[1])
        self.assertEqual(names, ["320B37", "511259", "70197C", "9D23AE", "C640D8", "DC88E7"])
        self.assertEqual(lights, sorted(lights))
        self.assertEqual(len(set(names)), 6)

    def test_settings_saved_before_white_was_the_default_open_in_white_once(self) -> None:
        state: ModuleType = self.state
        old: str = json.dumps({"theme": "light", "units": "mm"})
        new: str = json.dumps({"theme": "dark", "revision": 2})
        with (
            patch.object(state.Path, "is_file", return_value=True),
            patch.object(state.Path, "read_text", side_effect=[old, new]),
        ):
            state.load_preferences()
            # Everything else in the old file still counts.
            self.assertEqual((self.app.theme, self.app.units), ("white", "mm"))
            state.load_preferences()
            self.assertEqual(self.app.theme, "dark")
        write: MagicMock
        with (
            patch.object(state.Path, "mkdir"),
            patch.object(state.Path, "write_text") as write,
            patch.object(state.Path, "replace"),
            patch.object(state.Path, "unlink"),
        ):
            state.save_preferences()
        saved: dict[str, object] = json.loads(write.call_args.args[0])
        self.assertEqual((saved["revision"], saved["theme"]), (2, "dark"))


class PanelTests(PanelCase):
    def inside(self, found: dict[str, Widget], width: float, height: float) -> None:
        """Every widget lies within the panel, and so does everything the last draw put on the screen."""
        widget: Widget
        left: float
        bottom: float
        wide: float
        high: float
        for widget in found.values():
            left, bottom, wide, high = widget.bounds
            self.assertTrue(wide > 0.0 and high > 0.0, widget)
            self.assertTrue(left >= 4.5 and left + wide <= 5.5 + width, (width, height, widget))
            self.assertTrue(bottom >= 4.5 and bottom + high <= 5.5 + height, (width, height, widget))
        # What scrolls may run past the top and bottom of its area, where it is cut off; nothing runs past the sides.
        clipped: bool
        box: tuple[float, float, float, float, bool]
        for box in self.rects:
            left, bottom, wide, high, clipped = box
            self.assertTrue(left >= 4.5 and left + wide <= 5.5 + width, (width, height, box))
            self.assertTrue(clipped or (bottom >= 4.5 and bottom + high <= 5.5 + height), (width, height, box))
        word: tuple[str, float, float, float, bool]
        for word in self.words:
            self.assertTrue(word[1] >= 4.5 and word[1] + word[3] <= 5.5 + width, (width, height, word))
            self.assertTrue(word[4] or 5.0 <= word[2] <= 5.0 + height, (width, height, word))
        mark: tuple[str, float, float, float, bool]
        for mark in self.shapes:
            self.assertTrue(mark[1] >= 4.5 and mark[1] + mark[3] <= 5.5 + width, (width, height, mark))
            self.assertTrue(mark[4] or (mark[2] >= 4.5 and mark[2] + mark[3] <= 5.5 + height), (width, height, mark))

    def test_the_first_choice_offers_the_three_assistants(self) -> None:
        found: dict[str, Widget] = self.draw()
        self.assertEqual(sorted(found), ["chat_pick_antigravity", "chat_pick_claude", "chat_pick_codex"])
        key: str
        for key in NAMES:
            self.assertEqual(
                (found["chat_pick_" + key].action, found["chat_pick_" + key].payload), ("agent", ("provider", key))
            )
        drawn: list[str] = self.texts()
        label: str
        for label in ("Agent", "Choose your assistant", "Claude Code", "Codex", "Antigravity"):
            self.assertIn(label, drawn)
        self.assertEqual(self.icons.count("terminal"), 3)
        # They come in the order of the list, top to bottom.
        tops: list[float] = [found["chat_pick_" + key].bounds[1] for key in ("claude", "codex", "antigravity")]
        self.assertEqual(tops, sorted(tops, reverse=True))
        self.assertEqual(self.panel.menu("model"), [])
        # The mark draws itself when the choice first shows.
        self.assertTrue(self.stage.moving)

    def test_the_welcome_has_no_example_prompts(self) -> None:
        self.stage.key = "codex"
        found: dict[str, Widget] = self.draw()
        self.assertEqual(
            sorted(found),
            ["chat_history", "chat_input", "chat_menu_attach", "chat_menu_mode", "chat_menu_model", "chat_new"],
        )
        # At the panel's usual width the mode goes by its first word, so that the model keeps its name.
        self.assertEqual(
            sorted(set(self.texts())),
            sorted(["Agent", "What are we working on?", self.chat.PLACEHOLDER, "Ask", "Astra 2"]),
        )
        self.assertEqual(found["chat_input"].kind, "chat")
        self.assertEqual((found["chat_new"].action, found["chat_new"].payload), ("agent", ("new",)))
        self.assertEqual((found["chat_history"].action, found["chat_history"].payload), ("agent", ("history",)))
        name: str
        for name in ("attach", "mode", "model"):
            self.assertEqual(
                (found["chat_menu_" + name].action, found["chat_menu_" + name].payload), ("chat", ("menu", name))
            )
        self.assertFalse(hasattr(self.chat, "EXAMPLES"))

    def test_the_welcome_says_what_to_do_first(self) -> None:
        self.stage.key = "codex"
        account: Callable[..., Account] = self.part("agent.provider").Account
        self.actor().account = account(signed_in=False)
        found: dict[str, Widget] = self.draw()
        self.assertIn("Sign in to ChatGPT to start.", self.texts())
        payloads: list[object] = [found[key].payload for key in self.keys(found, "chat_note_")]
        self.assertEqual(payloads, [("sign_in",), ("provider", "claude"), ("provider", "antigravity")])
        self.assertTrue(all(found[key].action == "agent" for key in self.keys(found, "chat_note_")))
        # While the browser is open there is nothing to press.
        self.actor().signing_in = True
        found = self.draw()
        self.assertEqual(self.keys(found, "chat_note_"), [])
        self.assertIn("Signing in…", self.texts())
        # A program that is not on this computer can be located, or another assistant used.
        self.actor().signing_in = False
        self.actor().missing_cli = True
        found = self.draw()
        payloads = [found[key].payload for key in self.keys(found, "chat_note_")]
        self.assertEqual(payloads, [("locate",), ("provider", "claude"), ("provider", "antigravity")])
        self.assertIn("Locate Codex…", self.texts())

    def test_a_reply_at_work_shows_its_steps_and_its_question(self) -> None:
        ask: Approval = self.talk()
        found: dict[str, Widget] = self.draw()
        self.assertEqual(len(self.keys(found, "chat_step_")), 3)
        drawn: list[str] = self.texts()
        label: str
        for label in ("Draw a roof", "Working", "3 steps", "scene_info", "draw_stroke", "Rhino · run_python_script"):
            self.assertIn(label, drawn)
        for label in ("Allow execute_python?", "Read twelve pipes", "Show all 13 lines", "Allow once", "Deny"):
            self.assertIn(label, drawn)
        # Eight lines of what it would run show until the rest is asked for.
        self.assertIn("line_6 = api.object_info('Pipe 6')", drawn)
        self.assertNotIn("line_7 = api.object_info('Pipe 7')", drawn)
        answers: list[object] = [found[f"chat_ask_{ask.id}_{index}"].payload for index in range(3)]
        self.assertEqual(
            answers, [("answer", "ask-1", "allow"), ("answer", "ask-1", "always"), ("answer", "ask-1", "deny")]
        )
        more: Widget = found[f"chat_ask_more_{ask.id}"]
        self.assertEqual((more.action, more.payload), ("chat", ("ask", ask.id)))
        # Send has become stop; a new chat and attaching wait for the reply to end.
        self.assertEqual((found["chat_send"].action, found["chat_send"].payload), ("agent", ("stop",)))
        self.assertEqual((found["chat_new"].action, found["chat_menu_attach"].action), ("", ""))
        self.assertIn("stop", self.icons)
        self.assertEqual(found[f"chat_step_{ask.id - 1}"].tooltip, "Rhino is not running")
        self.panel.show_ask(ask.id)
        found = self.draw()
        drawn = self.texts()
        self.assertIn("line_11 = api.object_info('Pipe 11')", drawn)
        self.assertIn("Show less", drawn)
        self.inside(found, 270.0, 900.0)

    def test_a_finished_reply_folds_its_steps_and_can_be_copied_and_rated(self) -> None:
        ask: Approval = self.talk()
        self.draw()
        self.finish(ask)
        found: dict[str, Widget] = self.draw()
        drawn: list[str] = self.texts()
        self.assertEqual(self.keys(found, "chat_step_"), [])
        self.assertEqual(self.keys(found, f"chat_ask_{ask.id}_"), [])
        label: str
        for label in ("3 steps", "Allowed for this chat", "two pipes", "What changed", "scripting guide", "•", "2."):
            self.assertIn(label, drawn)
        self.assertIn("Rhino MCP could not start.", drawn)
        self.assertNotIn("Working", drawn)
        self.assertNotIn("chat_send", found)
        fold: Widget = found[self.keys(found, "chat_fold_")[0]]
        folding: tuple[object, ...] = cast("tuple[object, ...]", fold.payload)
        self.assertEqual((fold.action, folding[0], folding[2]), ("chat", "fold", True))
        link: Widget = found[self.keys(found, "chat_link_")[0]]
        self.assertEqual((link.action, link.payload), ("chat", ("link", "https://example.com/guide")))
        # Copy takes the reply as it was written; the user's own message can be copied too.
        self.assertEqual(found["chat_copy_a1"].payload, ("copy", "a1", REPLY))
        self.assertEqual(found["chat_copy_u1"].payload, ("copy", "u1", "Draw a roof"))
        self.assertEqual(found["chat_rate_up_a1"].payload, ("rate", "a1", "up"))
        self.assertEqual(found["chat_rate_down_a1"].payload, ("rate", "a1", "down"))
        self.assertEqual((found["chat_new"].action, found["chat_menu_attach"].action), ("agent", "chat"))
        self.inside(found, 270.0, 900.0)
        # Opened again, the steps show; a rating thanks, and the same rating again takes it back.
        self.panel.fold(str(folding[1]), True)
        found = self.draw()
        self.assertEqual(len(self.keys(found, "chat_step_")), 3)
        self.panel.rate("a1", "up")
        self.draw()
        self.assertIn("Thanks", self.texts())
        self.panel.rate("a1", "up")
        self.draw()
        self.assertNotIn("Thanks", self.texts())
        # One tick says the question was allowed; a second stands in for the copy icon just after copying.
        self.assertEqual((self.icons.count("check"), self.icons.count("copy")), (1, 2))
        self.panel.copied("a1")
        self.draw()
        self.assertEqual((self.icons.count("check"), self.icons.count("copy")), (2, 1))

    def test_what_went_with_a_message_shows_over_it(self) -> None:
        self.stage.key = "codex"
        talk: Transcript = self.actor().transcript
        talk.add_user("")
        chip: Callable[..., Chip] = self.part("agent.conversation").Chip
        small: str = self.part("agent.attachments").thumb_text(2, 2, bytes(16))
        self.stage.conversation().sent[1] = (chip("shot.png", small), chip("a-long-file-name-for-notes.txt"))
        talk.add_text("That is the front view.", streaming=False)
        found: dict[str, Widget] = self.draw()
        self.assertEqual(
            [found[key].tooltip for key in self.keys(found, "chat_sent_")],
            ["shot.png", "a-long-file-name-for-notes.txt"],
        )
        # The picture is drawn from its small copy, once.
        self.gpu.types.GPUTexture.assert_called_once()
        self.assertEqual(self.gpu.types.GPUTexture.call_args.args[0], (2, 2))
        self.draw()
        self.gpu.types.GPUTexture.assert_called_once()
        self.inside(found, 270.0, 900.0)

    def test_a_long_chat_scrolls_and_follows_new_text_only_near_its_end(self) -> None:
        ask: Approval = self.talk()
        self.finish(ask)
        found: dict[str, Widget] = self.draw(height=300.0)
        self.assertGreater(self.panel.limit, 150.0)
        self.assertEqual(self.panel.offset, 0.0)
        area: tuple[float, float, float, float] = self.panel.bounds
        key: str
        for key in self.keys(found, "chat_copy_") + self.keys(found, "chat_link_") + self.keys(found, "chat_rate_"):
            low: float = found[key].bounds[1]
            self.assertTrue(area[1] - 0.01 <= low and low + found[key].bounds[3] <= area[1] + area[3] + 0.01, key)
        # At the end, the newest things show; scrolled up, the user's message does instead.
        self.assertIn("chat_rate_up_a1", found)
        self.panel.scroll(10_000.0)
        self.assertEqual(self.panel.offset, self.panel.limit)
        found = self.draw(height=300.0)
        self.assertNotIn("chat_rate_up_a1", found)
        self.assertIn("Draw a roof", self.texts())
        self.panel.scroll(-10_000.0)
        self.assertEqual(self.panel.offset, 0.0)
        # Far from the end the view stays on what the user is reading when more arrives.
        self.panel.scroll(120.0)
        self.draw(height=300.0)
        self.actor().transcript.add_notice("One more line.")
        self.draw(height=300.0)
        self.assertGreater(self.panel.offset, 120.0)
        # Near the end it follows.
        self.panel.offset = 30.0
        self.actor().transcript.add_notice("And another.")
        self.draw(height=300.0)
        self.assertEqual(self.panel.offset, 0.0)

    def test_the_message_box_grows_sends_and_places_the_caret(self) -> None:
        self.stage.key = "codex"
        edit_type: Callable[..., Edit] = self.part("ui.widgets").Edit
        found: dict[str, Widget] = self.draw()
        self.assertNotIn("chat_send", found)
        empty: float = self.panel.bounds[1]
        self.panel.draft = "hello"
        found = self.draw()
        self.assertEqual((found["chat_send"].action, found["chat_send"].payload), ("chat", ("send",)))
        self.assertEqual(self.panel.bounds[1], empty)
        self.assertIn("hello", self.texts())
        self.assertNotIn(self.chat.PLACEHOLDER, self.texts())
        # Each assistant keeps its own unsent message.
        self.stage.key = "claude"
        self.assertEqual(self.panel.draft, "")
        self.stage.key = "codex"
        self.assertEqual(self.panel.take_draft(), "hello")
        self.assertEqual(self.panel.draft, "")
        # The box grows with its text up to eight lines, then keeps the caret's line in view.
        five: str = "\n".join(f"line {number}" for number in range(5))
        many: str = "\n".join(f"line {number}" for number in range(30))
        self.draw(edit=edit_type(found["chat_input"], five, 0, selected=False))
        grown: float = self.panel.bounds[1]
        self.assertAlmostEqual(grown - empty, 5 * self.chat.INPUT_LINE - self.chat.INPUT_MIN)
        self.draw(edit=edit_type(found["chat_input"], many, len(many), selected=False))
        self.assertAlmostEqual(self.panel.bounds[1] - empty, 8 * self.chat.INPUT_LINE - self.chat.INPUT_MIN)
        self.assertIn("line 29", self.texts())
        self.assertNotIn("line 0", self.texts())
        self.draw(edit=edit_type(found["chat_input"], many, 0, selected=False))
        self.assertIn("line 0", self.texts())
        # A click puts the caret at the nearest place; the arrows move it between lines.
        text: str = "abc\ndef"
        self.draw(edit=edit_type(found["chat_input"], text, 0, selected=False))
        box: object = getattr(self.panel, "_input")
        left: float = getattr(box, "x")
        top: float = getattr(box, "top")
        line: float = self.chat.INPUT_LINE
        self.assertEqual(self.panel.caret_at(text, left + 13.0, top - line - 5.0), 6)
        self.assertEqual(self.panel.caret_at(text, left - 40.0, top - 2.0), 0)
        self.assertEqual(self.panel.caret_at(text, left + 400.0, top - 2.0), 3)
        self.assertEqual(self.panel.caret_at(text, left + 400.0, top - 900.0), 7)
        self.assertEqual(self.panel.caret_at("", left, top), 0)
        self.assertEqual(self.panel.caret_moved(text, 6, -1), 2)
        self.assertEqual(self.panel.caret_moved(text, 2, -1), 0)
        self.assertEqual(self.panel.caret_moved(text, 2, 1), 6)
        self.assertEqual(self.panel.caret_moved(text, 6, 1), 7)

    def test_attachments_wait_in_the_message_box_and_can_be_removed(self) -> None:
        self.stage.key = "codex"
        attachments: ModuleType = self.part("agent.attachments")
        small: str = attachments.thumb_text(2, 2, bytes(16))
        self.actor().attachments = [
            attachments.image("shot.png", b"png", "image/png", "C:/Pictures/shot.png", small),
            attachments.text("Scene summary", "{}"),
        ]
        empty: float = 0.0
        found: dict[str, Widget] = self.draw()
        self.assertEqual([found[f"chat_detach_{index}"].payload for index in range(2)], [("detach", 0), ("detach", 1)])
        self.assertEqual(found["chat_attachment_0"].tooltip, "Image · C:/Pictures/shot.png")
        self.assertEqual(found["chat_attachment_1"].tooltip, "Text · Scene summary")
        # Attachments can go on their own, and they make the box taller.
        self.assertEqual(found["chat_send"].payload, ("send",))
        with_files: float = self.panel.bounds[1]
        self.actor().attachments = []
        self.draw()
        empty = self.panel.bounds[1]
        self.assertGreater(with_files, empty + 40.0)
        self.inside(found, 270.0, 900.0)

    def test_send_is_stop_while_the_agent_works(self) -> None:
        self.stage.key = "codex"
        self.actor().transcript.add_user("Draw a roof")
        self.panel.draft = "and a chimney"
        status: Status
        for status in ("starting", "working", "waiting"):
            self.actor().status = status
            found: dict[str, Widget] = self.draw()
            self.assertEqual((found["chat_send"].action, found["chat_send"].payload), ("agent", ("stop",)), status)
        # The reply is already there, with what the agent is doing.
        self.actor().status = "starting"
        self.draw()
        self.assertIn("Starting", self.texts())
        self.actor().status = "working"
        self.actor().transcript.thinking = True
        self.draw()
        self.assertIn("Thinking", self.texts())
        # Once asked to stop, it cannot be asked again.
        self.actor().status = "stopping"
        found = self.draw()
        self.assertNotIn("chat_send", found)
        self.assertIn("Stopping", self.texts())

    def test_menus(self) -> None:
        self.stage.key = "codex"

        def brief(rows: list[MenuRow]) -> list[tuple[str, object, bool]]:
            found: list[tuple[str, object, bool]] = []
            row: MenuRow
            for row in rows:
                if row.kind == "item":
                    found.append((row.label, row.payload, row.checked))
            return found

        self.assertEqual(
            brief(self.panel.menu("mode")),
            [("Ask before edits", ("mode", "default"), True), ("Edit workspace files", ("mode", "acceptEdits"), False)],
        )
        self.stage.choices[("codex", "mode")] = "acceptEdits"
        self.assertEqual([row.checked for row in self.panel.menu("mode")], [False, True])
        attach: list[MenuRow] = self.panel.menu("attach")
        self.assertEqual(
            brief(attach),
            [
                ("Upload from computer…", ("upload",), False),
                ("Viewport screenshot", ("context", "viewport"), False),
                ("Selected objects", ("context", "selection"), False),
                ("Scene summary", ("context", "scene"), False),
            ],
        )
        self.assertTrue(all(row.action == "agent" and row.icon for row in attach))
        # Only Claude Code has web tools to switch on and off.
        self.stage.key = "claude"
        self.assertEqual(brief(self.panel.menu("attach"))[-1], ("Browse the web", ("web", True), False))
        self.app.agent_web = True
        self.assertEqual(brief(self.panel.menu("attach"))[-1], ("Browse the web", ("web", False), True))
        self.stage.key = "codex"
        rows: list[MenuRow] = self.panel.menu("model")
        self.assertEqual(
            [(row.kind, row.label) for row in rows if row.kind != "item"],
            [
                ("heading", "Model"),
                ("separator", ""),
                ("heading", "Effort"),
                ("separator", ""),
                ("heading", "Assistant"),
                ("separator", ""),
            ],
        )
        self.assertEqual(
            brief(rows),
            [
                ("Default", ("model", "default"), True),
                ("Astra 2", ("model", "astra-2"), False),
                ("Comet", ("model", "comet"), False),
                ("Default", ("effort", ""), True),
                ("Low", ("effort", "low"), False),
                ("Medium", ("effort", "medium"), False),
                ("High", ("effort", "high"), False),
                ("Claude Code", ("provider", "claude"), False),
                ("Codex", ("provider", "codex"), True),
                ("Antigravity", ("provider", "antigravity"), False),
                ("ada@example.com", None, False),
                ("Sign out", ("sign_out",), False),
                ("Locate Codex…", ("locate",), False),
                ("House", None, False),
                ("Rhino MCP: not installed", ("rhino",), False),
            ],
        )
        named: dict[str, MenuRow] = {}
        row: MenuRow
        for row in rows:
            named.setdefault(row.label, row)
        self.assertEqual((named["Codex"].detail, named["Astra 2"].detail), ("Version 3.2.1", "Most capable"))
        self.assertEqual((named["ada@example.com"].detail, named["ada@example.com"].enabled), ("Pro", False))
        self.assertEqual(
            (named["House"].detail, named["House"].enabled, named["House"].tooltip),
            ("Working folder", False, "C:/Drawings/House"),
        )
        self.assertTrue(all(item.enabled for item in rows if item.label not in ("ada@example.com", "House")))
        # A model without effort levels has no Effort section; the chosen ones are ticked.
        self.stage.choices[("codex", "model")] = "comet"
        self.assertNotIn("Effort", [item.label for item in self.panel.menu("model")])
        self.stage.choices[("codex", "model")] = "astra-2"
        self.stage.choices[("codex", "effort")] = "high"
        self.assertEqual(
            [item.label for item in self.panel.menu("model") if item.checked], ["Astra 2", "High", "Codex"]
        )
        # While the agent works, the model, the effort, and the other assistants wait.
        self.actor().status = "working"
        busy: list[str] = [item.label for item in self.panel.menu("model") if item.kind == "item" and not item.enabled]
        self.assertEqual(
            busy,
            [
                "Default",
                "Astra 2",
                "Comet",
                "Default",
                "Low",
                "Medium",
                "High",
                "Claude Code",
                "Antigravity",
                "ada@example.com",
                "House",
            ],
        )
        self.actor().status = "idle"
        self.stage.rhino = "connected"
        self.assertEqual(self.panel.menu("model")[-1].label, "Rhino MCP: connected")
        # Signed out, the menu offers the sign-in; with no program there is nothing to sign in to.
        account: Callable[..., Account] = self.part("agent.provider").Account
        self.actor().account = account(signed_in=False)
        labels: list[str] = [item.label for item in self.panel.menu("model")]
        self.assertTrue("Sign in to ChatGPT" in labels and "Sign out" not in labels, labels)
        self.actor().signing_in = True
        waiting: MenuRow = next(item for item in self.panel.menu("model") if item.label == "Signing in…")
        self.assertFalse(waiting.enabled)
        self.actor().missing_cli = True
        labels = [item.label for item in self.panel.menu("model")]
        self.assertTrue("Signing in…" not in labels and "Locate Codex…" in labels, labels)

    def test_the_bar_names_the_mode_and_model_and_makes_room_when_narrow(self) -> None:
        self.stage.key = "codex"
        self.stage.choices[("codex", "mode")] = "acceptEdits"
        self.stage.choices[("codex", "model")] = "comet"
        # A wide panel has room for both names.
        found: dict[str, Widget] = self.draw(width=420.0)
        self.assertTrue("Edit workspace files" in self.texts() and "Comet" in self.texts(), self.texts())
        self.assertEqual(
            (found["chat_menu_mode"].tooltip, found["chat_menu_model"].tooltip),
            ("How the agent asks before acting", "Model"),
        )
        # The open menu's button shows it: its arrow turns.
        self.assertNotIn("chevron_up", self.icons)
        self.panel.opened = "model"
        self.draw(width=420.0)
        self.assertEqual(self.icons.count("chevron_up"), 1)
        self.panel.opened = ""
        # At the panel's usual width the mode goes by its first word, and says the rest when pointed at.
        found = self.draw()
        self.assertTrue("Edit" in self.texts() and "Comet" in self.texts(), self.texts())
        self.assertNotIn("Edit workspace files", self.texts())
        self.assertEqual(found["chat_menu_mode"].tooltip, "Edit workspace files: how the agent asks before acting")
        self.assertEqual(found["chat_menu_model"].tooltip, "Model")
        mode: tuple[float, float, float, float] = found["chat_menu_mode"].bounds
        model: tuple[float, float, float, float] = found["chat_menu_model"].bounds
        self.assertLessEqual(mode[0] + mode[2], model[0])
        # A model with a long name ends in dots before it reaches send, and says its name when pointed at.
        model_type: Callable[..., ModelChoice] = self.part("agent.provider").ModelChoice
        self.actor().models.append(model_type("long", "A model with a very long name", "", ()))
        self.stage.choices[("codex", "model")] = "long"
        self.panel.draft = "hello"
        found = self.draw()
        model = found["chat_menu_model"].bounds
        self.assertLessEqual(model[0] + model[2], found["chat_send"].bounds[0])
        self.assertEqual(found["chat_menu_model"].tooltip, "Model: A model with a very long name")
        self.assertTrue(any(text.startswith("A model") and text.endswith("...") for text in self.texts()), self.texts())
        self.assertIn("Edit", self.texts())
        self.stage.choices[("codex", "model")] = "comet"
        # Below 240 wide the mode button gives way; below 180 the arrows do too.
        found = self.draw(width=230.0)
        self.assertTrue("chat_menu_mode" not in found and "chat_menu_model" in found, sorted(found))
        self.assertIn("chevron_down", self.icons)
        found = self.draw(width=170.0)
        self.assertIn("chat_menu_model", found)
        self.assertNotIn("chevron_down", self.icons)
        self.inside(found, 170.0, 900.0)

    def test_a_short_panel_keeps_the_message_box_under_the_header(self) -> None:
        self.stage.key = "codex"
        attachments: ModuleType = self.part("agent.attachments")
        edit_type: Callable[..., Edit] = self.part("ui.widgets").Edit
        self.actor().attachments = [
            attachments.image("shot.png", b"png", "image/png", thumb=attachments.thumb_text(2, 2, bytes(16))),
            attachments.text("Scene summary", "{}"),
            attachments.text("Selected objects", "{}"),
            attachments.text("Another long attachment name", "{}"),
        ]
        many: str = "\n".join(f"line {number}" for number in range(30))
        # Smaller than the header over an empty box, nothing is drawn.
        self.assertEqual(self.draw(height=150.0), {})
        height: float
        for height in (160.0, 200.0, 260.0, 340.0):
            found: dict[str, Widget] = self.draw(height=height)
            box: Widget = found["chat_input"]
            edit: Edit = edit_type(box, many, len(many), selected=False)
            found = self.draw(height=height, edit=edit)
            box = found["chat_input"]
            # The header keeps its strip, and the line with the caret still shows.
            self.assertLessEqual(box.bounds[1] + box.bounds[3], 5.0 + height - self.chat.HEADER, height)
            self.assertIn("line 29", self.texts())
            self.assertIn("chat_new", found)
            self.inside(found, 270.0, height)
        # The shortest panel shows the text alone; a taller one shows what is attached as well.
        self.assertEqual(self.keys(self.draw(height=160.0), "chat_detach_"), [])
        self.assertEqual(len(self.keys(self.draw(height=340.0), "chat_detach_")), 4)

    def test_history_lists_kept_chats_and_opens_one_when_idle(self) -> None:
        self.stage.key = "codex"
        listed: Callable[..., Listed] = self.part("agent.history").Listed
        now: int = int(time.time() * 1000)
        self.stage.history = True
        found: dict[str, Widget] = self.draw()
        self.assertEqual(self.keys(found, "chat_open_"), [])
        self.assertTrue(any(text.startswith("No earlier chats yet.") for text in self.texts()), self.texts())
        self.assertIn("History", self.texts())
        self.stage.kept = [listed("20261206-100000-aaaaaa", "Draw a roof", now, "codex")]
        number: int
        for number in range(1, 30):
            self.stage.kept.append(
                listed(f"20261101-100000-{number:06d}", f"Older chat {number}", now - number * 90_000_000, "claude")
            )
        found = self.draw()
        first: Widget = found["chat_open_20261206-100000-aaaaaa"]
        self.assertEqual(
            (first.action, first.payload, first.tooltip),
            ("agent", ("open", "20261206-100000-aaaaaa"), "Codex · Draw a roof"),
        )
        self.assertIn("Draw a roof", self.texts())
        # The list is longer than the panel: it scrolls down from its top.
        shown: int = len(self.keys(found, "chat_open_"))
        self.assertTrue(5 < shown < 30, shown)
        self.panel.scroll(-10_000.0)
        found = self.draw()
        self.assertIn("chat_open_20261101-100000-000029", found)
        self.assertNotIn("chat_open_20261206-100000-aaaaaa", found)
        self.panel.scroll(10_000.0)
        self.inside(found, 270.0, 900.0)
        # While the agent works a chat cannot be opened.
        self.actor().transcript.add_user("Draw a roof")
        self.actor().status = "working"
        found = self.draw()
        first = found["chat_open_20261206-100000-aaaaaa"]
        self.assertEqual((first.action, first.payload), ("", None))

    def test_another_chat_starts_at_its_end_with_nothing_opened_or_rated(self) -> None:
        ask: Approval = self.talk()
        self.finish(ask)
        self.draw(height=300.0)
        self.panel.scroll(100.0)
        self.draw(height=300.0)
        self.assertEqual(self.panel.offset, 100.0)
        self.panel.rate("a1", "down")
        self.panel.fold("s2", True)
        self.draw(height=300.0)
        # The opened steps push down what is below them; what the user was reading stays where it was.
        self.assertEqual(self.panel.offset, 100.0 + 3 * (self.chat.STEP_LINE + 6))
        self.assertEqual(
            (getattr(self.panel, "_feedback"), getattr(self.panel, "_folds")), ({"a1": "down"}, {"s2": True})
        )
        # A new chat with the same assistant: another conversation object.
        fresh: Transcript = self.part("agent.transcript").Transcript()
        fresh.add_user("Something else")
        fresh.add_text("Sure.", streaming=False)
        self.actor().transcript = fresh
        self.stage.talks["codex"] = self.part("agent.conversation").Conversation(fresh)
        found: dict[str, Widget] = self.draw(height=300.0)
        self.assertEqual(self.panel.offset, 0.0)
        self.assertEqual((getattr(self.panel, "_feedback"), getattr(self.panel, "_folds")), ({}, {}))
        self.assertIn("chat_rate_up_a1", found)

    def test_every_view_draws_in_every_look_at_any_size(self) -> None:
        account: Callable[..., Account] = self.part("agent.provider").Account
        listed: Callable[..., Listed] = self.part("agent.history").Listed
        attachments: ModuleType = self.part("agent.attachments")
        sizes: tuple[tuple[float, float], ...] = (
            (100.0, 90.0),
            (150.0, 160.0),
            (170.0, 220.0),
            (230.0, 320.0),
            (270.0, 560.0),
            (420.0, 900.0),
        )
        ask: Approval = self.talk()
        self.stage.key = ""
        theme: str
        for theme in THEMES:
            self.app.theme = theme
            size: tuple[float, float]
            for size in sizes:
                # The first choice.
                self.stage.key = ""
                self.inside(self.draw(size[0], size[1], hover=(size[0] / 2, size[1] / 2)), size[0], size[1])
                # The welcome of an assistant that is signed out, then of one that is ready.
                self.stage.key = "antigravity"
                self.actor().account = account(signed_in=False)
                self.inside(self.draw(size[0], size[1], hover=(size[0] / 2, size[1] / 2)), size[0], size[1])
                self.actor().account = account("ada@example.com", "Pro", True)
                self.inside(self.draw(size[0], size[1]), size[0], size[1])
                # A chat at work, with things attached and a draft.
                self.stage.key = "codex"
                self.actor().attachments = [
                    attachments.image("shot.png", b"png", "image/png", thumb=attachments.thumb_text(2, 2, bytes(16))),
                    attachments.text("A very long name for a scene summary attachment", "{}"),
                ]
                self.panel.draft = "A draft that is long enough to wrap in a narrow panel, twice over."
                self.inside(self.draw(size[0], size[1], hover=(size[0] / 2, size[1] / 3)), size[0], size[1])
                self.actor().attachments = []
                self.panel.draft = ""
                # History over it.
                self.stage.history = True
                self.stage.kept = [listed("20261206-100000-aaaaaa", "Draw a roof " * 6, 5, "codex")]
                self.inside(self.draw(size[0], size[1], hover=(size[0] / 2, size[1] / 2)), size[0], size[1])
                self.stage.history = False
        # The same chat once its reply has ended, with everything opened.
        self.finish(ask)
        self.panel.show_ask(ask.id)
        for theme in THEMES:
            self.app.theme = theme
            for size in sizes:
                self.panel.fold("s2", True)
                self.inside(self.draw(size[0], size[1], hover=(size[0] / 2, size[1] / 2)), size[0], size[1])
        # Nothing was left clipping, and every picture's texture was made once.
        self.assertEqual(getattr(self.paint, "_CLIPS"), 0)
        self.assertEqual(self.gpu.types.GPUTexture.call_count, 1)


if __name__ == "__main__":
    unittest.main()
