"""The agent chat in the real window, with a stand-in for the assistants' programs.

The first choice between the assistants, the welcome, a message, a reply with its steps and a question, the
message box's menus, attachments, History, and the dark look. No assistant's program is started and no
account is used: a stand-in plays the assistant. Requires --enable-event-simulate.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, TypeAlias

from drawing_app import agent
from drawing_app.agent.attachments import Attachment
from drawing_app.agent.history import Listed
from drawing_app.agent.provider import Account, Choice, Decision, ModelChoice, Status, effort_choices
from drawing_app.agent.transcript import Approval, ApprovalStatus, ToolCall, Transcript
from drawing_app.core import controller
from drawing_app.core.blender import bpy
from drawing_app.core.state import AGENT_PROVIDERS, ROOT, get_state
from drawing_app.core.theme import DARK, WHITE, Color
from drawing_app.ui import layout, overlay
from drawing_app.ui.widgets import MenuRow

np: Any = import_module("numpy")

Value: TypeAlias = tuple[float, ...]
# A screen rectangle in window pixels: left, bottom, right, top.
Box: TypeAlias = tuple[int, int, int, int]
CHECKS: Path = ROOT / ".checks"
REPORT: dict[str, object] = {}
STEPS: list[Callable[[], None]] = []
INDEX: int = 0
MODES: tuple[Choice, ...] = (("default", "Ask before edits"), ("acceptEdits", "Edit workspace files"))
ANSWERED: dict[Decision, ApprovalStatus] = {"allow": "allowed", "always": "always", "deny": "denied"}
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


class StandIn:
    """Plays an assistant: it keeps what the panel asked of it, and says what the test tells it to."""

    def __init__(self) -> None:
        self.transcript: Transcript = Transcript()
        self.model: str = "astra-2"
        self.version: str = "stand-in 3.2.1"
        self.missing_cli: bool = False
        self.account: Account = Account("ada@example.com", "Pro", True)
        self.models: list[ModelChoice] = [
            ModelChoice("default", "Default (recommended)", "Astra 2 · most capable for everyday work", (), "astra-2"),
            ModelChoice("astra-2", "Astra 2", "Most capable", ("low", "medium", "high")),
            ModelChoice("comet", "Comet", "Fast and light", ()),
        ]
        self.signing_in: bool = False
        self.attachments: list[Attachment] = []
        self.servers: dict[str, str] = {}
        self.state: Status = "idle"
        self.identifier: str = ""
        # What the panel asked for.
        self.sent: list[str] = []
        self.answers: list[tuple[str, str]] = []
        self.chosen: dict[str, str] = {}
        self.resumed: list[str] = []
        self.stops: int = 0
        self.warmed: int = 0

    @property
    def status(self) -> Status:
        return self.state

    @property
    def conversation_id(self) -> str:
        return self.identifier

    @property
    def mode(self) -> str:
        return self.chosen.get("mode", "default")

    @property
    def modes(self) -> tuple[Choice, ...]:
        return MODES

    @property
    def effort(self) -> str:
        return ""

    def efforts(self, chosen: str) -> tuple[Choice, ...]:
        return effort_choices(self.models, chosen, self.model)

    def warm(self) -> None:
        self.warmed += 1

    def attach(self, attachment: Attachment) -> None:
        self.attachments.append(attachment)

    def detach(self, index: int) -> None:
        if 0 <= index < len(self.attachments):
            del self.attachments[index]

    def send(self, message: str) -> None:
        names: list[str] = []
        attachment: Attachment
        for attachment in self.attachments:
            names.append(attachment.name)
        self.transcript.add_user(message, names)
        self.attachments = []
        self.sent.append(message)
        self.identifier = self.identifier or "stand-in-conversation"
        self.state = "working"

    def relaunch(self) -> None:
        pass

    def interrupt(self) -> None:
        self.stops += 1
        self.transcript.finish_turn()
        self.state = "idle"

    def set_model(self, value: str) -> None:
        self.chosen["model"] = value

    def set_mode(self, mode: str) -> None:
        self.chosen["mode"] = mode

    def set_effort(self, level: str) -> None:
        self.chosen["effort"] = level

    def answer(self, request_id: str, decision: Decision) -> None:
        self.answers.append((request_id, decision))
        approval: Approval | None = self.transcript.approval(request_id)
        if approval is not None:
            approval.status = ANSWERED[decision]
        self.state = "working"

    def reset(self) -> None:
        self.transcript = Transcript()
        self.identifier = ""
        self.state = "idle"

    def resume(self, conversation: str) -> None:
        self.reset()
        self.identifier = conversation
        self.resumed.append(conversation)

    def close(self) -> None:
        self.state = "idle"

    def sign_in(self) -> None:
        self.signing_in = True

    def sign_out(self) -> None:
        self.account = Account(signed_in=False)

    def poll(self, budget: int = 400) -> bool:
        return False


ACTORS: dict[str, StandIn] = {}


def actor() -> StandIn:
    return ACTORS[agent.provider()]


def no_program(key: str) -> list[str] | None:
    """Stands in for finding an assistant's program: there is none, so nothing real can start."""
    return None


def window() -> Any:
    return bpy.context.window_manager.windows[0]


def event(kind: str, value: str = "PRESS", x: int = 0, y: int = 0, unicode: str = "") -> None:
    window().event_simulate(type=kind, value=value, x=x, y=y, unicode=unicode)


def widgets() -> dict[str, tuple[Any, overlay.Widget]]:
    found: dict[str, tuple[Any, overlay.Widget]] = {}
    area: Any
    for area in window().screen.areas:
        widget: overlay.Widget
        for widget in overlay._WIDGETS.get(int(area.as_pointer()), []):
            found[widget.key] = (area, widget)
    return found


def keys(prefix: str) -> list[str]:
    found: list[str] = []
    key: str
    for key in widgets():
        if key.startswith(prefix):
            found.append(key)
    return sorted(found)


def region_of(area: Any) -> Any:
    return next(item for item in area.regions if item.type == "WINDOW")


def scale() -> float:
    return max(1.0, float(bpy.context.preferences.system.ui_scale))


def place(key: str) -> tuple[int, int]:
    """The middle of a widget in window pixels."""
    area: Any
    widget: overlay.Widget
    area, widget = widgets()[key]
    region: Any = region_of(area)
    x: int = round(region.x + (widget.bounds[0] + widget.bounds[2] / 2) * scale())
    y: int = round(region.y + (widget.bounds[1] + widget.bounds[3] / 2) * scale())
    return x, y


def click(key: str) -> None:
    x: int
    y: int
    x, y = place(key)
    event("MOUSEMOVE", "NOTHING", x, y)
    event("LEFTMOUSE", "PRESS", x, y)
    event("LEFTMOUSE", "RELEASE", x, y)


def area_named(role: str) -> Any:
    area: Any
    for area in window().screen.areas:
        if layout.role(area) == role:
            return area
    raise AssertionError(f"No {role} area")


def chat_box() -> Box:
    """The chat's part of the right-hand panel in window pixels."""
    region: Any = region_of(area_named("layers"))
    top: float = overlay._chat_height(region.height / scale()) - 8
    return (region.x + 6, region.y + 6, region.x + region.width - 6, region.y + round(top * scale()))


def shot(name: str) -> Any:
    """A screenshot of the window as rows of RGBA from the bottom up; the chat's part is saved beside it."""
    path: Path = CHECKS / f"agent-chat-{name}.png"
    bpy.ops.screen.screenshot(filepath=str(path))
    picture: Any = bpy.data.images.load(str(path), check_existing=False)
    try:
        width: int = int(picture.size[0])
        height: int = int(picture.size[1])
        pixels: Any = np.empty(width * height * 4, dtype=np.float32)
        picture.pixels.foreach_get(pixels)
    finally:
        bpy.data.images.remove(picture)
    rows: Any = pixels.reshape(height, width, 4)
    region: Any = region_of(area_named("layers"))
    part: Any = rows[region.y : region.y + region.height, region.x : region.x + region.width]
    crop: Any = bpy.data.images.new("agent-chat-crop", int(part.shape[1]), int(part.shape[0]), alpha=True)
    try:
        crop.pixels.foreach_set(np.ascontiguousarray(part).reshape(-1))
        crop.filepath_raw = str(CHECKS / f"agent-chat-{name}-panel.png")
        crop.file_format = "PNG"
        crop.save()
    finally:
        bpy.data.images.remove(crop)
    return rows


def pixel(pixels: Any, x: int, y: int) -> Color:
    block: Any = np.median(pixels[y : y + 5, x : x + 5].reshape(-1, 4), axis=0)
    return (float(block[0]), float(block[1]), float(block[2]), float(block[3]))


def close(first: Color | Value, second: Color | Value, tolerance: float = 0.012) -> bool:
    return all(abs(first[index] - second[index]) <= tolerance for index in range(3))


def strangers(pixels: Any, bounds: Box) -> float:
    """Share of a rectangle's pixels that are neither a grey nor a violet."""
    part: Any = pixels[bounds[1] : bounds[3], bounds[0] : bounds[2], :3].reshape(-1, 3)
    red: Any = part[:, 0]
    green: Any = part[:, 1]
    blue: Any = part[:, 2]
    grey: Any = part.max(axis=1) - part.min(axis=1) < 0.09
    violet: Any = (green <= np.minimum(red, blue) + 0.012) & (blue >= red - 0.04)
    return float(1.0 - np.mean(grey | violet))


def share(pixels: Any, bounds: Box, color: Color, tolerance: float = 0.03) -> float:
    """Share of a rectangle's pixels that are a colour."""
    part: Any = pixels[bounds[1] : bounds[3], bounds[0] : bounds[2], :3].reshape(-1, 3)
    return float(np.mean(np.all(np.abs(part - np.array(color[:3], dtype=np.float32)) <= tolerance, axis=1)))


def rows() -> list[MenuRow]:
    assert overlay._POPUP is not None, "no menu is open"
    return overlay._POPUP.rows


def labels() -> list[str]:
    found: list[str] = []
    row: MenuRow
    for row in rows():
        if row.kind != "separator":
            found.append(row.label)
    return found


def choose(label: str) -> None:
    """Click a row of the open menu by its label."""
    index: int
    row: MenuRow
    for index, row in enumerate(rows()):
        if row.label == label and row.kind == "item":
            click(f"popup_{index}")
            return
    raise AssertionError(f"No row named {label}: {labels()}")


def setup() -> None:
    # Nothing has been started: the first choice comes before any assistant's program.
    assert get_state().theme == "white", get_state().theme
    assert agent.provider() == "", agent.provider()
    assert not agent._SESSIONS, list(agent._SESSIONS)
    setattr(agent, "_find", no_program)
    key: str
    for key in AGENT_PROVIDERS:
        ACTORS[key] = StandIn()
        agent._SESSIONS[key] = ACTORS[key]
    layout.redraw()


def chooser() -> None:
    assert keys("chat_pick_") == ["chat_pick_antigravity", "chat_pick_claude", "chat_pick_codex"], keys("chat_")
    # Nothing to type into, and no menus, before an assistant is chosen.
    assert "chat_input" not in widgets() and not keys("chat_menu_"), keys("chat_")
    pixels: Any = shot("chooser")
    bounds: Box = chat_box()
    assert close(pixel(pixels, bounds[0] + 2, bounds[1] + 2), WHITE.chat.page), pixel(pixels, bounds[0], bounds[1])
    REPORT["chooser_other_colours"] = round(strangers(pixels, bounds), 5)
    assert strangers(pixels, bounds) < 0.002
    REPORT["first_choice"] = True
    click("chat_pick_codex")


def hello() -> None:
    assert agent.provider() == "codex" and get_state().agent_provider == "codex"
    assert actor().warmed == 1, actor().warmed
    found: dict[str, tuple[Any, overlay.Widget]] = widgets()
    name: str
    for name in ("chat_input", "chat_menu_attach", "chat_menu_mode", "chat_menu_model", "chat_new", "chat_history"):
        assert name in found, (name, keys("chat_"))
    # The welcome has no example prompts, and there is nothing to send yet.
    assert not keys("chat_example") and not keys("chat_note") and "chat_send" not in found, keys("chat_")
    shot("hello")
    click("chat_input")


def typing() -> None:
    assert overlay._EDIT is not None and overlay._EDIT.widget.key == "chat_input"
    character: str
    for character in "roof":
        event(character.upper(), "PRESS", unicode=character)
        event(character.upper(), "RELEASE")


def typed() -> None:
    assert overlay._EDIT is not None and overlay._EDIT.text == "roof", overlay._EDIT
    send: overlay.Widget = widgets()["chat_send"][1]
    assert send.action == "chat" and send.payload == ("send",), send
    pixels: Any = shot("typed")
    # The message box has a violet ring while it is typed in, and the send button has filled with violet.
    assert share(pixels, chat_box(), WHITE.chat.accent) > 0.002, share(pixels, chat_box(), WHITE.chat.accent)
    event("RET")
    event("RET", "RELEASE")


def working() -> None:
    assert actor().sent == ["roof"], actor().sent
    assert overlay._EDIT is not None and overlay._EDIT.text == "" and overlay._CHAT.draft == ""
    # The reply is there at once, thinking; send has become stop, and a new chat has to wait.
    found: dict[str, tuple[Any, overlay.Widget]] = widgets()
    assert found["chat_send"][1].payload == ("stop",), found["chat_send"][1]
    assert found["chat_new"][1].action == "", found["chat_new"][1]
    assert found["chat_menu_attach"][1].action == "", found["chat_menu_attach"][1]
    talk: Transcript = actor().transcript
    first: ToolCall = talk.tool("t1", "mcp__blender__scene_info")
    first.status = "done"
    second: ToolCall = talk.tool("t2", "mcp__blender__draw_stroke")
    second.input = {"kind": "pipe", "points": [[0, 0, 0], [1, 0, 1]]}
    third: ToolCall = talk.tool("t3", "mcp__rhino__run_python_script")
    third.status = "error"
    third.result = "Rhino is not running"
    layout.redraw()


def steps_running() -> None:
    # While the agent works its steps are open: one row each, the running one last but one.
    assert len(keys("chat_step_")) == 3, keys("chat_")
    assert len(keys("chat_fold_")) == 1, keys("chat_")
    shot("working")
    # Typing while the agent works stays in the box: Enter does not send it.
    event("A", "PRESS", unicode="a")
    event("RET")


def waits() -> None:
    assert actor().sent == ["roof"] and overlay._CHAT.draft == "a", (actor().sent, overlay._CHAT.draft)
    event("BACK_SPACE")
    talk: Transcript = actor().transcript
    code: str = "\n".join(f"line_{number} = api.object_info('Pipe {number}')" for number in range(12))
    talk.add_approval("ask-1", "mcp__blender__execute_python", {"code": code}, "Read twelve pipes")
    actor().state = "waiting"
    layout.redraw()


def asking() -> None:
    asks: list[str] = keys("chat_ask_")
    assert len(asks) == 4, asks
    shot("asking")
    more: str = keys("chat_ask_more_")[0]
    click(more)


def asking_whole() -> None:
    # All twelve lines of the code show now.
    assert len(overlay._CHAT._asks) == 1
    shot("asking-whole")
    buttons: list[str] = [key for key in keys("chat_ask_") if not key.startswith("chat_ask_more_")]
    assert len(buttons) == 3, buttons
    click(buttons[1])


def answered() -> None:
    assert actor().answers == [("ask-1", "always")], actor().answers
    assert not [key for key in keys("chat_ask_") if not key.startswith("chat_ask_more_")], keys("chat_ask_")
    talk: Transcript = actor().transcript
    talk.tool("t2", "").status = "done"
    talk.add_text(REPLY, streaming=False)
    talk.add_notice("Rhino MCP could not start.", error=True)
    actor().state = "idle"
    layout.redraw()


def replied() -> None:
    found: dict[str, tuple[Any, overlay.Widget]] = widgets()
    # The reply ended: its steps fold away, and copy, the ratings, and the link are there.
    assert not keys("chat_step_"), keys("chat_step_")
    assert len(keys("chat_fold_")) == 1 and len(keys("chat_link_")) == 1, keys("chat_")
    assert len(keys("chat_rate_up_")) == 1 and len(keys("chat_rate_down_")) == 1, keys("chat_rate_")
    assert len(keys("chat_copy_")) == 2, keys("chat_copy_")
    assert found["chat_new"][1].action == "agent", found["chat_new"][1]
    link: overlay.Widget = found[keys("chat_link_")[0]][1]
    assert link.payload == ("link", "https://example.com/guide"), link
    pixels: Any = shot("replied")
    REPORT["reply_other_colours"] = round(strangers(pixels, chat_box()), 5)
    assert strangers(pixels, chat_box()) < 0.002
    click(keys("chat_fold_")[0])


def unfolded() -> None:
    assert len(keys("chat_step_")) == 3, keys("chat_step_")
    click(keys("chat_rate_up_")[0])


def rated() -> None:
    assert list(overlay._CHAT._feedback.values()) == ["up"], overlay._CHAT._feedback
    shot("rated")
    reply: str = next(key for key in keys("chat_copy_") if key.startswith("chat_copy_a"))
    click(reply)


def copied() -> None:
    assert str(bpy.context.window_manager.clipboard) == REPLY
    REPORT["conversation"] = True
    click("chat_menu_model")


def model_menu() -> None:
    assert overlay._POPUP is not None and overlay._POPUP.key == "chat_menu_model"
    names: list[str] = labels()
    assert names[:4] == ["Model", "Default (recommended)", "Astra 2", "Comet"], names
    start: int = names.index("Assistant")
    assert names[start : start + 4] == ["Assistant", "Claude Code", "Codex", "Antigravity"], names
    assert "ada@example.com" in names and "Sign out" in names and "Locate Codex…" in names, names
    # The chosen assistant is ticked, and it is the only one.
    ticked: list[str] = [row.label for row in rows() if row.checked]
    assert ticked == ["Default (recommended)", "Default", "Codex"], ticked
    shot("model-menu")
    # One click goes from one menu to the next.
    click("chat_menu_mode")


def mode_menu() -> None:
    assert overlay._POPUP is not None and overlay._POPUP.key == "chat_menu_mode"
    assert labels() == ["Ask before edits", "Edit workspace files"], labels()
    shot("mode-menu")
    choose("Edit workspace files")


def mode_chosen() -> None:
    assert overlay._POPUP is None
    assert actor().chosen.get("mode") == "acceptEdits" and get_state().codex_mode == "acceptEdits"
    click("chat_menu_model")


def model_choice() -> None:
    choose("Astra 2")


def model_chosen() -> None:
    assert actor().chosen.get("model") == "astra-2" and get_state().codex_model == "astra-2"
    click("chat_menu_model")


def effort_menu() -> None:
    # The chosen model has effort levels, so the menu lists them now.
    names: list[str] = labels()
    assert "Effort" in names and "High" in names, names
    shot("effort-menu")
    choose("High")


def effort_chosen() -> None:
    assert actor().chosen.get("effort") == "high" and get_state().codex_effort == "high"
    click("chat_menu_attach")


def attach_menu() -> None:
    assert overlay._POPUP is not None and overlay._POPUP.key == "chat_menu_attach"
    names: list[str] = labels()
    assert names == ["Upload from computer…", "Viewport screenshot", "Selected objects", "Scene summary"], names
    shot("attach-menu")
    choose("Scene summary")


def attach_picture() -> None:
    assert [attachment.name for attachment in actor().attachments] == ["Scene summary"]
    click("chat_menu_attach")


def attach_picture_choice() -> None:
    choose("Viewport screenshot")


def attached() -> None:
    held: list[Attachment] = actor().attachments
    assert [attachment.kind for attachment in held] == ["text", "image"], held
    # The picture has a small square of itself for the panel.
    assert held[1].thumb.startswith("96,96,"), held[1].thumb[:20]
    assert len(keys("chat_detach_")) == 2 and "chat_send" in widgets(), keys("chat_")
    shot("attached")
    click("chat_detach_0")


def detached() -> None:
    assert [attachment.kind for attachment in actor().attachments] == ["image"]
    click("chat_send")


def sent_picture() -> None:
    assert actor().sent == ["roof", ""], actor().sent
    assert not actor().attachments
    actor().transcript.add_text("That is the front view.", streaming=False)
    actor().state = "idle"
    layout.redraw()


def picture_shown() -> None:
    # What went with the message shows over it as a picture.
    assert len(keys("chat_sent_")) == 1, keys("chat_sent_")
    shot("sent-picture")
    REPORT["menus_and_attachments"] = True
    click("chat_history")


def history() -> None:
    assert agent.history_open()
    kept: list[Listed] = agent.chats()
    assert len(kept) == 1 and kept[0].title == "roof" and kept[0].provider == "codex", kept
    assert keys("chat_open_") == ["chat_open_" + kept[0].id], keys("chat_open_")
    shot("history")
    click("chat_new")


def new_chat() -> None:
    assert not agent.history_open() and not actor().transcript.entries and not actor().sent[2:]
    assert "chat_send" not in widgets()
    click("chat_history")


def reopen() -> None:
    click(keys("chat_open_")[0])


def reopened() -> None:
    assert not agent.history_open()
    assert actor().resumed == ["stand-in-conversation"], actor().resumed
    # The earlier chat is back: both replies, and the last message with its copy button.
    assert len(keys("chat_copy_u")) == 1 and len(keys("chat_copy_a")) == 2, keys("chat_copy_")
    assert len(keys("chat_sent_")) == 1, keys("chat_sent_")
    shot("reopened")
    REPORT["history"] = True
    click("chat_menu_model")


def switch() -> None:
    choose("Claude Code")


def switched() -> None:
    assert agent.provider() == "claude" and get_state().agent_provider == "claude"
    # Each assistant has its own chat: this one is empty.
    assert not keys("chat_copy_"), keys("chat_copy_")
    click("chat_menu_attach")


def claude_menu() -> None:
    names: list[str] = labels()
    assert names[-1] == "Browse the web", names
    event("ESC")
    controller.dispatch("theme", "dark")
    controller.dispatch("agent", ("provider", "codex"))


def dark() -> None:
    assert get_state().theme == "dark" and agent.provider() == "codex"
    pixels: Any = shot("dark")
    bounds: Box = chat_box()
    assert close(pixel(pixels, bounds[0] + 2, bounds[1] + 2), DARK.chat.page), pixel(pixels, bounds[0], bounds[1])
    REPORT["dark"] = True
    controller.dispatch("theme", "white")
    REPORT["passed"] = True


def advance() -> float | None:
    global INDEX
    try:
        if INDEX < len(STEPS):
            STEPS[INDEX]()
            INDEX += 1
            return 0.7
    except Exception:
        REPORT["failed_step"] = STEPS[INDEX].__name__
        REPORT["error"] = traceback.format_exc()
        bpy.ops.screen.screenshot(filepath=str(CHECKS / "agent-chat-failure.png"))
    (CHECKS / "agent-chat-ui-report.json").write_text(json.dumps(REPORT, indent=2), encoding="utf-8")
    bpy.ops.wm.quit_blender()
    return None


STEPS.extend(
    (
        setup,
        chooser,
        hello,
        typing,
        typed,
        working,
        steps_running,
        waits,
        asking,
        asking_whole,
        answered,
        replied,
        unfolded,
        rated,
        copied,
        model_menu,
        mode_menu,
        mode_chosen,
        model_choice,
        model_chosen,
        effort_menu,
        effort_chosen,
        attach_menu,
        attach_picture,
        attach_picture_choice,
        attached,
        detached,
        sent_picture,
        picture_shown,
        history,
        new_chat,
        reopen,
        reopened,
        switch,
        switched,
        claude_menu,
        dark,
    )
)
bpy.app.timers.register(advance, first_interval=4.0)
