"""Rhino tools: what an agent that also works in Rhino needs to know about the live sync."""

from __future__ import annotations

from .registry import JsonObject, tool

POSITIONS: str = (
    "Rhino and the drawing share one origin and the same axes (Z up). "
    "Positions here are metres; Rhino uses its document's model units."
)
START: str = (
    "The user starts the sync in Rhino: the play button of the DrawingIntelligence panel, "
    "or the DrawingIntelligenceSync command."
)


@tool(read_only=True)
def rhino_sync_info() -> JsonObject:
    """Describe the live sync from Rhino: whether it runs, which Rhino it comes from, and how positions map.

    While the sync runs, the Rhino document is shown in the "Rhino" group, with a sub-group per Rhino
    layer, and follows every change made in Rhino. It goes one way: change the model in Rhino, not its
    copies here. With several Rhinos open, the process id tells which one syncs. Call this before
    working in Rhino, and again to see that a change made there has arrived.
    """
    from ..rhino import scene

    status: scene.Status = scene.status()
    info: JsonObject = {"live": status.live}
    if status.live:
        info["document"] = status.source or "(unnamed)"
        if status.process:
            info["rhino_process_id"] = status.process
        if status.age is not None:
            info["seconds_since_update"] = round(status.age, 1)
    info["objects"] = status.objects
    info["group"] = scene.ROOT_NAME
    info["positions"] = POSITIONS
    if not status.live:
        info["start"] = START
    return info
