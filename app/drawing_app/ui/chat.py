"""The agent chat panel, drawn below the layers list in the right-hand panel.

It looks and works like the Agent tab of the Crayon plug-in for Rhino: a first choice between the assistants,
a welcome, the conversation (the user's messages on the right; the assistant's replies with their steps,
questions, and notices), the message box with its menus, and History. The panel only draws and records
widgets; overlay.py routes clicks, typing, scrolling, and the menus, and the conversation lives in agent/.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .. import agent
from ..agent.attachments import Attachment, thumb_pixels
from ..agent.conversation import Chip, Conversation, Shown, clock, when
from ..agent.history import Listed
from ..agent.provider import Account, Choice, ModelChoice, Session, Status
from ..core.state import AGENT_PROVIDERS, get_state
from ..core.theme import mix
from . import paint, richtext, vector
from .widgets import Edit, MenuRow, Rect, Widget, hit

# Sizes in UI units, after the Agent tab's style sheet.
HEADER: float = 36.0
TEXT: float = 13.0
TITLE: float = 18.0
TITLE_LINE: float = 23.0
USER_LINE: float = 19.5
INPUT_LINE: float = 19.5
INPUT_MIN: float = 42.0
INPUT_LINES: int = 8
NOTE_LINE: float = 18.0
STEP_LINE: float = 17.0
ASK_LINE: float = 17.0
# Lines of a question's detail shown before "Show all".
ASK_LINES: int = 8
BUTTON: float = 28.0
ICON_BUTTON: float = 30.0
# The message box around its text: the space under the bar, the bar, and the spaces over the bar and the text.
BOX_FIXED: float = 9.0 + ICON_BUTTON + 8.0 + 12.0
META: float = 26.0
THUMB: float = 44.0
SENT_THUMB: float = 52.0
PICK: float = 52.0
HISTORY_ROW: float = 36.0
# The reply's mark, and the large one over the welcome.
MARK: float = 22.0
HELLO_MARK: float = 52.0
PLACEHOLDER: str = "Ask about your drawing or sketch…"
# Model names offered before Claude Code has sent its own list.
FALLBACK_MODELS: tuple[ModelChoice, ...] = (
    ModelChoice("default", "Default (recommended)", "Claude Code's default model", ()),
    ModelChoice("opus", "Opus", "", ()),
    ModelChoice("sonnet", "Sonnet", "", ()),
    ModelChoice("haiku", "Haiku", "", ()),
)
# What each attachment is, in its chip's tooltip.
KINDS: dict[str, str] = {"image": "Image", "document": "PDF", "text": "Text", "file": "File"}
# The menu's line for McNeel's Rhino MCP, by what agent.rhino_state() says.
RHINO: dict[str, str] = {
    "connected": "Rhino MCP: connected",
    "pending": "Rhino MCP: connecting…",
    "failed": "Rhino MCP: could not start",
    "missing": "Rhino MCP: not installed",
    "unknown": "Rhino MCP: installed",
}
# What a question's answer is called once given.
ANSWERS: dict[str, str] = {
    "allowed": "Allowed",
    "always": "Allowed for this chat",
    "denied": "Denied",
    "cancelled": "No longer needed",
}
_VERSION: re.Pattern[str] = re.compile(r"\d+\.\d+(?:\.\d+)?")
# How long a copy button shows its tick, "Thanks" stays, and a finished reply's buttons take to appear.
COPIED: float = 1.2
THANKS: float = 1.6
APPEAR: float = 0.25
# The send button fills with the accent this fast, and the working word's shine takes this long to pass.
FILL: float = 0.32
SHINE: float = 1.6
SPIN: float = 0.7


def _measure(text: str, size: float, mono: bool) -> float:
    return paint.measure(text, size, mono=mono)


def _fade(color: paint.Color, share: float) -> paint.Color:
    """A colour at a share of its own opacity."""
    return (color[0], color[1], color[2], color[3] * max(0.0, min(1.0, share)))


def _flow(widths: list[float], limit: float, gap: float) -> list[list[int]]:
    """Things of these widths in rows no wider than `limit`, as the indices in each row."""
    rows: list[list[int]] = [[]]
    used: float = 0.0
    index: int
    width: float
    for index, width in enumerate(widths):
        if rows[-1] and used + width > limit:
            rows.append([])
            used = 0.0
        rows[-1].append(index)
        used += width + gap
    return rows if rows[0] else []


@dataclass
class _Row:
    """Something in the conversation: the room above it, its height, and how it is drawn at (left, top)."""

    gap: float
    height: float
    draw: Callable[[float, float], None]


@dataclass
class _Block:
    """One of the user's messages, or the assistant's reply to the message before it."""

    key: str
    user: Shown | None = None
    items: list[Shown] = field(default_factory=list)


@dataclass
class _Input:
    """Where the message box's text was last drawn, for placing the caret by a click or an arrow key."""

    x: float = 0.0
    top: float = 0.0
    width: float = 100.0
    first: int = 0


@dataclass(frozen=True)
class _Press:
    """A button in a row of buttons: its label, what it does, and how it looks."""

    label: str
    action: str
    payload: object
    # "plain", "primary", or "ghost".
    style: str = "plain"
    enabled: bool = True


class ChatPanel:
    """The chat as drawn: unsent drafts, scroll positions, and what the user opened, copied, or rated."""

    def __init__(self) -> None:
        # Unsent messages, one for each assistant.
        self.drafts: dict[str, str] = {}
        # How far the conversation is scrolled up from its newest message, and how far it can be.
        self.offset: float = 0.0
        self.limit: float = 0.0
        # The scrolling area, for the mouse wheel.
        self.bounds: Rect = (0.0, 0.0, 0.0, 0.0)
        # The chat menu that is open ("mode", "model", or "attach"); overlay.py keeps it current.
        self.opened: str = ""
        # History, the welcome, and the first choice scroll down from their top instead.
        self._top: float = 0.0
        self._top_limit: float = 0.0
        self._view: str = ""
        self._content: float = 0.0
        self._conversation: Conversation | None = None
        # Steps opened or folded by the user, and replies rated good or bad, by their keys.
        self._folds: dict[str, bool] = {}
        self._feedback: dict[str, str] = {}
        # Replies that were being written at the last draw, and when each stopped.
        self._live: dict[str, bool] = {}
        self._stopped: dict[str, float] = {}
        # When a copy button was pressed, a reply was rated, and a finished reply's buttons first showed.
        self._copied: dict[str, float] = {}
        self._thanks: dict[str, float] = {}
        self._meta: dict[str, float] = {}
        # Questions whose whole detail is shown.
        self._asks: set[int] = set()
        # When the first choice and the welcome appeared, for their mark drawing itself.
        self._since: dict[str, float] = {}
        # Whether the send button was ready at the last draw, and since when.
        self._ready: bool = False
        self._ready_since: float = 0.0
        self._rich: dict[tuple[str, int], richtext.Layout] = {}
        self._wraps: dict[tuple[str, int, float, bool], list[str]] = {}
        self._input: _Input = _Input()
        # While drawing: the widgets so far, the pointer, the clock, the scrolling area, and the colours.
        self._widgets: list[Widget] = []
        self._hover: tuple[float, float] | None = None
        self._now: float = 0.0
        self._clip: Rect | None = None
        self._look: paint.Chat = paint.colors().chat

    # ------------------------------------------------------------------ what overlay.py calls

    @property
    def draft(self) -> str:
        """The unsent message for the chosen assistant."""
        return self.drafts.get(agent.provider(), "")

    @draft.setter
    def draft(self, value: str) -> None:
        self.drafts[agent.provider()] = value

    def take_draft(self) -> str:
        """Return the draft to send and clear the box; the conversation shows its newest message."""
        value: str = self.draft
        self.draft = ""
        self.offset = 0.0
        return value

    def scroll(self, delta: float) -> None:
        """Scroll toward older messages (positive) or newer ones."""
        if self._view == "thread":
            self.offset = max(0.0, min(self.limit, self.offset + delta))
        else:
            self._top = max(0.0, min(self._top_limit, self._top - delta))

    def fold(self, key: str, opened: bool) -> None:
        """Open or fold a reply's steps."""
        self._folds[key] = opened

    def copied(self, key: str) -> None:
        """A copy button was used: it shows a tick for a moment."""
        self._copied[key] = time.monotonic()
        agent.animate(COPIED + 0.1)

    def rate(self, key: str, value: str) -> None:
        """Rate a reply good ("up") or bad ("down"); the same again takes the rating back."""
        if self._feedback.get(key) == value:
            self._feedback.pop(key, None)
            self._thanks.pop(key, None)
            return
        self._feedback[key] = value
        self._thanks[key] = time.monotonic()
        agent.animate(THANKS + 0.1)

    def show_ask(self, identifier: int) -> None:
        """Show all of a question's detail, or only its first lines again."""
        self._asks.symmetric_difference_update({identifier})

    def caret_at(self, text: str, x: float, y: float) -> int:
        """The place in the message box's text nearest a point."""
        spans: list[tuple[int, int]] = paint.wrap(text, self._input.width, TEXT) if text else [(0, 0)]
        line: int = self._input.first + int((self._input.top - y) // INPUT_LINE)
        return self._place(text, spans, max(0, min(len(spans) - 1, line)), x - self._input.x)

    def caret_moved(self, text: str, caret: int, direction: int) -> int:
        """The caret one line up (-1) or down (1): the start or the end of the text when there is no such line."""
        spans: list[tuple[int, int]] = paint.wrap(text, self._input.width, TEXT) if text else [(0, 0)]
        line: int = 0
        index: int
        span: tuple[int, int]
        for index, span in enumerate(spans):
            if span[0] <= caret:
                line = index
        target: int = line + direction
        if target < 0:
            return 0
        if target >= len(spans):
            return len(text)
        return self._place(text, spans, target, paint.measure(text[spans[line][0] : caret], TEXT))

    @staticmethod
    def _place(text: str, spans: list[tuple[int, int]], line: int, across: float) -> int:
        """The place on a line of the message box nearest `across` from the line's start."""
        start: int
        end: int
        start, end = spans[line]
        # A line that wrapped ends in the space it wrapped at; the caret stays before it.
        last: int = end if end >= len(text) or text[end] == "\n" else max(start, end - 1)
        best: int = start
        nearest: float = abs(across)
        index: int
        for index in range(start + 1, last + 1):
            distance: float = abs(paint.measure(text[start:index], TEXT) - across)
            if distance <= nearest:
                best, nearest = index, distance
        return best

    # ------------------------------------------------------------------ small helpers

    def _add(self, widget: Widget) -> None:
        """Record a widget; inside the scrolling area only the part that shows can be used."""
        if self._clip is not None:
            left: float = max(widget.bounds[0], self._clip[0])
            bottom: float = max(widget.bounds[1], self._clip[1])
            right: float = min(widget.bounds[0] + widget.bounds[2], self._clip[0] + self._clip[2])
            top: float = min(widget.bounds[1] + widget.bounds[3], self._clip[1] + self._clip[3])
            if right - left < 1.0 or top - bottom < 1.0:
                return
            widget.bounds = (left, bottom, right - left, top - bottom)
        self._widgets.append(widget)

    def _lit(self, rect: Rect) -> bool:
        """Whether the pointer is over a rectangle (and, in the scrolling area, over the part that shows)."""
        if self._hover is None or not hit(rect, self._hover[0], self._hover[1]):
            return False
        return self._clip is None or hit(self._clip, self._hover[0], self._hover[1])

    def _seen(self, bottom: float, height: float) -> bool:
        """Whether a row from `bottom` up shows in the scrolling area."""
        if self._clip is None:
            return True
        return bottom + height >= self._clip[1] and bottom <= self._clip[1] + self._clip[3]

    def _wrap(self, value: str, width: float, size: float, mono: bool = False) -> list[str]:
        """Lines of plain text within a width; line breaks in the text are kept."""
        key: tuple[str, int, float, bool] = (value, round(width), size, mono)
        lines: list[str] | None = self._wraps.get(key)
        if lines is None:
            if len(self._wraps) > 1500:
                self._wraps.clear()
            lines = []
            start: int
            end: int
            for start, end in paint.wrap(value, max(20.0, width), size, mono=mono):
                lines.append(value[start:end].rstrip())
            self._wraps[key] = lines
        return lines

    def _laid(self, value: str, width: float) -> richtext.Layout:
        """A reply's text laid out within a width."""
        key: tuple[str, int] = (value, round(width))
        laid: richtext.Layout | None = self._rich.get(key)
        if laid is None:
            if len(self._rich) > 400:
                self._rich.clear()
            laid = richtext.layout(richtext.parse(value), max(40.0, width), _measure)
            self._rich[key] = laid
        return laid

    def _appeared(self, name: str) -> float:
        """Seconds since a view first showed; its mark draws itself over that time."""
        since: float | None = self._since.get(name)
        if since is None:
            since = self._now
            self._since[name] = since
            agent.animate(vector.SETTLE + 0.2)
        return self._now - since

    @staticmethod
    def _label(
        value: str,
        x: float,
        bottom: float,
        height: float,
        size: float,
        color: paint.Color,
        *,
        weight: float = 0.0,
        limit: float = 0.0,
    ) -> None:
        """One line of text centred in a row from `bottom` up; past `limit` it ends in dots."""
        paint.text(
            value,
            x,
            paint.baseline(bottom, height, size),
            size,
            color,
            max_width=max(8.0, limit) if limit else 0.0,
            weight=weight,
        )

    def _icon_button(
        self,
        key: str,
        rect: Rect,
        icon: str,
        action: str,
        payload: object,
        tip: str,
        *,
        rest: paint.Color,
        size: float = 17.0,
        radius: float = 9.0,
        enabled: bool = True,
        pressed: bool = False,
        tint: paint.Color | None = None,
    ) -> None:
        """A square button that is only an icon: quiet at rest, on a soft square under the pointer."""
        look: paint.Chat = self._look
        lit: bool = enabled and self._lit(rect)
        if pressed:
            paint.rect(rect[0], rect[1], rect[2], rect[3], look.soft, radius)
        elif lit:
            paint.rect(rect[0], rect[1], rect[2], rect[3], look.hover, radius)
        color: paint.Color = tint if tint is not None else (look.ink if lit or pressed else rest)
        if not enabled:
            color = _fade(color, 0.45)
        paint.glyph(icon, rect[0] + (rect[2] - size) / 2, rect[1] + (rect[3] - size) / 2, size, color)
        self._add(Widget(key, rect, action if enabled else "", payload if enabled else None, tooltip=tip))

    @staticmethod
    def _press_width(label: str) -> float:
        return paint.measure(label, 12.0) + 22.0

    def _press(self, key: str, button: _Press, x: float, y: float) -> None:
        """A text button, 28 high: plain (a white card), primary (soft grey), or ghost (no face)."""
        look: paint.Chat = self._look
        width: float = self._press_width(button.label)
        rect: Rect = (x, y, width, BUTTON)
        lit: bool = button.enabled and self._lit(rect)
        color: paint.Color = look.ink
        if button.style == "primary":
            paint.rect(x, y, width, BUTTON, look.soft_hover if lit else look.soft, 9)
        elif button.style == "ghost":
            if lit:
                paint.rect(x, y, width, BUTTON, look.hover, 9)
            else:
                color = look.ink2
        else:
            paint.rect(x, y, width, BUTTON, look.surface, 9)
            if lit:
                paint.rect(x, y, width, BUTTON, look.hover, 9)
            paint.ring(x, y, width, BUTTON, look.line, 9)
        if not button.enabled:
            color = _fade(color, 0.55)
        self._label(button.label, x + 11, y, BUTTON, 12.0, color, weight=paint.MEDIUM)
        if button.enabled:
            self._add(Widget(key, rect, button.action, button.payload))

    def _presses(
        self, key: str, buttons: list[_Press], x: float, top: float, width: float, centred: bool = False
    ) -> float:
        """Buttons in rows from `top` down, wrapping within `width`; returns the height they take."""
        widths: list[float] = []
        button: _Press
        for button in buttons:
            widths.append(self._press_width(button.label))
        rows: list[list[int]] = _flow(widths, width, 6.0)
        number: int
        row: list[int]
        for number, row in enumerate(rows):
            used: float = -6.0
            index: int
            for index in row:
                used += widths[index] + 6.0
            left: float = x + (max(0.0, width - used) / 2 if centred else 0.0)
            for index in row:
                self._press(f"{key}_{index}", buttons[index], left, top - (number + 1) * BUTTON - number * 6.0)
                left += widths[index] + 6.0
        return len(rows) * BUTTON + max(0, len(rows) - 1) * 6.0

    def _presses_height(self, buttons: list[_Press], width: float) -> float:
        widths: list[float] = []
        button: _Press
        for button in buttons:
            widths.append(self._press_width(button.label))
        rows: int = len(_flow(widths, width, 6.0))
        return rows * BUTTON + max(0, rows - 1) * 6.0

    def _tick(self, x: float, y: float) -> None:
        """A small violet disc with a white tick: something was allowed."""
        look: paint.Chat = self._look
        centre: tuple[float, float] = (x + 6.5, y + 6.5)
        points: list[paint.Point] = []
        shades: list[paint.Color] = []
        index: int
        for index in range(20):
            angle: float = index * math.tau / 20
            across: float = math.cos(angle)
            up: float = math.sin(angle)
            points.append((centre[0] + 6.5 * across, centre[1] + 6.5 * up))
            # Lighter toward the upper left, as the plug-in's gradient runs.
            shades.append(mix(look.accent, look.accent_light, 0.5 + 0.5 * (0.47 * -across + 0.88 * up)))
        paint.gradient(points, shades)
        paint.glyph("check", x + 2.5, y + 2.5, 8.0, look.on_accent, 3.2)

    # ------------------------------------------------------------------ drawing

    def draw(
        self, x: float, y: float, w: float, h: float, edit: Edit | None, hover: tuple[float, float] | None
    ) -> list[Widget]:
        """Draw the panel in (x, y, w, h); returns its widgets."""
        self._widgets = []
        self._hover = hover
        self._now = time.monotonic()
        self._clip = None
        look: paint.Chat = paint.colors().chat
        self._look = look
        paint.rect(x, y, w, h, look.page, 4)
        self.bounds = (x, y, 0.0, 0.0)
        if h < HEADER + BOX_FIXED + INPUT_MIN + 20 or w < 120:
            # Too small for the header over an empty message box.
            return self._widgets
        key: str = agent.provider()
        top: float = y + h
        if not key:
            self._header(x, top - HEADER, w, False, False)
            self._scrolled(x, y, w, top - HEADER - y, "chooser", None, None)
            return self._widgets
        session: Session = agent.session()
        conversation: Conversation = agent.conversation()
        if conversation is not self._conversation:
            # Another chat: it starts at its newest message, with nothing opened, copied, or rated.
            self._conversation = conversation
            self.offset = self._content = 0.0
            self._folds.clear()
            self._feedback.clear()
            self._live.clear()
            self._stopped.clear()
            self._copied.clear()
            self._thanks.clear()
            self._meta.clear()
            self._asks.clear()
        self._header(x, top - HEADER, w, True, session.status != "idle")
        floor: float = self._composer(x, y, w, h, edit, session, key)
        view: str = "history" if agent.history_open() else "thread"
        self._scrolled(x, floor, w, top - HEADER - floor, view, session, conversation)
        return self._widgets

    def _scrolled(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        view: str,
        session: Session | None,
        conversation: Conversation | None,
    ) -> None:
        """Draw the scrolling area: the first choice, History, or the conversation (the welcome while it is empty)."""
        self.bounds = (x, y, w, max(0.0, h))
        if h < 24:
            return
        held: paint.Clip = paint.clip(x, y, w, h)
        self._clip = (x, y, w, h)
        try:
            if view == "chooser" or session is None or conversation is None:
                self._enter("chooser")
                self._chooser(x, y, w, h)
            elif view == "history":
                self._enter("history")
                self._history(x, y, w, h, session, conversation)
            elif self._thread(x, y, w, h, session, conversation):
                self._enter("thread")
            else:
                self._enter("hello")
                self._hello(x, y, w, h, session)
        finally:
            paint.unclip(held)
            self._clip = None

    def _enter(self, view: str) -> None:
        """Note which view shows: one that has just appeared starts at its top, and its mark draws itself again."""
        if view != self._view:
            self._since.pop(self._view, None)
            self._view = view
            self._top = 0.0

    def _header(self, x: float, y: float, w: float, chosen: bool, busy: bool) -> None:
        """The panel's own strip: the agent's mark and name, then History and New chat."""
        look: paint.Chat = self._look
        paint.mark(vector.STILL, x + 11, y + (HEADER - 18) / 2, 18, look.accent)
        self._label("Agent", x + 35, y, HEADER, 13.0, look.ink, weight=paint.BOLD, limit=max(20.0, w - 110))
        if not chosen:
            return
        right: float = x + w - 8 - ICON_BUTTON
        self._icon_button(
            "chat_new",
            (right, y + 3, ICON_BUTTON, ICON_BUTTON),
            "new_chat",
            "agent",
            ("new",),
            "New chat",
            rest=look.muted,
            enabled=not busy,
        )
        self._icon_button(
            "chat_history",
            (right - ICON_BUTTON - 2, y + 3, ICON_BUTTON, ICON_BUTTON),
            "history",
            "agent",
            ("history",),
            "Chat history",
            rest=look.muted,
            pressed=agent.history_open(),
        )

    def _title(self, lines: list[str], x: float, w: float, top: float) -> None:
        """A view's title from `top` down, each line in the middle of the panel."""
        line: str
        for line in lines:
            top -= TITLE_LINE
            across: float = x + (w - paint.measure(line, TITLE)) / 2
            self._label(line, across, top, TITLE_LINE, TITLE, self._look.ink, weight=paint.BOLD)

    def _centred(self, y: float, h: float, height: float) -> float:
        """Where content of `height` starts so that it sits in the middle of the area; it scrolls when taller."""
        self._top_limit = max(0.0, height - h)
        self._top = max(0.0, min(self._top_limit, self._top))
        if height <= h:
            return y + h - (h - height) / 2
        return y + h + self._top

    def _chooser(self, x: float, y: float, w: float, h: float) -> None:
        """The first choice: which assistant to use."""
        look: paint.Chat = self._look
        count: int = len(AGENT_PROVIDERS)
        title: list[str] = self._wrap("Choose your assistant", w - 24, TITLE)
        named: float = TITLE_LINE * len(title)
        # A short panel gets a smaller mark and tighter rows.
        roomy: bool = h >= 24 + HELLO_MARK + 12 + named + 16 + count * PICK + (count - 1) * 6 + 36
        mark: float = HELLO_MARK if roomy else 32.0
        pick: float = PICK if roomy else 44.0
        gap: float = 12.0 if roomy else 8.0
        height: float = (24 if roomy else 10) + mark + gap + named + gap + 4 + count * pick + (count - 1) * 6
        height += 36 if roomy else 10
        top: float = self._centred(y, h, height) - (24 if roomy else 10)
        state: vector.Mark = vector.settling(self._appeared("chooser"))
        paint.mark(state, x + (w - mark) / 2, top - mark, mark, look.accent)
        top -= mark + gap
        self._title(title, x, w, top)
        top -= named + gap + 4
        width: float = min(280.0, w - 32)
        left: float = x + (w - width) / 2
        key: str
        for key in AGENT_PROVIDERS:
            rect: Rect = (left, top - pick, width, pick)
            lit: bool = self._lit(rect)
            paint.rect(rect[0], rect[1], rect[2], rect[3], look.surface, 12)
            paint.ring(rect[0], rect[1], rect[2], rect[3], look.accent if lit else look.line2, 12, 1.5 if lit else 1.0)
            paint.glyph("terminal", left + 14, top - pick + (pick - 24) / 2, 24, look.ink2)
            name: str = agent.assistant(key).label
            self._label(name, left + 50, top - pick, pick, 13.0, look.ink, weight=paint.BOLD, limit=width - 62)
            self._add(Widget("chat_pick_" + key, rect, "agent", ("provider", key)))
            top -= pick + 6

    def _account_note(self, session: Session) -> tuple[str, list[_Press]]:
        """What the welcome says under its title: who has to sign in, or what is missing, and the buttons for it."""
        current: agent.Assistant = agent.assistant()
        others: list[_Press] = []
        key: str
        for key in AGENT_PROVIDERS:
            if key != current.key:
                others.append(_Press(f"Use {agent.assistant(key).label} instead", "agent", ("provider", key), "ghost"))
        account: Account = session.account
        if session.missing_cli:
            locate: _Press = _Press(f"Locate {current.label}…", "agent", ("locate",), "primary")
            return f"{current.label} was not found on this computer.", [locate, *others]
        if account.signed_in is False:
            if session.signing_in:
                return f"Sign in to {current.account} to start.", [_Press("Signing in…", "", None, "primary", False)]
            return f"Sign in to {current.account} to start.", [
                _Press("Sign in", "agent", ("sign_in",), "primary"),
                *others,
            ]
        if session.status == "starting" and not account.signed_in:
            return f"Connecting to {current.label}…", []
        return "", []

    def _hello(self, x: float, y: float, w: float, h: float, session: Session) -> None:
        """The welcome over an empty chat, with what to do first when the assistant is not ready."""
        look: paint.Chat = self._look
        message: str
        buttons: list[_Press]
        message, buttons = self._account_note(session)
        pad: float = 16.0 if w >= 200 else 10.0
        inner: float = w - 2 * pad - 22
        lines: list[str] = self._wrap(message, inner, 12.0) if message else []
        note: float = 0.0
        if lines:
            note = 18 + len(lines) * NOTE_LINE + ((8 + self._presses_height(buttons, inner)) if buttons else 0.0)
        title: list[str] = self._wrap("What are we working on?", w - 24, TITLE)
        named: float = TITLE_LINE * len(title)
        roomy: bool = h >= 24 + HELLO_MARK + 12 + named + ((18 + note) if note else 0.0) + 36
        mark: float = HELLO_MARK if roomy else 32.0
        gap: float = 12.0 if roomy else 8.0
        edge: float = 24.0 if roomy else 10.0
        height: float = edge + mark + gap + named + ((gap + 6 + note) if note else 0.0) + (36 if roomy else 10)
        top: float = self._centred(y, h, height) - edge
        state: vector.Mark = vector.settling(self._appeared("hello"))
        paint.mark(state, x + (w - mark) / 2, top - mark, mark, look.accent)
        top -= mark + gap
        self._title(title, x, w, top)
        top -= named
        if not lines:
            return
        top -= gap + 6
        # The note is as wide as what it holds, in the middle.
        widest: float = 0.0
        line: str
        for line in lines:
            widest = max(widest, paint.measure(line, 12.0))
        button: _Press
        used: float = -6.0
        for button in buttons:
            used += self._press_width(button.label) + 6.0
        widest = min(inner, max(widest, used))
        left: float = x + (w - widest - 22) / 2
        paint.rect(left, top - note, widest + 22, note, look.well, 11)
        row: float = top - 9
        for line in lines:
            row -= NOTE_LINE
            self._label(line, x + (w - paint.measure(line, 12.0)) / 2, row, NOTE_LINE, 12.0, look.ink2)
        if buttons:
            self._presses("chat_note", buttons, left + 11, row - 8, widest, centred=True)

    def _history(self, x: float, y: float, w: float, h: float, session: Session, conversation: Conversation) -> None:
        """Earlier chats, newest first; a click opens one."""
        look: paint.Chat = self._look
        pad: float = 16.0 if w >= 200 else 10.0
        width: float = w - 2 * pad
        chats: list[Listed] = agent.chats()
        empty: list[str] = []
        if not chats:
            empty = self._wrap("No earlier chats yet. Start a new chat and this one is kept here.", width - 8, 12.0)
        height: float = 4 + 6 + 19 + (len(chats) * (HISTORY_ROW + 2) if chats else 4 + len(empty) * 17.0) + 16
        self._top_limit = max(0.0, height - h)
        self._top = max(0.0, min(self._top_limit, self._top))
        top: float = y + h + self._top - 10
        self._label("History", x + pad + 4, top - 17, 17, 12.5, look.ink, weight=paint.BOLD)
        top -= 19
        line: str
        for line in empty:
            top -= 17
            self._label(line, x + pad + 4, top - 4, 17, 12.0, look.muted)
        idle: bool = session.status == "idle"
        today: int = int(time.time() * 1000)
        chat: Listed
        for chat in chats:
            top -= HISTORY_ROW + 2
            if not self._seen(top, HISTORY_ROW):
                continue
            rect: Rect = (x + pad, top, width, HISTORY_ROW)
            if chat.id == conversation.id:
                paint.rect(rect[0], rect[1], rect[2], rect[3], look.soft, 9)
            elif self._lit(rect):
                paint.rect(rect[0], rect[1], rect[2], rect[3], look.hover, 9)
            stamp: str = when(chat.updated, today)
            stamp_width: float = paint.measure(stamp, 11.0)
            self._label(stamp, x + pad + width - 10 - stamp_width, top, HISTORY_ROW, 11.0, look.muted)
            self._label(
                chat.title,
                x + pad + 10,
                top,
                HISTORY_ROW,
                12.5,
                look.ink,
                weight=paint.MEDIUM,
                limit=width - 30 - stamp_width,
            )
            tip: str = f"{agent.assistant(chat.provider).label} · {chat.title}"
            self._add(
                Widget(
                    "chat_open_" + chat.id,
                    rect,
                    "agent" if idle else "",
                    ("open", chat.id) if idle else None,
                    tooltip=tip,
                )
            )
        self._scrollbar(x, y, w, h, self._top, self._top_limit, height, False)

    def _scrollbar(
        self, x: float, y: float, w: float, h: float, offset: float, limit: float, total: float, from_bottom: bool
    ) -> None:
        """A thin thumb at the right edge while there is more than fits."""
        if limit <= 0.0 or total <= 0.0:
            return
        thumb: float = max(20.0, h * h / total)
        share: float = offset / limit
        position: float = y + (h - thumb) * (share if from_bottom else 1.0 - share)
        paint.rect(x + w - 5, position, 3, thumb, self._look.scroll, 1.5)

    # ------------------------------------------------------------------ the conversation

    @staticmethod
    def _blocks(entries: list[Shown], busy: bool) -> list[_Block]:
        """The user's messages, and the assistant's replies between them."""
        blocks: list[_Block] = []
        reply: _Block | None = None
        before: str = "start"
        entry: Shown
        for entry in entries:
            if entry.kind == "user":
                blocks.append(_Block(f"u{entry.id}", entry))
                reply = None
                before = str(entry.id)
                continue
            if reply is None:
                reply = _Block("a" + before)
                blocks.append(reply)
            reply.items.append(entry)
        # Sent, and nothing back yet: the reply is already there, thinking.
        if busy and blocks and blocks[-1].user is not None:
            blocks.append(_Block("a" + before))
        return blocks

    def _thread(self, x: float, y: float, w: float, h: float, session: Session, conversation: Conversation) -> bool:
        """Draw the conversation; False when there is nothing in it yet."""
        status: Status = session.status
        busy: bool = status != "idle"
        blocks: list[_Block] = self._blocks(conversation.entries(), busy)
        if not blocks:
            self._content = self.offset = self.limit = 0.0
            return False
        pad: float = 16.0 if w >= 200 else 10.0
        width: float = w - 2 * pad
        last_user: str = ""
        block: _Block
        for block in blocks:
            if block.user is not None:
                last_user = block.key
        rows: list[_Row] = []
        for block in blocks:
            if block.user is not None:
                rows.append(self._user_row(block.key, block.user, width, block.key == last_user))
            else:
                working: bool = busy and block is blocks[-1]
                rows.extend(self._reply_rows(block, width, working, status, session.transcript.thinking))
        total: float = 4.0 + 16.0
        row: _Row
        for row in rows:
            total += row.gap + row.height
        if total > self._content and self.offset > 0.0:
            # Near the end the view follows new text; further up it stays where the user left it.
            self.offset = 0.0 if self.offset < 60.0 else self.offset + total - self._content
        self._content = total
        self.limit = max(0.0, total - h)
        self.offset = max(0.0, min(self.limit, self.offset))
        cursor: float = (y + h if total <= h else y + total - self.offset) - 4.0
        for row in rows:
            cursor -= row.gap
            if self._seen(cursor - row.height, row.height):
                row.draw(x + pad, cursor)
            cursor -= row.height
        self._scrollbar(x, y, w, h, self.offset, self.limit, total, True)
        return True

    def _chip_sizes(self, chips: tuple[Chip, ...]) -> list[tuple[float, float]]:
        """Width and height of what went with a sent message: pictures as squares, files as name tags."""
        sizes: list[tuple[float, float]] = []
        chip: Chip
        for chip in chips:
            if chip.thumb:
                sizes.append((SENT_THUMB, SENT_THUMB))
            else:
                sizes.append((7 + 12 + 5 + min(170.0, paint.measure(chip.label, 11.5)) + 7, 22.0))
        return sizes

    def _user_row(self, key: str, shown: Shown, width: float, last: bool) -> _Row:
        """One of the user's messages: a soft bubble on the right, then copy and the time under it."""
        look: paint.Chat = self._look
        limit: float = max(60.0, width * 0.86 - 26)
        lines: list[str] = self._wrap(shown.text, limit, TEXT) if shown.text else []
        inner: float = 0.0
        line: str
        for line in lines:
            inner = max(inner, paint.measure(line, TEXT))
        sizes: list[tuple[float, float]] = self._chip_sizes(shown.chips)
        widths: list[float] = []
        size: tuple[float, float]
        for size in sizes:
            widths.append(min(limit, size[0]))
        groups: list[list[int]] = _flow(widths, limit, 5.0)
        heights: list[float] = []
        group: list[int]
        index: int
        for group in groups:
            used: float = -5.0
            tall: float = 0.0
            for index in group:
                used += widths[index] + 5.0
                tall = max(tall, sizes[index][1])
            inner = max(inner, used)
            heights.append(tall)
        chips_height: float = sum(heights) + 5.0 * max(0, len(heights) - 1)
        inner = min(limit, inner)
        bubble: float = 18 + chips_height + (6 if groups and lines else 0) + len(lines) * USER_LINE
        stamp: str = clock(shown.time)

        def draw(x: float, top: float) -> None:
            left: float = x + width - inner - 26
            paint.rect(left, top - bubble, inner + 26, bubble, look.well, 14)
            row: float = top - 9
            number: int
            members: list[int]
            for number, members in enumerate(groups):
                place: float = left + 13
                member: int
                for member in members:
                    chip: Chip = shown.chips[member]
                    bottom: float = row - heights[number] + (heights[number] - sizes[member][1]) / 2
                    if chip.thumb:
                        paint.rect(place, bottom, SENT_THUMB, SENT_THUMB, look.surface, 9)
                        paint.thumb(chip.thumb, thumb_pixels, place, bottom, SENT_THUMB, 9)
                        paint.ring(place, bottom, SENT_THUMB, SENT_THUMB, look.line2, 9)
                    else:
                        paint.rect(place, bottom, widths[member], 22, look.surface, 7)
                        paint.glyph("clip", place + 7, bottom + 5, 12, look.ink2)
                        self._label(
                            chip.label,
                            place + 24,
                            bottom,
                            22,
                            11.5,
                            look.ink2,
                            weight=paint.MEDIUM,
                            limit=widths[member] - 31,
                        )
                    self._add(
                        Widget(
                            f"chat_sent_{key}_{member}",
                            (place, bottom, widths[member], sizes[member][1]),
                            tooltip=chip.label,
                        )
                    )
                    place += widths[member] + 5
                row -= heights[number] + 5
            if groups:
                row += 5 - (6 if lines else 0)
            text: str
            for text in lines:
                row -= USER_LINE
                if self._seen(row, USER_LINE):
                    paint.text(text, left + 13, paint.baseline(row, USER_LINE, TEXT), TEXT, look.ink)
            # Copy and the time: always under the last message, under the others while the pointer is there.
            under: float = top - bubble - 4 - META
            if (
                not last
                and not self._lit((left, top - bubble, inner + 26, bubble))
                and not self._lit((x, under, width, META + 4))
            ):
                return
            right: float = x + width
            if stamp:
                right -= paint.measure(stamp, 10.5)
                self._label(stamp, right, under, META, 10.5, look.muted)
                right -= 6
            self._copy_button(key, shown.text, right - META, under)

        return _Row(16.0, bubble + 4 + META, draw)

    def _copy_button(self, key: str, text: str, x: float, y: float, alpha: float = 1.0) -> None:
        """Copy, which shows a tick for a moment once used."""
        look: paint.Chat = self._look
        done: bool = self._now - self._copied.get(key, -10.0) < COPIED
        self._icon_button(
            "chat_copy_" + key,
            (x, y, META, META),
            "check" if done else "copy",
            "chat",
            ("copy", key, text),
            "Copy",
            rest=_fade(look.muted, alpha),
            size=14.0,
            radius=7.0,
            tint=look.accent if done else None,
        )

    def _reply_rows(self, block: _Block, width: float, working: bool, status: Status, thinking: bool) -> list[_Row]:
        """A reply: the agent's mark (and what it is doing), then its text, steps, questions, and notices."""
        look: paint.Chat = self._look
        key: str = block.key
        if working:
            self._live[key] = True
            self._stopped.pop(key, None)
        elif self._live.get(key):
            # It has just stopped: the loop draws itself once, whole.
            self._live[key] = False
            self._stopped[key] = self._now
            agent.animate(vector.SETTLE + 0.2)
        word: str = (
            "Starting"
            if status == "starting"
            else "Stopping" if status == "stopping" else "Thinking" if thinking else "Working"
        )

        def head(x: float, top: float) -> None:
            state: vector.Mark = vector.STILL
            if working:
                state = vector.working(self._now)
            elif key in self._stopped:
                state = vector.settling(self._now - self._stopped[key])
            paint.mark(state, x, top - MARK, MARK, look.accent)
            if working:
                self._shine(word, x + MARK + 8, paint.baseline(top - MARK, MARK, 12.5), 12.5)

        rows: list[_Row] = [_Row(18.0, MARK, head)]
        texts: list[Shown] = []
        run: list[Shown] = []
        entry: Shown
        for entry in block.items:
            if entry.kind == "tool":
                run.append(entry)
                continue
            if run:
                rows.append(self._steps_row(run, width, working))
                run = []
            if entry.kind == "text":
                if entry.text.strip():
                    texts.append(entry)
                    rows.append(self._text_row(entry, width))
            elif entry.kind == "ask":
                rows.append(self._ask_row(entry, width))
            else:
                rows.append(self._note_row(entry, width))
        if run:
            rows.append(self._steps_row(run, width, working))
        if not working and texts:
            rows.append(self._meta_row(key, texts))
        return rows

    def _shine(self, word: str, x: float, y: float, size: float) -> None:
        """What the agent is doing, in grey with a darker shine passing over it."""
        look: paint.Chat = self._look
        paint.text(word, x, y, size, look.muted, weight=paint.MEDIUM)
        extent: float = paint.measure(word, size)
        # The shine is half the word wide; it crosses, then is away for a while.
        centre: float = x + extent * (-0.25 + 3.75 * ((self._now % SHINE) / SHINE))
        reach: float = extent * 0.25
        if centre + reach < x or centre - reach > x + extent:
            return
        strips: int = 6
        step: float = 2 * reach / strips
        index: int
        for index in range(strips):
            left: float = max(x, centre - reach + index * step)
            right: float = min(x + extent, centre - reach + (index + 1) * step)
            if right <= left:
                continue
            # Darkest in the middle of the shine.
            share: float = 1.0 - abs((index + 0.5) / strips * 2 - 1.0)
            held: paint.Clip = paint.clip(left, y - size, right - left, size * 2)
            try:
                paint.text(word, x, y, size, mix(look.muted, look.ink, share), weight=paint.MEDIUM)
            finally:
                paint.unclip(held)

    def _text_row(self, shown: Shown, width: float) -> _Row:
        """A piece of the reply's text, with its Markdown."""
        look: paint.Chat = self._look
        laid: richtext.Layout = self._laid(shown.text, width)

        def draw(x: float, top: float) -> None:
            box: richtext.Box
            for box in laid.boxes:
                paint.rect(x + box.x, top - box.y - box.h, box.w, box.h, look.well, richtext.CODE_RADIUS)
            index: int
            run: richtext.Run
            for index, run in enumerate(laid.runs):
                bottom: float = top - run.y - run.height
                if not self._seen(bottom, run.height):
                    continue
                left: float = x + run.x
                if run.boxed:
                    paint.rect(left, bottom + (run.height - 17) / 2, run.width, 17, look.well, 5)
                    left += richtext.INLINE_PAD
                base: float = paint.baseline(bottom, run.height, run.size)
                paint.text(
                    run.text,
                    left,
                    base,
                    run.size,
                    look.ink,
                    weight=paint.BOLD if run.bold else 0.0,
                    mono=run.mono,
                    slant=run.italic,
                )
                if run.link:
                    spot: Rect = (x + run.x, bottom, run.width, run.height)
                    paint.rect(x + run.x, base - 3.5, run.width, 1, look.ink if self._lit(spot) else look.line2)
                    self._add(
                        Widget(f"chat_link_{shown.id}_{index}", spot, "chat", ("link", run.link), tooltip=run.link)
                    )

        return _Row(8.0, laid.height, draw)

    def _steps_row(self, tools: list[Shown], width: float, working: bool) -> _Row:
        """A run of tool calls, folded under "N steps": open while the agent works unless the user chose."""
        look: paint.Chat = self._look
        key: str = f"s{tools[0].id}"
        opened: bool = self._folds.get(key, working)
        label: str = f"{len(tools)} step" + ("" if len(tools) == 1 else "s")
        height: float = 16.0 + (len(tools) * (STEP_LINE + 6) if opened else 0.0)

        def draw(x: float, top: float) -> None:
            fold: Rect = (x, top - 16, 13 + 8 + paint.measure(label, 11.5), 16)
            shade: paint.Color = look.ink if self._lit(fold) else look.muted
            paint.glyph("chevron_down" if opened else "chevron_right", x, top - 14.5, 13, shade)
            self._label(label, x + 21, top - 16, 16, 11.5, shade, weight=paint.MEDIUM)
            self._add(Widget("chat_fold_" + key, fold, "chat", ("fold", key, not opened)))
            if not opened:
                return
            row: float = top - 16
            tool: Shown
            for tool in tools:
                row -= STEP_LINE + 6
                if not self._seen(row, STEP_LINE):
                    continue
                centre: tuple[float, float] = (x + 6.5, row + STEP_LINE / 2)
                failed: bool = tool.status == "error"
                now: bool = working and tool.status in ("running", "pending", "started")
                if now:
                    # A ring with a gap, turning.
                    paint.arc(
                        centre[0],
                        centre[1],
                        3.6,
                        -math.tau * (self._now % SPIN) / SPIN,
                        math.tau * 0.75,
                        look.accent,
                        1.6,
                    )
                else:
                    off: bool = tool.status in ("stopped", "cancelled")
                    paint.disc(centre[0], centre[1], 3.0, look.danger if failed else look.line2 if off else look.accent)
                name: float = paint.measure(tool.name, 12.0)
                room: float = width - 21
                paint.text(
                    tool.name,
                    x + 21,
                    paint.baseline(row, STEP_LINE, 12.0),
                    12.0,
                    look.danger if failed else look.ink2,
                    max_width=room,
                    weight=paint.MEDIUM,
                )
                if tool.summary and name + 16 < room:
                    paint.text(
                        tool.summary.replace("\n", " "),
                        x + 21 + name + 4,
                        paint.baseline(row, STEP_LINE, 12.0),
                        12.0,
                        look.ink if now else look.muted,
                        max_width=room - name - 4,
                    )
                self._add(
                    Widget(f"chat_step_{tool.id}", (x, row, width, STEP_LINE), tooltip=tool.result or tool.summary)
                )

        return _Row(8.0, height, draw)

    def _ask_row(self, shown: Shown, width: float) -> _Row:
        """A question: the agent asks before it acts. Once answered it stays, with the answer under it."""
        look: paint.Chat = self._look
        inner: float = width - 24
        pending: bool = shown.status == "pending"
        title: str = "Approve this plan?" if shown.name == "ExitPlanMode" else f"Allow {shown.name}?"
        question: list[str] = self._wrap(title, inner, 12.5)
        detail: list[str] = self._wrap(shown.text, inner, 11.5, True) if shown.text else []
        more: bool = len(detail) > ASK_LINES
        whole: bool = shown.id in self._asks
        lines: list[str] = detail if whole or not more else detail[:ASK_LINES]
        toggle: str = "Show less" if whole else f"Show all {len(detail)} lines"
        buttons: list[_Press] = [
            _Press("Allow once", "agent", ("answer", shown.request, "allow"), "primary"),
            _Press("Allow for chat", "agent", ("answer", shown.request, "always")),
            _Press("Deny", "agent", ("answer", shown.request, "deny"), "ghost"),
        ]
        height: float = 10 + len(question) * 18.0
        if lines:
            height += 6 + len(lines) * ASK_LINE + (4 + 16 if more else 0)
        height += 6 + ((2 + self._presses_height(buttons, inner)) if pending else 17.0) + 11

        def draw(x: float, top: float) -> None:
            if pending:
                paint.rect(x, top - height, width, height, look.surface, 12)
            paint.ring(x, top - height, width, height, look.line2 if pending else look.line, 12)
            row: float = top - 10
            line: str
            for line in question:
                row -= 18
                self._label(line, x + 12, row, 18, 12.5, look.ink, weight=paint.BOLD)
            if lines:
                row -= 6
                for line in lines:
                    row -= ASK_LINE
                    if self._seen(row, ASK_LINE):
                        paint.text(line, x + 12, paint.baseline(row, ASK_LINE, 11.5), 11.5, look.ink2, mono=True)
                if more:
                    row -= 4 + 16
                    spot: Rect = (x + 12, row, paint.measure(toggle, 11.5), 16)
                    self._label(
                        toggle, x + 12, row, 16, 11.5, look.ink if self._lit(spot) else look.muted, weight=paint.MEDIUM
                    )
                    self._add(Widget(f"chat_ask_more_{shown.id}", spot, "chat", ("ask", shown.id)))
            row -= 6
            if pending:
                self._presses(f"chat_ask_{shown.id}", buttons, x + 12, row - 2, inner)
                return
            row -= 17
            if shown.status in ("denied", "cancelled"):
                paint.disc(x + 18.5, row + 8.5, 6.0, look.line2)
            else:
                self._tick(x + 12, row + 2)
            self._label(ANSWERS.get(shown.status, "Answered"), x + 33, row, 17, 12.0, look.muted, weight=paint.MEDIUM)

        return _Row(8.0, height, draw)

    def _note_row(self, shown: Shown, width: float) -> _Row:
        """A notice: a quiet card, or one in the failure colour."""
        look: paint.Chat = self._look
        lines: list[str] = self._wrap(shown.text, width - 22, 12.0)
        widest: float = 0.0
        line: str
        for line in lines:
            widest = max(widest, paint.measure(line, 12.0))
        height: float = 18 + len(lines) * NOTE_LINE

        def draw(x: float, top: float) -> None:
            paint.rect(
                x, top - height, min(width, widest + 22), height, look.danger_soft if shown.error else look.well, 11
            )
            row: float = top - 9
            text: str
            for text in lines:
                row -= NOTE_LINE
                if self._seen(row, NOTE_LINE):
                    self._label(text, x + 11, row, NOTE_LINE, 12.0, look.danger if shown.error else look.ink2)

        return _Row(8.0, height, draw)

    def _meta_row(self, key: str, texts: list[Shown]) -> _Row:
        """Under a finished reply: copy, good, bad, and the time."""
        look: paint.Chat = self._look
        first: float | None = self._meta.get(key)
        if first is None:
            first = self._now
            self._meta[key] = first
            agent.animate(APPEAR + 0.1)
        # The row fades in and rises a little into place.
        share: float = min(1.0, (self._now - first) / APPEAR)
        said: list[str] = []
        text: Shown
        for text in texts:
            said.append(text.text)
        stamp: str = clock(texts[-1].time)
        rated: str = self._feedback.get(key, "")

        def draw(x: float, top: float) -> None:
            y: float = top - META - 3.0 * (1.0 - share)
            left: float = x - 6
            self._copy_button(key, "\n\n".join(said), left, y, share)
            left += META + 2
            value: str
            icon: str
            tip: str
            for value, icon, tip in (("up", "thumb_up", "Good response"), ("down", "thumb_down", "Bad response")):
                self._icon_button(
                    f"chat_rate_{value}_{key}",
                    (left, y, META, META),
                    icon,
                    "chat",
                    ("rate", key, value),
                    tip,
                    rest=_fade(look.muted, share),
                    size=14.0,
                    radius=7.0,
                    tint=look.accent if rated == value else None,
                )
                left += META + 2
            left -= 2
            if self._now - self._thanks.get(key, -10.0) < THANKS:
                self._label("Thanks", left + 4, y, META, 10.5, look.accent)
                left += 4 + paint.measure("Thanks", 10.5)
            if stamp:
                self._label(stamp, left + 6, y, META, 10.5, _fade(look.muted, share))

        return _Row(8.0, META, draw)

    # ------------------------------------------------------------------ the message box

    def _composer(self, x: float, y: float, w: float, h: float, edit: Edit | None, session: Session, key: str) -> float:
        """Draw the message box at the bottom of the panel; returns where it ends, for the conversation above."""
        look: paint.Chat = self._look
        narrow: bool = w < 200
        margin: float = 8.0 if narrow else 12.0
        pad: float = 10.0 if narrow else 12.0
        left: float = x + margin
        width: float = w - 2 * margin
        inner: float = width - 2 * pad
        editing: bool = edit is not None and edit.widget.key == "chat_input"
        value: str = edit.text if edit is not None and editing else self.draft
        status: Status = session.status
        busy: bool = status != "idle"
        spans: list[tuple[int, int]] = paint.wrap(value, inner, TEXT) if value else [(0, 0)]
        caret: int = edit.caret if edit is not None and editing else len(value)
        caret_line: int = 0
        index: int
        span: tuple[int, int]
        for index, span in enumerate(spans):
            if span[0] <= caret:
                caret_line = index
        attached: list[Attachment] = session.attachments
        sizes: list[tuple[float, float]] = []
        attachment: Attachment
        for attachment in attached:
            if attachment.thumb:
                sizes.append((THUMB, THUMB))
            else:
                sizes.append((min(inner, min(170.0, paint.measure(attachment.name, 11.5)) + 51), 24.0))
        widths: list[float] = []
        size: tuple[float, float]
        for size in sizes:
            widths.append(size[0])
        groups: list[list[int]] = _flow(widths, inner, 6.0)
        heights: list[float] = []
        group: list[int]
        for group in groups:
            tall: float = 0.0
            for index in group:
                tall = max(tall, sizes[index][1])
            heights.append(tall)
        # In a short panel the box stays under the header: fewer rows of attachments show, then fewer lines of text.
        spare: float = h - HEADER - 4 - margin - BOX_FIXED
        while heights and sum(heights) + 6.0 * (len(heights) - 1) + 8 + INPUT_MIN > spare:
            heights.pop()
            groups.pop()
        files: float = sum(heights) + 6.0 * max(0, len(heights) - 1) + 8 if groups else 0.0
        # The box grows with its text up to eight lines, then keeps the caret's line in view.
        lines: int = max(1, min(INPUT_LINES, int((spare - files) // INPUT_LINE)))
        first: int = max(0, min(len(spans) - lines, caret_line - lines + 1))
        shown: list[tuple[int, int]] = spans[first : first + lines]
        text_height: float = max(INPUT_MIN, len(shown) * INPUT_LINE)
        card: float = BOX_FIXED + text_height + files
        bottom: float = y + margin
        if editing:
            # The box glows violet while it is typed in.
            paint.rect(left - 5, bottom - 5, width + 10, card + 10, look.accent_soft, 21)
        else:
            paint.rect(left, bottom - 2, width, card, look.shadow, 16)
        paint.rect(left, bottom, width, card, look.surface, 16)
        paint.ring(left, bottom, width, card, look.accent if editing else look.line2, 16, 1.5 if editing else 1.0)
        bar: float = bottom + 9
        text_bottom: float = bar + ICON_BUTTON + 8
        text_top: float = text_bottom + text_height
        self._add(
            Widget(
                "chat_input",
                (left, text_bottom - 4, width, bottom + card - text_bottom + 4),
                "agent",
                value,
                kind="chat",
            )
        )
        self._input = _Input(left + pad, text_top, inner, first)
        # What goes with the next message: pictures as thumbnails, files as name tags, each with a cross.
        row: float = bottom + card - 12
        cross: Rect
        number: int
        for number, group in enumerate(groups):
            place: float = left + pad
            for index in group:
                attachment = attached[index]
                low: float = row - heights[number] + (heights[number] - sizes[index][1]) / 2
                tip: str = KINDS.get(attachment.kind, "File") + " · " + (attachment.path or attachment.name)
                self._add(Widget(f"chat_attachment_{index}", (place, low, widths[index], sizes[index][1]), tooltip=tip))
                if attachment.thumb:
                    paint.rect(place, low, THUMB, THUMB, look.well, 9)
                    paint.thumb(attachment.thumb, thumb_pixels, place, low, THUMB, 9)
                    paint.ring(place, low, THUMB, THUMB, look.line2, 9)
                    cross = (place + THUMB - 18, low + THUMB - 18, 16, 16)
                    paint.disc(cross[0] + 8, cross[1] + 8, 8, _fade(look.scrim, 1.28 if self._lit(cross) else 1.0))
                    paint.glyph("x", cross[0] + 3.5, cross[1] + 3.5, 9, look.on_accent)
                else:
                    paint.rect(place, low, widths[index], 24, look.well, 7)
                    paint.glyph("clip", place + 7, low + 6, 12, look.ink2)
                    self._label(
                        attachment.name,
                        place + 24,
                        low,
                        24,
                        11.5,
                        look.ink2,
                        weight=paint.MEDIUM,
                        limit=widths[index] - 48,
                    )
                    cross = (place + widths[index] - 22, low + 3, 18, 18)
                    if self._lit(cross):
                        paint.rect(cross[0], cross[1], 18, 18, look.press, 5)
                    paint.glyph("x", cross[0] + 3.5, cross[1] + 3.5, 11, look.ink if self._lit(cross) else look.muted)
                self._add(Widget(f"chat_detach_{index}", cross, "agent", ("detach", index), tooltip="Remove"))
                place += widths[index] + 6
            row -= heights[number] + 6
        # The text, its selection, and the caret.
        if not value:
            self._label(PLACEHOLDER, left + pad, text_top - INPUT_LINE, INPUT_LINE, TEXT, look.muted, limit=inner)
        for index, span in enumerate(shown):
            line_bottom: float = text_top - (index + 1) * INPUT_LINE
            piece: str = value[span[0] : span[1]].rstrip("\n")
            if editing and edit is not None and edit.selected and piece:
                paint.rect(left + pad, line_bottom, paint.measure(piece, TEXT), INPUT_LINE, paint.colors().selection)
            if piece:
                paint.text(piece, left + pad, paint.baseline(line_bottom, INPUT_LINE, TEXT), TEXT, look.ink)
            if editing and edit is not None and not edit.selected and first + index == caret_line:
                at: float = left + pad + paint.measure(value[span[0] : min(caret, span[1])], TEXT)
                paint.rect(at - 0.6, line_bottom + 2.5, 1.2, INPUT_LINE - 5, look.ink)
        # The bar: attach, how the agent asks, the model, and send.
        edge: float = left + pad - 4
        right: float = left + width - pad + 4
        self._icon_button(
            "chat_menu_attach",
            (edge, bar, ICON_BUTTON, ICON_BUTTON),
            "clip",
            "chat",
            ("menu", "attach"),
            "Attach files or context",
            rest=look.ink2,
            enabled=not busy,
            pressed=self.opened == "attach",
        )
        room: float = right - ICON_BUTTON - 2 - (edge + ICON_BUTTON + 2)
        chevrons: bool = w >= 180
        modes: tuple[Choice, ...] = session.modes if w >= 240 else ()
        mode_name: str = self._mode_label(session, key)
        mode_label: str = mode_name
        model_label: str = self._model_label(session, key)
        extra: float = 16 + (18 if chevrons else 0)
        between: float = 2.0 if modes else 0.0
        model_width: float = paint.measure(model_label, 12.5) + extra
        mode_width: float = paint.measure(mode_label, 12.5) + extra if modes else 0.0
        if modes and mode_width + between + model_width > room:
            # Where both names do not fit, the mode goes by its first word ("Ask", "Edit", "Plan").
            mode_label = mode_name.split(" ", 1)[0]
            mode_width = paint.measure(mode_label, 12.5) + extra
        model_tip: str = "Model"
        mode_tip: str = "How the agent asks before acting"
        if mode_label != mode_name:
            mode_tip = mode_name + ": how the agent asks before acting"
        if mode_width + between + model_width > room:
            # Then each keeps to its half of the bar, and takes what the other leaves of its own.
            half: float = (room - between) / 2
            if modes and mode_width > half and model_width <= half:
                mode_width = room - between - model_width
            elif modes and mode_width > half:
                mode_width = half
            if mode_width < paint.measure(mode_label, 12.5) + extra:
                mode_tip = mode_name + ": how the agent asks before acting"
            if model_width > room - between - mode_width:
                model_width = room - between - mode_width
                model_tip = "Model: " + model_label
        place = edge + ICON_BUTTON + 2
        if modes:
            self._tool("mode", mode_label, place, bar, mode_width, chevrons, mode_tip)
            place += mode_width + between
        self._tool(
            "model",
            model_label,
            place,
            bar,
            min(model_width, max(30.0, right - ICON_BUTTON - 2 - place)),
            chevrons,
            model_tip,
        )
        ready: bool = not busy and bool(value.strip() or attached)
        self._send((right - ICON_BUTTON, bar, ICON_BUTTON, ICON_BUTTON), ready, busy, status == "stopping")
        return bottom + card

    def _tool(self, name: str, label: str, x: float, y: float, width: float, chevron: bool, tip: str) -> None:
        """A quiet button that opens a menu above itself: its label and a small arrow."""
        look: paint.Chat = self._look
        rect: Rect = (x, y, width, ICON_BUTTON)
        opened: bool = self.opened == name
        lit: bool = opened or self._lit(rect)
        if lit:
            paint.rect(x, y, width, ICON_BUTTON, look.hover, 9)
        color: paint.Color = look.ink if lit else look.ink2
        self._label(
            label, x + 8, y, ICON_BUTTON, 12.5, color, weight=paint.MEDIUM, limit=width - 16 - (18 if chevron else 0)
        )
        if chevron:
            paint.glyph("chevron_up" if opened else "chevron_down", x + width - 20, y + 9, 12, color)
        self._add(Widget("chat_menu_" + name, rect, "chat", ("menu", name), tooltip=tip))

    def _send(self, rect: Rect, ready: bool, busy: bool, stopping: bool) -> None:
        """Send: quiet grey when there is nothing to send, violet once there is; while the agent works it stops it."""
        look: paint.Chat = self._look
        if ready != self._ready:
            self._ready = ready
            self._ready_since = self._now
            agent.animate(FILL + 0.1)
        lit: bool = self._lit(rect)
        if busy:
            paint.rect(rect[0], rect[1], rect[2], rect[3], look.soft_hover if lit and not stopping else look.soft, 9)
            paint.glyph("stop", rect[0] + 9.5, rect[1] + 9.5, 11, look.ink)
            if not stopping:
                self._add(Widget("chat_send", rect, "agent", ("stop",), tooltip="Stop"))
            return
        paint.rect(rect[0], rect[1], rect[2], rect[3], look.well, 9)
        # The violet grows from the middle as soon as there is something to send.
        share: float = vector.spring((self._now - self._ready_since) / FILL)
        fill: float = share if ready else 1.0 - share
        if fill > 0.02:
            side: float = rect[2] * fill
            paint.rect(
                rect[0] + (rect[2] - side) / 2, rect[1] + (rect[3] - side) / 2, side, side, look.accent, 9 * fill
            )
        paint.glyph("up", rect[0] + 7.5, rect[1] + 7.5, 15, look.on_accent if fill > 0.5 else look.muted, 2.2)
        if ready:
            self._add(Widget("chat_send", rect, "chat", ("send",), tooltip="Send"))

    # ------------------------------------------------------------------ menus

    @staticmethod
    def _models(session: Session, key: str) -> list[ModelChoice]:
        """The models the menu lists: the assistant's own, or stand-ins until it has said which it has."""
        chosen: str = agent.saved(key, "model") or "default"
        models: list[ModelChoice] = []
        model: ModelChoice
        if key == "claude":
            for model in session.models or list(FALLBACK_MODELS):
                # Short names follow Claude Code's newest models; a full model name is listed only when chosen.
                if not model.value.startswith("claude-") or model.value == chosen:
                    models.append(model)
        else:
            models = list(session.models)
        if not models:
            models = [ModelChoice("default", "Default", f"Use your {agent.assistant(key).label} settings", ())]
        return models

    def _model_label(self, session: Session, key: str) -> str:
        """The model by its own name; "Default" is named once the assistant says which model that is."""
        chosen: str = agent.saved(key, "model") or "default"
        models: list[ModelChoice] = self._models(session, key)
        model: ModelChoice
        if chosen != "default":
            for model in models:
                if model.value == chosen:
                    return model.label
        for model in models:
            if model.value != "default" and model.resolved and model.resolved == session.model:
                return model.label
        for model in models:
            if model.value == session.model and model.value != "default":
                return model.label
        return session.model or "Default"

    @staticmethod
    def _mode(session: Session, key: str) -> str:
        return agent.saved(key, "mode") or session.mode or "default"

    def _mode_label(self, session: Session, key: str) -> str:
        mode: str = self._mode(session, key)
        choice: Choice
        for choice in session.modes:
            if choice[0] == mode:
                return choice[1]
        return "Ask before edits"

    def menu(self, name: str) -> list[MenuRow]:
        """The rows of one of the message box's menus, as things stand now."""
        key: str = agent.provider()
        if not key:
            return []
        session: Session = agent.session()
        idle: bool = session.status == "idle"
        rows: list[MenuRow] = []
        choice: Choice
        if name == "mode":
            mode: str = self._mode(session, key)
            for choice in session.modes:
                rows.append(MenuRow(choice[1], "agent", ("mode", choice[0]), checked=choice[0] == mode))
            return rows
        if name == "attach":
            rows.append(MenuRow("Upload from computer…", "agent", ("upload",), icon="clip"))
            rows.append(MenuRow("Viewport screenshot", "agent", ("context", "viewport"), icon="camera"))
            rows.append(MenuRow("Selected objects", "agent", ("context", "selection"), icon="pointer"))
            rows.append(MenuRow("Scene summary", "agent", ("context", "scene"), icon="layers"))
            if key == "claude":
                web: bool = get_state().agent_web
                rows.append(MenuRow(kind="separator"))
                rows.append(
                    MenuRow(
                        "Browse the web",
                        "agent",
                        ("web", not web),
                        "Claude can search and read web pages",
                        checked=web,
                        icon="globe",
                    )
                )
            return rows
        chosen: str = agent.saved(key, "model") or "default"
        rows.append(MenuRow("Model", kind="heading"))
        model: ModelChoice
        for model in self._models(session, key):
            rows.append(
                MenuRow(
                    model.label, "agent", ("model", model.value), model.description, model.value == chosen, enabled=idle
                )
            )
        efforts: tuple[Choice, ...] = session.efforts(chosen)
        if efforts:
            effort: str = agent.saved(key, "effort") or session.effort or "default"
            rows.append(MenuRow(kind="separator"))
            rows.append(MenuRow("Effort", kind="heading"))
            rows.append(MenuRow("Default", "agent", ("effort", ""), checked=effort == "default", enabled=idle))
            for choice in efforts:
                rows.append(
                    MenuRow(choice[1], "agent", ("effort", choice[0]), checked=choice[0] == effort, enabled=idle)
                )
        rows.append(MenuRow(kind="separator"))
        rows.append(MenuRow("Assistant", kind="heading"))
        version: re.Match[str] | None = _VERSION.search(session.version)
        other: str
        for other in AGENT_PROVIDERS:
            rows.append(
                MenuRow(
                    agent.assistant(other).label,
                    "agent",
                    ("provider", other),
                    f"Version {version.group(0)}" if other == key and version is not None else "",
                    other == key,
                    "terminal",
                    enabled=idle or other == key,
                )
            )
        rows.append(MenuRow(kind="separator"))
        current: agent.Assistant = agent.assistant(key)
        account: Account = session.account
        if account.email or account.signed_in is True:
            rows.append(MenuRow(account.email or "Signed in", detail=account.plan, icon="person", enabled=False))
            rows.append(MenuRow("Sign out", "agent", ("sign_out",)))
        elif not session.missing_cli:
            if session.signing_in:
                rows.append(MenuRow("Signing in…", icon="person", enabled=False))
            else:
                rows.append(MenuRow(f"Sign in to {current.account}", "agent", ("sign_in",), icon="person"))
        rows.append(MenuRow(f"Locate {current.label}…", "agent", ("locate",)))
        folder: str = agent.folder()
        if folder:
            name_only: str = folder.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or folder
            rows.append(MenuRow(name_only, detail="Working folder", icon="folder", enabled=False, tooltip=folder))
        rows.append(MenuRow(RHINO.get(agent.rhino_state(), RHINO["unknown"]), "agent", ("rhino",)))
        return rows
