"""Live sync from Rhino: the receiving side of the Rhino plug-in (rhino/ at the repository root).

    Rhino plug-in ── local TCP + token ── agent/bridge.py (main-thread pump) ── runner.handle ── here

The plug-in sends only what changed in the Rhino document (`rhino_sync`) and keeps one `rhino_wait`
request open, which is answered when this application needs something sent again. `payload.py` decodes
and checks the requests without Blender; `scene.py` keeps the synced objects. `rhino_link` tells the
chat's Rhino MCP server which Rhino is syncing, so Claude works in that one.
"""

from __future__ import annotations

from typing import Any

from ..core.blender import bpy
from . import scene
from .payload import JsonObject, PayloadError, decode

__all__ = ["PayloadError", "handle", "register", "unregister"]


def handle(method: str, params: JsonObject) -> JsonObject:
    """Bridge requests from the Rhino plug-in, on Blender's main thread."""
    if method == "rhino_sync":
        return scene.apply(decode(params))
    if method == "rhino_wait":
        session: object = params.get("session")
        return scene.wait(session if isinstance(session, str) else "")
    if method == "rhino_link":
        # Asked by the chat's Rhino MCP server (agent/rhino_server.py): which Rhino is syncing.
        status: scene.Status = scene.status()
        return {"live": status.live, "process": status.process, "document": status.source}
    raise ValueError(f"Unknown bridge method: {method}")


@bpy.app.handlers.persistent
def _history_post(_scene: Any) -> None:
    scene.verify()


@bpy.app.handlers.persistent
def _load_post(_unused: Any) -> None:
    scene.scene_replaced()


def register() -> None:
    handlers: Any
    for handlers in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if _history_post not in handlers:
            handlers.append(_history_post)
    if _load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_load_post)


def unregister() -> None:
    handlers: Any
    for handlers in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if _history_post in handlers:
            handlers.remove(_history_post)
    if _load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_load_post)
