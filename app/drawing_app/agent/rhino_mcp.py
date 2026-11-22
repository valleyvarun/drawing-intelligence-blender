"""McNeel's Rhino MCP server for the chat: where its router is, which tools need no approval, and what Claude is told.

The "Rhino-MCP-Platform" package, installed with Rhino's PackageManager, brings `rhino-mcp-router.exe`: an
MCP server over stdio that reaches every running Rhino whose MCP server was started (Rhino's MCPStart
command, or the plug-in's "Load MCP server at startup" option) and can start a Rhino itself. This module
only finds the router; rhino_server.py runs it for Claude Code and aims its calls at the syncing Rhino.
"""

from __future__ import annotations

import os
import platform
import re
import sys
from pathlib import Path
from typing import TypeAlias

# MCP server name, as in McNeel's own setup: Claude sees its tools as mcp__rhino__<tool>.
SERVER: str = "rhino"
PACKAGE: str = "Rhino-MCP-Platform"
ROUTER: str = "rhino-mcp-router.exe"
# Names the router, or a stand-in script for development and tests; "off" leaves Rhino out of the chat.
OVERRIDE: str = "DRAWING_RHINO_MCP"
# The Rhino the router starts when none is running, unless told otherwise.
DEFAULT_RHINO: int = 8
# Tools that only look, or only change what Rhino shows and selects, as the app's own view tools do.
# Everything else (scripts, commands, files, Grasshopper edits) asks the user first.
OPEN_TOOLS: tuple[str, ...] = (
    "list_slots",
    "get_context",
    "list_objects",
    "get_selection",
    "get_commands",
    "get_viewport_image",
    "set_camera",
    "zoom_to_object",
    "zoom_to_layer",
    "set_selection",
    "g1_get_canvas_graph",
    "g1_describe_component",
    "g1_search_components",
)
# ask_user shows its questions in Rhino's own AI panel; this chat's user is not looking there.
HIDDEN_TOOLS: tuple[str, ...] = ("ask_user",)

PROMPT: str = """Rhino. The `rhino` MCP tools control Rhino (McNeel's Rhino MCP). The user can have a Rhino model \
live-synced into this drawing: it is shown in the "Rhino" group, with a sub-group per Rhino layer, and follows \
every change made in Rhino. The sync goes one way, so build and change the model in Rhino, never its copies here.
- Before working in Rhino, call rhino_sync_info (a blender tool): it says whether the sync is live and which Rhino \
document it comes from. While it is live, rhino tools act on that Rhino whenever you leave out `slot`, so leave it \
out; do not touch another Rhino unless the user asks. If a rhino tool answers that Rhino's MCP server is not \
running there, pass that on to the user and stop. If nothing is syncing and list_slots shows several Rhinos, ask \
the user which one to work in; if it shows none, the user's Rhino has not started its MCP server (the MCPStart \
command there), so say that instead of letting a new Rhino open.
- To build from a sketch, look at it with viewport_screenshot and read it with stroke_paths, which gives each \
stroke's centre line as points in metres. Hand-drawn lines wobble: build the clean geometry they stand for \
(straight edges, true arcs, closed profiles, right angles where meant) at the sketch's position and size. \
object_info gives a synced object's Rhino id, to find the same object in Rhino.
- Rhino and the drawing share one origin and the same axes (Z up), but positions here are metres and Rhino uses \
its document's model units. In run_python, convert inside the script: \
`s = Rhino.RhinoMath.UnitScale(Rhino.UnitSystem.Meters, __rhino_doc__.ModelUnitSystem)`, then multiply every \
coordinate and length by `s`. Work on `__rhino_doc__` with RhinoCommon and redraw its views at the end.
- Scripts and commands that change Rhino ask the user first, so do the work in few, complete scripts, and start \
each script with a one-line comment that says what it does: the user reads it when asked.
- While the sync is live, what you make in Rhino appears here within a second or two: check it against the sketch \
with viewport_screenshot. If the sync is not live, the result stays in Rhino; say so, and that play in Rhino's \
Drawing Intelligence panel shows it here.
- Leave the user's strokes in place unless asked to remove them."""

MISSING_PROMPT: str = """Rhino. McNeel's Rhino MCP was not found on this computer, so unless other Rhino tools are \
available to you, you cannot change Rhino. If the user asks for work in Rhino, tell them to install the \
"Rhino-MCP-Platform" package with Rhino's PackageManager command, then start a new chat here."""

# A router and the Rhino version whose package folder holds it.
Found: TypeAlias = tuple[tuple[int, ...], tuple[int, ...], Path]


def _numbers(name: str) -> tuple[int, ...]:
    """Version numbers in a folder name such as 8.0 or 0.4.0; empty when it is not a version."""
    if not re.fullmatch(r"\d+(?:\.\d+)*", name):
        return ()
    numbers: list[int] = []
    part: str
    for part in name.split("."):
        numbers.append(int(part))
    return tuple(numbers)


def _folders() -> tuple[str, ...]:
    """Router folders to try: this computer's processor first, then x64, which ARM computers also run."""
    native: str = "win-arm64" if platform.machine().lower() in ("arm64", "aarch64") else "win-x64"
    return (native,) if native == "win-x64" else (native, "win-x64")


def _router(version: Path) -> Path | None:
    folder: str
    for folder in _folders():
        candidate: Path = version / "router" / folder / ROUTER
        if candidate.is_file():
            return candidate
    return None


def _installed(package: Path) -> tuple[tuple[int, ...], Path] | None:
    """The router of the package version Rhino uses: the one its manifest names, else the newest."""
    versions: list[tuple[tuple[int, ...], Path]] = []
    try:
        current: str = (package / "manifest.txt").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        current = ""
    named: Path | None = _router(package / current) if _numbers(current) else None
    if named is not None:
        return _numbers(current), named
    try:
        folders: list[Path] = sorted(package.iterdir())
    except OSError:
        return None
    folder: Path
    for folder in folders:
        numbers: tuple[int, ...] = _numbers(folder.name)
        router: Path | None = _router(folder) if numbers else None
        if router is not None:
            versions.append((numbers, router))
    return max(versions) if versions else None


def _preference(item: Found) -> tuple[bool, tuple[int, ...], tuple[int, ...]]:
    """Rhino 8's package first, as McNeel's setup uses it; otherwise the newest Rhino, then the newest package."""
    return item[0][:1] == (DEFAULT_RHINO,), item[0], item[1]


def find() -> list[str] | None:
    """Command that starts the Rhino MCP router; None when the package is not installed (or it is switched off)."""
    chosen: str = os.environ.get(OVERRIDE, "").strip()
    if chosen.lower() == "off":
        return None
    if chosen:
        path: Path = Path(chosen).expanduser()
        if not path.is_file():
            return None
        return [sys.executable, "-I", str(path)] if path.suffix.lower() == ".py" else [str(path)]
    roaming: str = os.environ.get("APPDATA", "")
    if sys.platform != "win32" or not roaming:
        return None
    found: list[Found] = []
    try:
        releases: list[Path] = sorted(Path(roaming, "McNeel", "Rhinoceros", "packages").iterdir())
    except OSError:
        return None
    release: Path
    for release in releases:
        rhino: tuple[int, ...] = _numbers(release.name)
        installed: tuple[tuple[int, ...], Path] | None = _installed(release / PACKAGE) if rhino else None
        if installed is not None:
            found.append((rhino, installed[0], installed[1]))
    if not found:
        return None
    best: Found = max(found, key=_preference)
    command: list[str] = [str(best[2])]
    if best[0][0] != DEFAULT_RHINO:
        # Only another Rhino has the package: the router starts that one when none is running.
        command += ["-v", str(best[0][0])]
    return command


def allowed_tools() -> list[str]:
    names: list[str] = []
    name: str
    for name in OPEN_TOOLS:
        names.append(f"mcp__{SERVER}__{name}")
    return names


def hidden_tools() -> list[str]:
    names: list[str] = []
    name: str
    for name in HIDDEN_TOOLS:
        names.append(f"mcp__{SERVER}__{name}")
    return names
