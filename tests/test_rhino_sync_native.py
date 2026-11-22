"""Rhino live sync inside a real Blender (background mode): objects, layers, colours, and what is asked again."""

from __future__ import annotations

import base64
import os
import socket
import struct
import subprocess
import sys
from typing import Any

from drawing_app import api, rhino
from drawing_app.agent.bridge import Caller, Pending
from drawing_app.core.blender import bpy
from drawing_app.core.state import get_state
from drawing_app.rhino import scene
from drawing_app.tools import layers

JsonObject = dict[str, object]

# A unit cube: 8 vertices, 12 triangles, and its 12 edges as lines.
CUBE: tuple[tuple[float, float, float], ...] = (
    (0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)
)  # fmt: skip
CUBE_FACES: tuple[int, ...] = (
    0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5, 2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7
)  # fmt: skip
CUBE_EDGES: tuple[int, ...] = (0, 1, 1, 2, 2, 3, 3, 0, 4, 5, 5, 6, 6, 7, 7, 4, 0, 4, 1, 5, 2, 6, 3, 7)


def floats(values: list[float]) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}f", *values)).decode("ascii")


def integers(values: tuple[int, ...]) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}i", *values)).decode("ascii")


def shorts(values: tuple[int, ...]) -> str:
    return base64.b64encode(struct.pack(f"<{len(values)}H", *values)).decode("ascii")


def cube(key: str, digest: str, size: float = 1.0, offset: float = 0.0, **extra: object) -> JsonObject:
    coordinates: list[float] = []
    normals: list[float] = []
    corner: tuple[float, float, float]
    for corner in CUBE:
        coordinates.extend((corner[0] * size + offset, corner[1] * size, corner[2] * size))
        normals.extend((0.0, 0.0, 1.0))
    mesh: JsonObject = {
        "key": key,
        "hash": digest,
        "v": floats(coordinates),
        "n": floats(normals),
        "f": integers(CUBE_FACES),
        "e": integers(CUBE_EDGES),
    }
    mesh.update(extra)
    return mesh


def sync(session: str = "s1", **params: object) -> JsonObject:
    request: JsonObject = {"session": session}
    request.update(params)
    return rhino.handle("rhino_sync", request)


def synced(identifier: str) -> Any:
    obj: Any
    for obj in bpy.data.objects:
        if obj.get(scene.RHINO_ID) == identifier:
            return obj
    return None


def group_path(obj: Any) -> list[str]:
    """Names of the groups above an object, outermost first."""
    names: list[str] = []
    collection: Any = obj.users_collection[0]
    while collection is not None:
        names.insert(0, str(collection.name))
        parent: Any = None
        candidate: Any
        for candidate in bpy.data.collections:
            if collection.name in candidate.children:
                parent = candidate
                break
        collection = parent
    return names


def waiting(session: str = "s1") -> bool:
    try:
        rhino.handle("rhino_wait", {"session": session})
    except Pending:
        return True
    return False


def main() -> None:
    red: list[float] = [1.0, 0.0, 0.0, 1.0]
    glass: list[float] = [0.2, 0.4, 0.8, 0.5]

    # --- 1) A FULL SYNC: TWO OBJECTS ON NESTED LAYERS ---
    reply: JsonObject = sync(
        begin=True,
        source="house.3dm",
        meshes=[cube("a", "ma1"), cube("b", "mb1", offset=3.0)],
        objects=[
            {"id": "a", "hash": "oa1", "name": "Wall", "layer": "Walls::Brick", "colors": [red]},
            {"id": "b", "hash": "ob1", "name": "Window", "layer": "Walls::Glass", "colors": [glass]},
        ],
    )
    assert reply == {"objects": 2}, reply
    reply = sync(end=True, commit=True)
    assert reply == {"objects": 2}, reply
    wall: Any = synced("a")
    window: Any = synced("b")
    assert wall is not None and window is not None
    assert wall.name == "Wall" and window.name == "Window"
    assert group_path(wall) == ["Rhino", "Walls", "Brick"], group_path(wall)
    assert group_path(window) == ["Rhino", "Walls", "Glass"], group_path(window)
    assert (len(wall.data.vertices), len(wall.data.polygons)) == (8, 12)
    # Twelve lines sent, all of them cube edges; the faces add their six diagonals.
    assert len(wall.data.edges) == 18, len(wall.data.edges)
    assert wall.data.has_custom_normals
    assert not wall.show_wire and not wall.show_all_edges
    assert abs(float(window.data.vertices[0].co.x) - 3.0) < 1e-6
    wall_material: Any = wall.data.materials[0]
    assert wall_material.name == "Rhino FF0000FF", wall_material.name
    assert tuple(round(float(value), 4) for value in wall_material.diffuse_color) == (1.0, 0.0, 0.0, 1.0)
    glass_material: Any = window.data.materials[0]
    # sRGB 0.2 is linear 0.0331; alpha is kept as sent.
    assert abs(float(glass_material.diffuse_color[0]) - 0.0331) < 1e-3 and float(glass_material.diffuse_color[3]) == 0.5
    assert glass_material.surface_render_method == "DITHERED"
    # The Rhino group and its layers are drawing groups in Clayers.
    rows: list[str] = [row.name for row in layers.layer_rows(bpy.context)]
    assert rows.index("Rhino") < rows.index("Walls") < rows.index("Brick") < rows.index("Wall"), rows
    assert get_state().status == "Rhino: 2 objects synced", get_state().status
    assert waiting()
    # What an agent is told: the sync is live, where it comes from, and which objects are Rhino's.
    status: scene.Status = scene.status()
    assert (status.live, status.source, status.objects, status.process) == (True, "house.3dm", 2, 0), status
    told: JsonObject = api.rhino_sync_info()
    assert (told["live"], told["document"], told["objects"], told["group"]) == (True, "house.3dm", 2, "Rhino"), told
    # A request made in-process has no connection to tell a Rhino by.
    assert "rhino_process_id" not in told and "start" not in told and float(str(told["seconds_since_update"])) < 60.0
    described: JsonObject = api.object_info("Wall")
    assert described["kind"] == "rhino" and described["rhino"] == {"id": "a", "layer": "Walls::Brick"}, described
    assert api.scene_info()["rhino_sync"] == {"live": True, "objects": 2}

    # --- 2) GEOMETRY ALONE, THEN ATTRIBUTES ALONE ---
    sync(meshes=[cube("a", "ma2", size=2.0)], commit=True)
    assert synced("a") == wall and abs(float(wall.data.vertices[6].co.z) - 2.0) < 1e-6
    assert wall.data.materials[0] == wall_material, "a geometry update keeps the colour"
    sync(objects=[{"id": "a", "hash": "oa2", "name": "Wall", "layer": "Roof", "colors": [red]}], commit=True)
    assert group_path(wall) == ["Rhino", "Roof"], group_path(wall)
    # Brick is empty and was removed; Glass still holds the window.
    names: set[str] = {str(collection.name) for collection in bpy.data.collections}
    assert "Brick" not in names and {"Walls", "Glass", "Roof"} <= names, names
    # A colour shared with another object reuses its material.
    sync(objects=[{"id": "b", "hash": "ob2", "name": "Window", "layer": "Walls::Glass", "colors": [red]}])
    assert window.data.materials[0] == wall_material
    # A name given in the app stays until Rhino renames the object.
    wall.name = "My wall"
    sync(objects=[{"id": "a", "hash": "oa3", "name": "Wall", "layer": "Roof", "colors": [glass]}])
    assert synced("a").name == "My wall" and wall.data.materials[0] == glass_material
    sync(objects=[{"id": "a", "hash": "oa4", "name": "Gable", "layer": "Roof", "colors": [glass]}])
    assert synced("a").name == "Gable"

    # --- 3) BLOCK INSTANCES SHARE ONE MESH ---
    move: list[float] = [1, 0, 0, 10, 0, 1, 0, 20, 0, 0, 1, 30, 0, 0, 0, 1]
    turn: list[float] = [0, -1, 0, 0, 1, 0, 0, 0, 0, 0, 1, 5, 0, 0, 0, 1]
    sync(
        meshes=[cube("def:chair", "md1", slots=shorts((0,) * 6 + (1,) * 6), colors=[red, glass])],
        objects=[
            {"id": "i1", "hash": "oi1", "name": "Chair", "layer": "Furniture", "mesh": "def:chair", "matrix": move},
            {"id": "i2", "hash": "oi2", "name": "Chair", "layer": "Furniture", "mesh": "def:chair", "matrix": turn},
        ],
        commit=True,
    )
    first: Any = synced("i1")
    second: Any = synced("i2")
    assert first.data == second.data and first.data.users == 2
    assert [material.name for material in first.data.materials] == ["Rhino FF0000FF", "Rhino 3366CC80"]
    assert [polygon.material_index for polygon in first.data.polygons] == [0] * 6 + [1] * 6
    assert tuple(round(float(value), 5) for value in first.matrix_world.translation) == (10.0, 20.0, 30.0)
    corner: Any = second.matrix_world @ second.data.vertices[1].co
    assert tuple(round(float(value), 5) for value in corner) == (0.0, 1.0, 5.0), tuple(corner)
    # One instance removed: the shared mesh stays for the other.
    sync(remove=["i1"])
    assert synced("i1") is None and second.data.users == 1
    sync(remove=["i2"], remove_meshes=["def:chair"], commit=True)
    assert synced("i2") is None and "Furniture" not in {str(collection.name) for collection in bpy.data.collections}
    assert all(mesh.get(scene.RHINO_MESH) != "def:chair" for mesh in bpy.data.meshes)

    # --- 4) REMOVING AN ORDINARY OBJECT REMOVES ITS MESH ---
    sync(remove=["b"], commit=True)
    assert synced("b") is None and all(mesh.get(scene.RHINO_MESH) != "b" for mesh in bpy.data.meshes)
    assert scene.link().objects == {"a": "oa4"} and scene.link().meshes == {"a": "ma2"}

    # --- 5) WHAT THE APP LOSES IS ASKED FOR AGAIN ---
    assert waiting()
    bpy.data.objects.remove(synced("a"), do_unlink=True)
    scene.verify()
    reply = rhino.handle("rhino_wait", {"session": "s1"})
    assert reply == {"resend": {"objects": ["a"], "meshes": []}}, reply
    assert waiting(), "asked once"
    sync(objects=[{"id": "a", "hash": "oa4", "name": "Gable", "layer": "Roof", "colors": [glass]}])
    assert synced("a") is not None and synced("a").data.get(scene.RHINO_MESH) == "a"
    # Undo can bring back what a later sync removed: it is taken out again.
    ghost: Any = bpy.data.objects.new("Ghost", bpy.data.meshes.new("Ghost"))
    ghost[scene.RHINO_ID] = "gone"
    bpy.context.scene.collection.objects.link(ghost)
    scene.verify()
    assert synced("gone") is None and waiting()
    # Geometry sent for an object that was deleted here: its attributes are asked for too.
    bpy.data.objects.remove(synced("a"), do_unlink=True)
    sync(meshes=[cube("a", "ma3")])
    reply = rhino.handle("rhino_wait", {"session": "s1"})
    assert reply == {"resend": {"objects": ["a"], "meshes": []}}, reply
    sync(objects=[{"id": "a", "hash": "oa4", "name": "Gable", "layer": "Roof", "colors": [glass]}])
    # An object whose mesh is unknown asks for both.
    sync(objects=[{"id": "x", "hash": "ox1", "name": "Lost", "layer": "", "mesh": "def:lost", "matrix": move}])
    reply = rhino.handle("rhino_wait", {"session": "s1"})
    assert reply == {"resend": {"objects": ["x"], "meshes": ["def:lost"]}}, reply
    assert synced("x") is None

    # --- 6) THE SCENE'S UNIT SCALE ---
    bpy.context.scene.unit_settings.scale_length = 0.001
    sync(
        meshes=[cube("mm", "mm1")],
        objects=[
            {"id": "mm", "hash": "omm1", "name": "Millimetres", "layer": "", "colors": [red]},
            {"id": "i3", "hash": "oi3", "name": "Far", "layer": "", "mesh": "mm", "matrix": move},
        ],
    )
    scaled: Any = synced("mm")
    assert abs(float(scaled.data.vertices[6].co.z) - 1000.0) < 1e-3
    assert group_path(scaled) == ["Rhino"], group_path(scaled)
    assert tuple(round(float(value), 2) for value in synced("i3").matrix_world.translation) == (
        10000.0,
        20000.0,
        30000.0,
    )
    bpy.context.scene.unit_settings.scale_length = 1.0
    sync(remove=["mm", "i3"])
    assert synced("mm") is None and synced("i3") is None

    # --- 7) ANOTHER FULL SYNC DROPS WHAT IS NOT SENT AGAIN ---
    sync(
        begin=True,
        meshes=[cube("c", "mc1"), cube("g", "mg1")],
        objects=[
            {"id": "c", "hash": "oc1", "name": "New", "layer": "", "colors": [red]},
            {"id": "g", "hash": "og1", "name": "Gable", "layer": "", "colors": [red]},
        ],
    )
    assert synced("a") is not None, "old objects stay until the full sync ends"
    assert synced("g").name == "Gable.001", "the earlier object still holds the name"
    sync(end=True, commit=True)
    assert synced("a") is None and synced("c") is not None
    assert synced("g").name == "Gable", synced("g").name
    sync(remove=["g"])
    assert scene.link().objects == {"c": "oc1"} and "Roof" not in {str(item.name) for item in bpy.data.collections}
    rhino_meshes: list[str] = [
        str(mesh.get(scene.RHINO_MESH)) for mesh in bpy.data.meshes if mesh.get(scene.RHINO_MESH)
    ]
    assert rhino_meshes == ["c"], rhino_meshes

    # --- 8) SESSIONS ---
    assert rhino.handle("rhino_wait", {"session": "other"}) == {"stop": True}
    assert sync(session="other", remove=["c"]) == {"stop": True} and synced("c") is not None
    # Another Rhino takes over: the first session is told to stop. Its requests arrive on a connection,
    # and the process that owns the connection is the Rhino that syncs (this process, standing in for it).
    listener: socket.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    connection: socket.socket = socket.create_connection(listener.getsockname())
    arrival: Caller = Caller(int(connection.getsockname()[1]), int(listener.getsockname()[1]))
    asked: Any = scene.caller
    setattr(scene, "caller", lambda: arrival)
    try:
        sync(session="s2", begin=True, source="tower.3dm")
    finally:
        setattr(scene, "caller", asked)
        connection.close()
        listener.close()
    assert rhino.handle("rhino_wait", {"session": "s1"}) == {"stop": True}
    if sys.platform == "win32":
        assert scene.link().process == os.getpid(), scene.link().process
        told = api.rhino_sync_info()
        assert (told["live"], told["document"], told["rhino_process_id"]) == (True, "tower.3dm", os.getpid()), told
        # A Rhino that ended without stopping its sync is not reported as live.
        ended: subprocess.Popen[bytes] = subprocess.Popen([sys.executable, "-I", "-c", "pass"])
        ended.wait(timeout=30)
        scene.link().process = ended.pid
        told = api.rhino_sync_info()
        assert told["live"] is False and "rhino_process_id" not in told and "start" in told, told
        scene.link().process = os.getpid()
        assert scene.status().live
    sync(
        session="s2",
        meshes=[cube("c", "mc1")],
        objects=[{"id": "c", "hash": "oc1", "name": "New", "layer": "", "colors": [red]}],
    )
    sync(session="s2", end=True)
    # Opening another drawing asks the plug-in for everything.
    scene.scene_replaced()
    assert rhino.handle("rhino_wait", {"session": "s2"}) == {"reset": True}
    assert waiting("s2")
    assert scene.link().objects == {}
    # A full sync interrupted by undo starts again.
    sync(session="s2", begin=True)
    scene.verify()
    assert rhino.handle("rhino_wait", {"session": "s2"}) == {"reset": True}
    # Stopping releases the session: the synced objects stay as they are.
    sync(
        session="s2",
        begin=True,
        meshes=[cube("c", "mc1")],
        objects=[{"id": "c", "hash": "oc1", "name": "New", "layer": ""}],
    )
    sync(session="s2", end=True)
    sync(session="s2", close=True)
    assert rhino.handle("rhino_wait", {"session": "s2"}) == {"stop": True}
    assert synced("c") is not None and get_state().status == "Rhino sync stopped"
    # The model stays, and an agent is told how the sync is started again.
    told = api.rhino_sync_info()
    assert (told["live"], told["objects"]) == (False, 1) and "document" not in told and "start" in told, told
    assert scene.link().process == 0 and api.scene_info()["rhino_sync"] == {"live": False, "objects": 1}

    # --- 9) REJECTED REQUESTS CHANGE NOTHING ---
    try:
        sync(session="s3", begin=True, meshes=[{"key": "bad", "v": floats([0.0, 0.0, 0.0]), "f": integers((0, 1, 2))}])
    except rhino.PayloadError as error:
        assert "does not have" in str(error), str(error)
    else:
        raise AssertionError("A triangle naming a missing vertex must be refused")
    assert scene.link().session == "", "a refused request does not start a session"
    print("Rhino sync checks passed")


main()
