"""A chat as the panel shows it: entries kept from an earlier session first, then the live transcript.

Each entry is shown the same way whether it is live or was reopened from History: what was said, when,
what went with a message, and how a tool call or a question ended. Pure Python, without Blender.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, TypeAlias

from .attachments import Attachment
from .history import SavedChat, new_id, now, title
from .transcript import (
    Approval,
    AssistantText,
    Entry,
    JsonObject,
    Notice,
    ToolCall,
    Transcript,
    UserMessage,
    items,
    mapping,
    text,
    tool_code,
    tool_label,
    tool_summary,
)

Kind: TypeAlias = Literal["user", "text", "tool", "ask", "notice"]
KINDS: tuple[Kind, ...] = ("user", "text", "tool", "ask", "notice")
# The app's own MCP server: its tools are named without it. Other servers are named before their tools.
OWN_SERVER: str = "blender"
SERVERS: dict[str, str] = {"rhino": "Rhino"}
SUMMARY_LIMIT: int = 200
ASK_LIMIT: int = 4000
MONTHS: tuple[str, ...] = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Chip:
    """Something that went with a message: a file by name, or a picture by its thumbnail."""

    label: str
    # A small picture as attachments.Attachment.thumb holds it; empty for anything that is not a picture.
    thumb: str = ""


@dataclass
class Shown:
    """One entry as the panel draws it and History keeps it."""

    # The transcript entry's id; negative for an entry reopened from History.
    id: int
    kind: Kind
    # What was said: the user's message, a piece of the reply, a notice, or what a question would do.
    text: str = ""
    # When it was first shown, in milliseconds since 1970 (messages and replies only).
    time: int = 0
    chips: tuple[Chip, ...] = ()
    streaming: bool = False
    # A tool call or a question: the tool's name as shown, and one line saying what the call does.
    name: str = ""
    summary: str = ""
    # A tool call: running, done, error, stopped. A question: pending, allowed, always, denied, cancelled.
    status: str = ""
    # What a failed tool call answered.
    result: str = ""
    # A question's id, for answering it.
    request: str = ""
    # A notice that reports a failure.
    error: bool = False


def clock(moment: int) -> str:
    """A time of day as the panel writes it ("2:05 PM"), from milliseconds since 1970; empty for no time."""
    if moment <= 0:
        return ""
    local: time.struct_time = time.localtime(moment / 1000.0)
    return f"{local.tm_hour % 12 or 12}:{local.tm_min:02d} {'AM' if local.tm_hour < 12 else 'PM'}"


def when(moment: int, today: int = 0) -> str:
    """When a chat was last used, as History writes it: the time today, "Yesterday", or a date ("6 Dec")."""
    if moment <= 0:
        return ""
    local: time.struct_time = time.localtime(moment / 1000.0)
    current: time.struct_time = time.localtime(today / 1000.0 if today > 0 else None)
    if (local.tm_year, local.tm_yday) == (current.tm_year, current.tm_yday):
        return clock(moment)
    # Noon keeps the day before clear of daylight-saving changes.
    noon: float = time.mktime((current.tm_year, current.tm_mon, current.tm_mday, 12, 0, 0, 0, 0, -1))
    before: time.struct_time = time.localtime(noon - 86400.0)
    if (local.tm_year, local.tm_yday) == (before.tm_year, before.tm_yday):
        return "Yesterday"
    return f"{local.tm_mday} {MONTHS[local.tm_mon - 1]}"


def tool_title(name: str) -> str:
    """A tool's name as shown: its own name, after the application it acts in when that is not this app."""
    label: str
    server: str
    label, server = tool_label(name)
    return (SERVERS[server] + " · " if server in SERVERS else "") + label


def ask_text(entry: Approval) -> str:
    """What an approval would do: the code, command, plan, or file, after the assistant's own description."""
    data: JsonObject = entry.input
    label: str = tool_label(entry.tool_name)[0]
    source: str = tool_code(entry.tool_name, data)
    value: object
    if source:
        value = source
    elif label == "ExitPlanMode":
        value = data.get("plan")
    elif label in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        value = data.get("file_path") or data.get("notebook_path")
    else:
        value = data.get("command") or data.get("description")
    detail: str = value.strip() if isinstance(value, str) else ""
    if not detail and data:
        detail = json.dumps(data, indent=1, ensure_ascii=False)
    description: str = entry.description.strip()
    if description and description not in (entry.tool_name, label) and description not in detail:
        detail = description + ("\n" + detail if detail else "")
    return detail if len(detail) <= ASK_LIMIT else detail[: ASK_LIMIT - 1] + "…"


def shown(entry: Entry) -> Shown | None:
    """A transcript entry as the panel draws it; None for a kind the panel does not know."""
    if isinstance(entry, UserMessage):
        return Shown(entry.id, "user", entry.text)
    if isinstance(entry, AssistantText):
        return Shown(entry.id, "text", entry.text, streaming=entry.streaming)
    if isinstance(entry, ToolCall):
        return Shown(
            entry.id,
            "tool",
            name=tool_title(entry.name),
            summary=tool_summary(entry.name, entry.input, SUMMARY_LIMIT),
            status=entry.status,
            result=entry.result if entry.status == "error" else "",
        )
    if isinstance(entry, Approval):
        return Shown(
            entry.id,
            "ask",
            ask_text(entry),
            name=tool_title(entry.tool_name),
            status=entry.status,
            request=entry.request_id,
        )
    if isinstance(entry, Notice):
        return Shown(entry.id, "notice", entry.text, error=entry.error)
    return None


def settled(entry: Shown) -> JsonObject:
    """An entry as History keeps it: nothing still running or waiting, and no id (ids are given on opening)."""
    kept: JsonObject = {"kind": entry.kind}
    if entry.text:
        kept["text"] = entry.text
    if entry.time:
        kept["time"] = entry.time
    if entry.chips:
        chips: list[JsonObject] = []
        chip: Chip
        for chip in entry.chips:
            chips.append({"label": chip.label, "thumb": chip.thumb} if chip.thumb else {"label": chip.label})
        kept["chips"] = chips
    if entry.name:
        kept["name"] = entry.name
    if entry.summary:
        kept["summary"] = entry.summary
    status: str = entry.status
    if entry.kind == "tool" and status == "running":
        status = "stopped"
    elif entry.kind == "ask" and status == "pending":
        status = "cancelled"
    if status:
        kept["status"] = status
    if entry.result:
        kept["result"] = entry.result
    if entry.error:
        kept["error"] = True
    return kept


def restored(data: JsonObject, identifier: int) -> Shown | None:
    """A kept entry as it is shown again; None when the file holds something else."""
    kind: Kind | None = None
    known: Kind
    for known in KINDS:
        if data.get("kind") == known:
            kind = known
    if kind is None:
        return None
    chips: list[Chip] = []
    item: object
    for item in items(data.get("chips")):
        label: str = text(mapping(item).get("label"))
        if label:
            chips.append(Chip(label, text(mapping(item).get("thumb"))))
    time: object = data.get("time")
    return Shown(
        identifier,
        kind,
        text(data.get("text")),
        int(time) if isinstance(time, (int, float)) and not isinstance(time, bool) else 0,
        tuple(chips),
        name=text(data.get("name")),
        summary=text(data.get("summary")),
        status=text(data.get("status")),
        result=text(data.get("result")),
        error=data.get("error") is True,
    )


def chips(attachments: Sequence[Attachment]) -> tuple[Chip, ...]:
    """What goes with a message, as it is shown over the message once sent."""
    found: list[Chip] = []
    attachment: Attachment
    for attachment in attachments:
        found.append(Chip(attachment.name, attachment.thumb))
    return tuple(found)


@dataclass
class Conversation:
    """One assistant's chat on screen."""

    # The live part.
    transcript: Transcript
    # Its History id, once kept.
    id: str = ""
    # The assistant's own id for it, as last seen.
    session_id: str = ""
    # Entries reopened from History, shown before the live ones.
    replayed: list[Shown] = field(default_factory=list)
    # User entry id -> what went with that message.
    sent: dict[int, tuple[Chip, ...]] = field(default_factory=dict)
    # Entry id -> when it was first shown.
    times: dict[int, int] = field(default_factory=dict)
    # Entries in the last save, so an unchanged chat is not saved again.
    saved_count: int = -1
    # The folder the assistant worked in when the conversation got its id.
    folder: str = ""

    def entries(self) -> list[Shown]:
        """Every entry as the panel draws it, kept ones first."""
        found: list[Shown] = list(self.replayed)
        entry: Entry
        for entry in self.transcript.entries:
            item: Shown | None = shown(entry)
            if item is None:
                continue
            if item.kind in ("user", "text"):
                item.time = self.times.setdefault(item.id, now())
            if item.kind == "user":
                item.chips = self.sent.get(item.id, ())
            found.append(item)
        return found

    def keep(self, provider: str) -> SavedChat | None:
        """The chat as History should keep it now; None when the user said nothing in it or nothing changed."""
        kept: list[JsonObject] = []
        spoken: bool = False
        entry: Shown
        for entry in self.entries():
            kept.append(settled(entry))
            spoken = spoken or entry.kind == "user"
        if not spoken or (self.id and len(kept) == self.saved_count):
            return None
        if not self.id:
            self.id = new_id()
        self.saved_count = len(kept)
        return SavedChat(self.id, provider, self.session_id, title(kept), now(), kept, self.folder)

    @staticmethod
    def reopened(saved: SavedChat, transcript: Transcript) -> Conversation:
        """A kept chat on screen again: its entries get ids below zero, and new ones follow from the transcript."""
        conversation: Conversation = Conversation(transcript, saved.id, saved.session_id, folder=saved.folder)
        data: JsonObject
        for data in saved.entries:
            entry: Shown | None = restored(data, -(len(conversation.replayed) + 1))
            if entry is not None:
                conversation.replayed.append(entry)
        conversation.saved_count = len(conversation.replayed)
        return conversation
