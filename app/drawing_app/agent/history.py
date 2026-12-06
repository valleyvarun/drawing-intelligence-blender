"""Chats kept for the panel's History: one JSON file per conversation.

A kept chat holds its entries as the panel showed them and the assistant's own id for the conversation
(Claude Code's session id, Codex's thread id, Antigravity's session id), so opening it shows it again and
the next message carries it on. Pure Python, without Blender.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .transcript import JsonObject, items, mapping, text

# Ids name files: letters, digits, and dashes only.
_ID: re.Pattern[str] = re.compile(r"[A-Za-z0-9-]{1,64}")
TITLE_LIMIT: int = 80
UNTITLED: str = "Conversation"


@dataclass
class SavedChat:
    """A conversation as it is kept on disk."""

    id: str
    provider: str
    # The assistant's own id for the conversation; empty when it never gave one.
    session_id: str = ""
    title: str = ""
    # When it was last saved, in milliseconds since 1970.
    updated: int = 0
    entries: list[JsonObject] = field(default_factory=list)
    # The folder the assistant worked in; Claude Code finds a conversation again only from there.
    folder: str = ""


@dataclass(frozen=True)
class Listed:
    """A kept conversation as the History list names it."""

    id: str
    title: str
    updated: int
    provider: str


def now() -> int:
    """The time in milliseconds since 1970."""
    return int(time.time() * 1000)


def new_id() -> str:
    """An id for a conversation saved for the first time; it sorts by when the chat was started."""
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def valid(identifier: str) -> bool:
    return _ID.fullmatch(identifier) is not None


def title(entries: Sequence[JsonObject]) -> str:
    """What History calls a chat: the first thing the user said, on one line and cut to length."""
    said: str = ""
    entry: JsonObject
    for entry in entries:
        if entry.get("kind") == "user":
            said = text(entry.get("text"))
            break
    line: str = " ".join(said.split())
    if not line:
        return UNTITLED
    return line if len(line) <= TITLE_LIMIT else line[: TITLE_LIMIT - 1].rstrip() + "…"


def _listed(item: Listed) -> int:
    return item.updated


class History:
    """The kept conversations of one folder."""

    def __init__(self, folder: Path, providers: Sequence[str]) -> None:
        self.folder: Path = folder
        # A file naming any other assistant is read as the first one's.
        self._providers: tuple[str, ...] = tuple(providers)
        # The list, until something is saved.
        self._listed: list[Listed] | None = None

    def save(self, chat: SavedChat) -> None:
        """Write a conversation over its earlier copy. A full disk or a locked file only loses this save."""
        if not valid(chat.id):
            return
        document: JsonObject = {
            "id": chat.id,
            "provider": chat.provider,
            "sessionId": chat.session_id,
            "title": chat.title,
            "updated": chat.updated,
            "folder": chat.folder,
            "entries": chat.entries,
        }
        path: Path = self.folder / (chat.id + ".json")
        temporary: Path = self.folder / f"{chat.id}-{os.getpid()}.tmp"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        except OSError:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        self._listed = None

    def load(self, identifier: str) -> SavedChat | None:
        """A kept conversation; None when there is none with this id or its file cannot be read."""
        if not valid(identifier):
            return None
        path: Path = self.folder / (identifier + ".json")
        try:
            decoded: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        data: JsonObject = mapping(decoded)
        if data.get("id") != identifier:
            return None
        provider: str = text(data.get("provider"))
        if provider not in self._providers:
            provider = self._providers[0] if self._providers else provider
        updated: object = data.get("updated")
        entries: list[JsonObject] = []
        entry: object
        for entry in items(data.get("entries")):
            if isinstance(entry, dict) and entry:
                entries.append(entry)
        return SavedChat(
            identifier,
            provider,
            text(data.get("sessionId")),
            text(data.get("title")),
            int(updated) if isinstance(updated, (int, float)) and not isinstance(updated, bool) else 0,
            entries,
            text(data.get("folder")),
        )

    def chats(self) -> list[Listed]:
        """Every kept conversation, newest first."""
        if self._listed is None:
            found: list[Listed] = []
            try:
                paths: list[Path] = sorted(self.folder.glob("*.json"))
            except OSError:
                paths = []
            path: Path
            for path in paths:
                chat: SavedChat | None = self.load(path.stem)
                if chat is not None:
                    found.append(Listed(chat.id, chat.title or UNTITLED, chat.updated, chat.provider))
            found.sort(key=_listed, reverse=True)
            self._listed = found
        return list(self._listed)
