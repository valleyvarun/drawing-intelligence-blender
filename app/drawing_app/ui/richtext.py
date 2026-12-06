"""A reply's Markdown, read and laid out for the chat panel: enough of it for chat replies.

Paragraphs, headings, lists, fenced code, and inline bold, italic, code, and links, as the Crayon plug-in's
Agent tab reads them. Pure Python, without Blender: the caller gives the function that measures text.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal, TypeAlias

BlockKind: TypeAlias = Literal["paragraph", "heading", "item", "code"]
# Width of a text in UI units: the text, its size, and whether it is in the fixed-width font.
Measure: TypeAlias = Callable[[str, float, bool], float]

# Sizes and spacing, in UI units, after the Agent tab's style sheet.
TEXT: float = 13.0
LINE: float = 20.0
HEADING_LINE: float = 18.0
CODE: float = 12.0
CODE_LINE: float = 18.0
PARAGRAPH_GAP: float = 8.0
HEADING_BEFORE: float = 12.0
HEADING_AFTER: float = 4.0
ITEM_GAP: float = 2.0
# A list's text starts this far in; its bullet or number sits in the gutter.
INDENT: float = 18.0
MARKER_GAP: float = 6.0
# Room around a block of code, and beside a piece of inline code.
CODE_PAD_X: float = 11.0
CODE_PAD_Y: float = 9.0
CODE_RADIUS: float = 10.0
INLINE_PAD: float = 3.0

_HEADING: re.Pattern[str] = re.compile(r"^(#{1,6})\s+(.*)$")
_ITEM: re.Pattern[str] = re.compile(r"^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$")
_CODE: re.Pattern[str] = re.compile(r"`([^`]+)`")
_BOLD: re.Pattern[str] = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC: re.Pattern[str] = re.compile(r"(^|[\s(])\*([^*\s][^*]*)\*(?=[\s).,;:!?]|$)")
_LINK: re.Pattern[str] = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
# A word with the spaces after it, or spaces on their own.
_WORD: re.Pattern[str] = re.compile(r"\S+[ \t]*|[ \t]+")


@dataclass(frozen=True)
class Span:
    """A run of text in one style."""

    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    # Where a link leads; empty for plain text.
    link: str = ""


@dataclass(frozen=True)
class Block:
    """A paragraph, a heading, a list item, or a block of code."""

    kind: BlockKind
    spans: tuple[Span, ...]
    # A list item's bullet or number, and which list it belongs to.
    marker: str = ""
    group: int = 0


@dataclass(frozen=True)
class Run:
    """A piece of text on one line. `y` is the top of its line, measured down from the top of the layout."""

    x: float
    y: float
    height: float
    width: float
    text: str
    size: float = TEXT
    bold: bool = False
    italic: bool = False
    mono: bool = False
    link: str = ""
    # Inline code: drawn on a small box, with room at both ends.
    boxed: bool = False
    # A list item's bullet or number.
    marker: bool = False


@dataclass(frozen=True)
class Box:
    """The background of a block of code."""

    x: float
    y: float
    w: float
    h: float


@dataclass
class Layout:
    """Text laid out within a width: its runs and boxes, and how much room they take."""

    width: float = 0.0
    height: float = 0.0
    runs: list[Run] = field(default_factory=list)
    boxes: list[Box] = field(default_factory=list)


def _inline(source: str, start: int, end: int, bold: bool, italic: bool, link: str, found: list[Span]) -> None:
    """Read source[start:end]: whichever of code, bold, italic, or a link comes first is read, then the rest."""
    position: int = start
    while position < end:
        code: re.Match[str] | None = _CODE.search(source, position, end)
        strong: re.Match[str] | None = None if bold else _BOLD.search(source, position, end)
        leaning: re.Match[str] | None = None if italic else _ITALIC.search(source, position, end)
        linked: re.Match[str] | None = None if link else _LINK.search(source, position, end)
        first: int = end
        kind: str = ""
        if code is not None and code.start() < first:
            first, kind = code.start(), "code"
        if strong is not None and strong.start() < first:
            first, kind = strong.start(), "bold"
        # Italic's own star comes after the space or bracket the pattern needs before it.
        if leaning is not None and leaning.start(2) - 1 < first:
            first, kind = leaning.start(2) - 1, "italic"
        if linked is not None and linked.start() < first:
            first, kind = linked.start(), "link"
        if first > position:
            found.append(Span(source[position:first], bold, italic, False, link))
        if kind == "code" and code is not None:
            found.append(Span(code.group(1), bold, italic, True, link))
            position = code.end()
        elif kind == "bold" and strong is not None:
            _inline(source, strong.start(1), strong.end(1), True, italic, link, found)
            position = strong.end()
        elif kind == "italic" and leaning is not None:
            _inline(source, leaning.start(2), leaning.end(2), bold, True, link, found)
            position = leaning.end()
        elif kind == "link" and linked is not None:
            _inline(source, linked.start(1), linked.end(1), bold, italic, linked.group(2), found)
            position = linked.end()
        else:
            position = end


def inline(source: str) -> tuple[Span, ...]:
    """A line's text as spans: `code`, **bold**, *italic*, and [links](https://…)."""
    found: list[Span] = []
    _inline(source, 0, len(source), False, False, "", found)
    return tuple(found)


def parse(source: str) -> list[Block]:
    """A reply's blocks, in order."""
    blocks: list[Block] = []
    group: int = 0
    index: int
    part: str
    for index, part in enumerate(source.split("```")):
        if index % 2 == 1:
            # Inside a code fence: the first line names the language.
            newline: int = part.find("\n")
            code: str = part[newline + 1 :] if newline >= 0 else ""
            if code.endswith("\n"):
                code = code[:-1]
            if code:
                blocks.append(Block("code", (Span(code, code=True),)))
            continue
        paragraph: list[Span] = []
        # The list being read: "" (none), "bullets", or "numbers"; and the next number.
        listing: str = ""
        number: int = 0
        line: str
        for line in part.split("\n"):
            if not line.strip():
                if paragraph:
                    blocks.append(Block("paragraph", tuple(paragraph)))
                    paragraph = []
                listing = ""
                continue
            heading: re.Match[str] | None = _HEADING.match(line)
            item: re.Match[str] | None = _ITEM.match(line) if heading is None else None
            if heading is not None or item is not None:
                if paragraph:
                    blocks.append(Block("paragraph", tuple(paragraph)))
                    paragraph = []
            if heading is not None:
                listing = ""
                blocks.append(Block("heading", inline(heading.group(2))))
            elif item is not None:
                kind: str = "numbers" if item.group(1) else "bullets"
                if listing != kind:
                    listing = kind
                    group += 1
                    number = 0
                number += 1
                marker: str = f"{number}." if kind == "numbers" else "•"
                blocks.append(Block("item", inline(item.group(2)), marker, group))
            else:
                listing = ""
                if paragraph:
                    # Lines of one paragraph stay on their own lines.
                    paragraph.append(Span("\n"))
                paragraph.extend(inline(line))
        if paragraph:
            blocks.append(Block("paragraph", tuple(paragraph)))
    return blocks


def _fit(text: str, width: float, size: float, mono: bool, measure: Measure) -> int:
    """How many characters of `text` fit `width`: at least one."""
    low: int = 1
    high: int = len(text)
    while low < high:
        middle: int = (low + high + 1) // 2
        if measure(text[:middle], size, mono) <= width:
            low = middle
        else:
            high = middle - 1
    return low


def _flow(
    spans: Sequence[Span],
    left: float,
    top: float,
    width: float,
    line: float,
    size: float,
    measure: Measure,
    layout: Layout,
    bold: bool = False,
) -> float:
    """Lay spans out as wrapped lines from `top` down, starting `left` in; returns the height they take."""
    room: float = max(20.0, width)
    x: float = 0.0
    row: int = 0
    # The run being built on this line: its start, its text, and the span it comes from.
    start: float = 0.0
    text: str = ""
    owner: Span | None = None

    def flush() -> None:
        nonlocal text, owner
        # Spaces at the end of a run take room but are not drawn.
        shown: str = text.rstrip()
        if owner is not None and shown:
            mono: bool = owner.code
            pad: float = INLINE_PAD if mono else 0.0
            extent: float = measure(shown, CODE if mono else size, mono) + 2.0 * pad
            layout.runs.append(
                Run(
                    left + start,
                    top + row * line,
                    line,
                    extent,
                    shown,
                    CODE if mono else size,
                    bold or owner.bold,
                    owner.italic,
                    mono,
                    owner.link,
                    mono,
                )
            )
            layout.width = max(layout.width, left + start + extent)
        text = ""
        owner = None

    # The words in order: each with its span, and whether a line break written in the text comes before it.
    words: list[tuple[str, Span, bool]] = []
    span: Span
    for span in spans:
        piece: str
        index: int
        for index, piece in enumerate(span.text.split("\n") if span.text else ()):
            broken: bool = index > 0
            match: re.Match[str]
            for match in _WORD.finditer(piece):
                words.append((match.group(0), span, broken))
                broken = False
            if broken:
                # A written line with nothing on it still takes its row.
                words.append(("", span, True))

    def joined(position: int) -> tuple[float, int]:
        """Room for the word at `position` with the words written straight after it, and the last of them.

        "guide" at the end of a link and the full stop after it are one word to the reader, though two spans.
        """
        total: float = 0.0
        end: int = position
        while True:
            entry: tuple[str, Span, bool] = words[end]
            fixed: bool = entry[1].code
            more: bool = (
                end + 1 < len(words)
                and not words[end + 1][2]
                and bool(words[end + 1][0].strip())
                and not entry[0][-1:].isspace()
            )
            shown: str = entry[0] if more else entry[0].rstrip()
            total += measure(shown, CODE if fixed else size, fixed) + (2.0 * INLINE_PAD if fixed else 0.0)
            if not more:
                return total, end
            end += 1

    # Words up to here were found to fit on a line with the word they follow.
    kept: int = -1
    last: int
    position: int
    word: str
    for position, (word, span, broken) in enumerate(words):
        if broken:
            flush()
            x = 0.0
            row += 1
        mono: bool = span.code
        scale: float = CODE if mono else size
        pad: float = INLINE_PAD if mono else 0.0
        bare: str = word.rstrip()
        if not bare and x <= 0.0:
            # No spaces at the start of a line.
            continue
        if position > kept:
            needed: float
            needed, last = joined(position)
            if needed <= room:
                kept = last
            else:
                # Too long for any line: each of its words finds its own place.
                needed = measure(bare, scale, mono) + 2.0 * pad
            if x > 0.0 and bare and x + needed > room:
                flush()
                x = 0.0
                row += 1
        # A word wider than a whole line is cut where the line ends.
        while bare and measure(bare, scale, mono) + 2.0 * pad > room and len(bare) > 1:
            cut: int = _fit(bare, room - 2.0 * pad, scale, mono, measure)
            flush()
            start, text, owner = 0.0, bare[:cut], span
            flush()
            row += 1
            x = 0.0
            bare = bare[cut:]
            word = word[cut:]
        if owner is not span:
            flush()
            start = x
            owner = span
            x += 2.0 * pad
        text += word
        x += measure(word, scale, mono)
    flush()
    return (row + 1) * line


def layout(blocks: Sequence[Block], width: float, measure: Measure) -> Layout:
    """Lay a reply's blocks out within `width`."""
    result: Layout = Layout()
    top: float = 0.0
    # The room the block before asks for after itself; lists keep their items closer together.
    after: float = 0.0
    previous: Block | None = None
    block: Block
    for block in blocks:
        before: float = HEADING_BEFORE if block.kind == "heading" else 0.0
        if previous is not None:
            if block.kind == "item" and previous.kind == "item" and block.group == previous.group:
                top += ITEM_GAP
            else:
                top += max(after, before)
        if block.kind == "code":
            source: str = block.spans[0].text if block.spans else ""
            inner: float = max(20.0, width - 2.0 * CODE_PAD_X)
            rows: list[str] = []
            row: str
            for row in source.split("\n"):
                # Long lines wrap where they must: the panel has no sideways scrolling.
                while row and measure(row, CODE, True) > inner and len(row) > 1:
                    cut: int = _fit(row, inner, CODE, True, measure)
                    rows.append(row[:cut])
                    row = row[cut:]
                rows.append(row)
            height: float = len(rows) * CODE_LINE + 2.0 * CODE_PAD_Y
            result.boxes.append(Box(0.0, top, width, height))
            index: int
            for index, row in enumerate(rows):
                if row:
                    result.runs.append(
                        Run(
                            CODE_PAD_X,
                            top + CODE_PAD_Y + index * CODE_LINE,
                            CODE_LINE,
                            measure(row, CODE, True),
                            row,
                            CODE,
                            mono=True,
                        )
                    )
            result.width = max(result.width, width)
            top += height
            after = PARAGRAPH_GAP
        elif block.kind == "heading":
            top += _flow(block.spans, 0.0, top, width, HEADING_LINE, TEXT, measure, result, bold=True)
            after = HEADING_AFTER
        elif block.kind == "item":
            extent: float = measure(block.marker, TEXT, False)
            result.runs.append(
                Run(max(0.0, INDENT - MARKER_GAP - extent), top, LINE, extent, block.marker, TEXT, marker=True)
            )
            top += _flow(block.spans, INDENT, top, width - INDENT, LINE, TEXT, measure, result)
            after = PARAGRAPH_GAP
        else:
            top += _flow(block.spans, 0.0, top, width, LINE, TEXT, measure, result)
            after = PARAGRAPH_GAP
        previous = block
    result.height = top
    return result


def plain(blocks: Sequence[Block]) -> str:
    """The text of blocks without their marks, as a short preview."""
    parts: list[str] = []
    block: Block
    for block in blocks:
        text: str = ""
        span: Span
        for span in block.spans:
            text += span.text
        parts.append((block.marker + " " if block.marker else "") + text)
    return "\n".join(parts)
