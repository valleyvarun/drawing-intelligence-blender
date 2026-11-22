"""Rhino live sync in the scene: mesh objects that mirror what the Rhino plug-in last sent.

A synced object carries its Rhino id and the hash of what was sent for it; so does its mesh, which block
instances share. The objects live in a "Rhino" drawing group, in sub-groups that follow Rhino's layers.
Each change in Rhino becomes one undo step here. Undo and redo can therefore take synced objects away or
bring old ones back; afterwards the scene is compared with the hashes, and the plug-in, which waits on a
`rhino_wait` request, is asked to send again what no longer matches. Loading another drawing asks it for
everything. Rhino is the source: an object changed here is put back the next time Rhino sends it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from ..agent.bridge import Caller, Pending, caller
from ..core.blender import Matrix, bpy
from ..core.state import get_state, srgb_to_linear
from .payload import Batch, JsonObject, MeshData, ObjectData, Rgba, np

# Custom properties on synced data.
RHINO_ID: str = "rhino_id"
RHINO_MESH: str = "rhino_mesh"
RHINO_HASH: str = "rhino_hash"
RHINO_NAME: str = "rhino_name"
RHINO_LAYER: str = "rhino_layer"
RHINO_ROOT: str = "rhino_root"
ROOT_NAME: str = "Rhino"
LAYER_SEPARATOR: str = "::"
# Above this many vertices a mesh is shaded from its faces; Rhino's own normals take seconds to apply.
NORMALS_LIMIT: int = 400_000
IDENTITY: tuple[float, ...] = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)


@dataclass
class Link:
    """What the current sync session has sent, and what the plug-in must be asked for."""

    session: str = ""
    source: str = ""
    # The Rhino process the session's requests come from (0 when it cannot be told), and when the
    # last one was applied, on the monotonic clock.
    process: int = 0
    updated: float = 0.0
    # Rhino object id and mesh key to the hash last sent; object id to the key of its mesh.
    objects: dict[str, str] = field(default_factory=dict)
    meshes: dict[str, str] = field(default_factory=dict)
    object_mesh: dict[str, str] = field(default_factory=dict)
    # During a full sync: objects from before it that have not been sent again.
    stale: set[str] | None = None
    reset: bool = False
    resend_objects: set[str] = field(default_factory=set)
    resend_meshes: set[str] = field(default_factory=set)
    # Synced data-blocks by Rhino id, mesh key, layer path, and material name. Blender invalidates a
    # reference when its data-block is freed; undo and loading drop them all (see `forget`).
    object_blocks: dict[str, Any] = field(default_factory=dict)
    mesh_blocks: dict[str, Any] = field(default_factory=dict)
    layer_blocks: dict[str, Any] = field(default_factory=dict)
    materials: dict[str, Any] = field(default_factory=dict)
    indexed: bool = False
    prune: bool = False


@dataclass(frozen=True)
class Status:
    """The sync as an agent needs to know it: see `status`."""

    live: bool
    # The Rhino document's name and its process id (0 when unknown); empty and 0 while nothing syncs.
    source: str
    process: int
    # Synced objects in the drawing, whether or not the sync still runs.
    objects: int
    # Seconds since the last request was applied; None while nothing syncs.
    age: float | None


_LINK: Link = Link()


def link() -> Link:
    return _LINK


def _process() -> int:
    """The process that sent the request being handled, which is the Rhino that syncs; 0 when unknown."""
    from ..agent import peer

    source: Caller | None = caller()
    return peer.owner(source.port, source.bridge_port) if source is not None else 0


def status() -> Status:
    """Whether a Rhino is syncing, which one, and how much of it is in the drawing."""
    from ..agent import peer

    state: Link = _LINK
    # A Rhino that ended without stopping its sync leaves the session behind.
    live: bool = bool(state.session) and peer.alive(state.process)
    if live:
        return Status(True, state.source, state.process, len(state.objects), time.monotonic() - state.updated)
    count: int = 0
    obj: Any
    for obj in bpy.data.objects:
        if obj.get(RHINO_ID):
            count += 1
    return Status(False, "", 0, count, None)


# ----------------------------------------------------------------------
# Finding synced data
# ----------------------------------------------------------------------


def forget() -> None:
    """Drop every data-block reference; the next request finds them again by their tags."""
    state: Link = _LINK
    state.object_blocks.clear()
    state.mesh_blocks.clear()
    state.layer_blocks.clear()
    state.materials.clear()
    state.indexed = False


def _reindex() -> None:
    """Find every synced object, mesh, and layer group by its tag."""
    state: Link = _LINK
    forget()
    tag: object
    obj: Any
    for obj in bpy.data.objects:
        tag = obj.get(RHINO_ID)
        if isinstance(tag, str) and tag:
            if tag in state.object_blocks:
                # A copy made in the app is an ordinary object.
                del obj[RHINO_ID]
            else:
                state.object_blocks[tag] = obj
    mesh: Any
    for mesh in bpy.data.meshes:
        tag = mesh.get(RHINO_MESH)
        if isinstance(tag, str) and tag:
            if tag in state.mesh_blocks:
                del mesh[RHINO_MESH]
            else:
                state.mesh_blocks[tag] = mesh
    collection: Any
    for collection in bpy.data.collections:
        tag = collection.get(RHINO_LAYER)
        if isinstance(tag, str) and tag and tag not in state.layer_blocks:
            state.layer_blocks[tag] = collection
    state.indexed = True


def _find(blocks: dict[str, Any], tag: str, key: str) -> Any:
    """The data-block tagged `key`, or None once it has been deleted or untagged in the app."""
    if not _LINK.indexed:
        _reindex()
    block: Any = blocks.get(key)
    if block is None:
        return None
    try:
        if block.get(tag) == key:
            return block
    except ReferenceError:
        pass
    del blocks[key]
    return None


def _object_block(identifier: str) -> Any:
    return _find(_LINK.object_blocks, RHINO_ID, identifier)


def _mesh_block(key: str) -> Any:
    return _find(_LINK.mesh_blocks, RHINO_MESH, key)


# ----------------------------------------------------------------------
# Layers and colours
# ----------------------------------------------------------------------


def _root() -> Any:
    from ..tools.layers import GROUP

    scene: Any = bpy.context.scene
    collection: Any
    for collection in scene.collection.children:
        if collection.get(RHINO_ROOT):
            return collection
    root: Any = bpy.data.collections.new(ROOT_NAME)
    root[RHINO_ROOT] = True
    root[GROUP] = True
    scene.collection.children.link(root)
    return root


def _layer_collection(path: str, checked: dict[str, Any]) -> Any:
    """The group for a Rhino layer path, created with its parents; the Rhino group for an empty path.

    `checked` holds the groups already found for the current request.
    """
    from ..tools.layers import GROUP

    known: Any = checked.get(path)
    if known is not None:
        return known
    state: Link = _LINK
    root: Any = checked.get("")
    if root is None:
        root = _root()
        checked[""] = root
    below: list[Any] = list(root.children_recursive) if path else []
    parent: Any = root
    prefix: str = ""
    part: str
    for part in path.split(LAYER_SEPARATOR) if path else ():
        prefix = part if not prefix else prefix + LAYER_SEPARATOR + part
        child: Any = checked.get(prefix)
        if child is None:
            child = _find(state.layer_blocks, RHINO_LAYER, prefix)
            if child is not None and child not in below:
                # Ungrouped or moved away in the app: start the layer's group again.
                del child[RHINO_LAYER]
                child = None
            if child is None:
                child = bpy.data.collections.new(part or "Layer")
                child[RHINO_LAYER] = prefix
                child[GROUP] = True
                parent.children.link(child)
                state.layer_blocks[prefix] = child
            checked[prefix] = child
        parent = child
    return parent


def _prune_layers() -> None:
    """Remove layer groups that hold nothing any more, deepest first; drawn strokes keep a group."""
    from ..tools.layers import ensure_scene

    state: Link = _LINK
    removed: bool = False
    path: str
    for path in sorted(state.layer_blocks, key=lambda item: -item.count(LAYER_SEPARATOR)):
        collection: Any = _find(state.layer_blocks, RHINO_LAYER, path)
        if collection is None or len(collection.all_objects):
            continue
        child: Any
        for child in tuple(collection.children):
            bpy.data.collections.remove(child)
        bpy.data.collections.remove(collection)
        del state.layer_blocks[path]
        removed = True
    if removed:
        # The active drawing group may have been one of them.
        ensure_scene()


def _material(color: Rgba) -> Any:
    """One shared material per colour, so a large model does not bring thousands of copies."""
    state: Link = _LINK
    code: str = "".join(f"{round(channel * 255.0):02X}" for channel in color)
    name: str = f"Rhino {code}"
    material: Any = state.materials.get(name)
    if material is not None:
        try:
            if material.name == name:
                return material
        except ReferenceError:
            pass
    material = bpy.data.materials.get(name)
    if material is None:
        material = bpy.data.materials.new(name)
        linear: tuple[float, float, float] = srgb_to_linear((color[0], color[1], color[2]))
        material.diffuse_color = (*linear, color[3])
        shader: Any = material.node_tree.nodes.get("Principled BSDF") if material.node_tree is not None else None
        if shader is not None:
            shader.inputs["Base Color"].default_value = (*linear, 1.0)
            shader.inputs["Alpha"].default_value = color[3]
        if color[3] < 1.0:
            material.surface_render_method = "DITHERED"
    state.materials[name] = material
    return material


def _set_materials(mesh: Any, colors: tuple[Rgba, ...]) -> None:
    """One material slot per colour. Slots are replaced in place: clearing them resets every face's slot."""
    slots: Any = mesh.materials
    index: int
    color: Rgba
    for index, color in enumerate(colors):
        material: Any = _material(color)
        if index >= len(slots):
            slots.append(material)
        elif slots[index] != material:
            slots[index] = material
    while len(slots) > len(colors):
        slots.pop(index=len(slots) - 1)


# ----------------------------------------------------------------------
# Writing and removing
# ----------------------------------------------------------------------


def _write_mesh(data: MeshData, scale: float) -> None:
    state: Link = _LINK
    mesh: Any = _mesh_block(data.key)
    if mesh is None:
        mesh = bpy.data.meshes.new("Rhino Mesh")
        mesh[RHINO_MESH] = data.key
        state.mesh_blocks[data.key] = mesh
    else:
        mesh.clear_geometry()
    if data.colors:
        _set_materials(mesh, data.colors)
    vertices: Any = data.vertices if scale == 1.0 else data.vertices * np.float32(scale)
    triangles: int = len(data.triangles)
    mesh.vertices.add(len(vertices))
    mesh.vertices.foreach_set("co", vertices.ravel())
    if len(data.edges):
        mesh.edges.add(len(data.edges))
        mesh.edges.foreach_set("vertices", data.edges.ravel())
    if triangles:
        mesh.loops.add(triangles * 3)
        mesh.loops.foreach_set("vertex_index", data.triangles.ravel())
        mesh.polygons.add(triangles)
        mesh.polygons.foreach_set("loop_start", np.arange(0, triangles * 3, 3, dtype=np.int32))
        mesh.polygons.foreach_set("use_smooth", np.ones(triangles, dtype=bool))
        if data.slots is not None:
            mesh.polygons.foreach_set("material_index", data.slots.astype(np.int32))
    mesh.update(calc_edges=bool(triangles), calc_edges_loose=bool(len(data.edges)))
    if triangles and data.normals is not None and len(vertices) <= NORMALS_LIMIT:
        # Rhino's normals come from the surfaces, so tangent faces meet without a visible seam.
        mesh.normals_split_custom_set_from_vertices(data.normals)
    mesh[RHINO_HASH] = data.digest
    state.meshes[data.key] = data.digest


def _write_object(data: ObjectData, scale: float, checked: dict[str, Any]) -> None:
    state: Link = _LINK
    mesh: Any = _mesh_block(data.mesh)
    if mesh is None:
        # Its mesh was lost (deleted here, or undone): ask for both again.
        state.resend_meshes.add(data.mesh)
        state.resend_objects.add(data.id)
        return
    obj: Any = _object_block(data.id)
    if obj is None:
        obj = bpy.data.objects.new(data.name or "Rhino Object", mesh)
        obj[RHINO_ID] = data.id
        obj[RHINO_NAME] = data.name
        state.object_blocks[data.id] = obj
    else:
        if obj.data != mesh:
            obj.data = mesh
        if obj.get(RHINO_NAME) != data.name:
            # A name given here stays until the object is renamed in Rhino.
            obj.name = data.name or "Rhino Object"
            obj[RHINO_NAME] = data.name
    # Triangulated render meshes are shown without their face edges.
    obj.show_wire = False
    obj.show_all_edges = False
    groups: tuple[Any, ...] = tuple(obj.users_collection)
    if obj.get(RHINO_LAYER) != data.layer or not groups:
        target: Any = _layer_collection(data.layer, checked)
        linked: bool = False
        previous: Any
        for previous in groups:
            if previous == target:
                linked = True
            else:
                previous.objects.unlink(obj)
        if not linked:
            target.objects.link(obj)
        obj[RHINO_LAYER] = data.layer
        state.prune = state.prune or bool(groups)
    rows: tuple[float, ...] = data.matrix if data.matrix is not None else IDENTITY
    matrix: Any = Matrix((rows[0:4], rows[4:8], rows[8:12], rows[12:16]))
    matrix.translation = matrix.translation * scale
    if obj.matrix_world != matrix:
        obj.matrix_world = matrix
    if data.colors:
        _set_materials(mesh, data.colors)
    obj[RHINO_HASH] = data.digest
    state.objects[data.id] = data.digest
    state.object_mesh[data.id] = data.mesh
    if state.stale is not None:
        state.stale.discard(data.id)


def _remove_mesh(key: str) -> None:
    state: Link = _LINK
    mesh: Any = _mesh_block(key)
    if mesh is not None and mesh.users == 0:
        bpy.data.meshes.remove(mesh)
        state.mesh_blocks.pop(key, None)
    state.meshes.pop(key, None)


def _remove_object(identifier: str) -> None:
    state: Link = _LINK
    obj: Any = _object_block(identifier)
    if obj is not None:
        bpy.data.objects.remove(obj, do_unlink=True)
        state.object_blocks.pop(identifier, None)
        state.prune = True
    state.objects.pop(identifier, None)
    # An ordinary object owns its mesh; a block instance shares one, which the plug-in removes by key.
    if state.object_mesh.pop(identifier, identifier) == identifier:
        _remove_mesh(identifier)


def _finish_full_sync() -> None:
    """Drop what the full sync did not send again: objects of an earlier session, and unused meshes."""
    state: Link = _LINK
    identifier: str
    for identifier in tuple(state.stale or ()):
        _remove_object(identifier)
    state.stale = None
    key: str
    for key in tuple(state.mesh_blocks):
        if key not in state.meshes:
            _remove_mesh(key)
    for identifier in state.objects:
        obj: Any = _object_block(identifier)
        if obj is None:
            continue
        wanted: str = str(obj.get(RHINO_NAME) or "")
        parts: tuple[str, str, str] = str(obj.name).rpartition(".")
        # Numbered only because an object of the earlier sync still held the name.
        if wanted and parts[0] == wanted and parts[2].isdigit():
            obj.name = wanted
    state.prune = True


# ----------------------------------------------------------------------
# Requests
# ----------------------------------------------------------------------


def apply(batch: Batch) -> JsonObject:
    """One `rhino_sync` request."""
    from ..api.common import unit_scale, viewport
    from ..core import controller

    state: Link = _LINK
    if batch.begin:
        # A new session, or the same one starting over: everything already here is old until sent again.
        state.session = batch.session
        state.objects.clear()
        state.meshes.clear()
        state.object_mesh.clear()
        state.resend_objects.clear()
        state.resend_meshes.clear()
        state.reset = False
        state.process = _process()
        _reindex()
        state.stale = set(state.object_blocks)
    elif batch.session != state.session:
        # Another Rhino took over, or this application was restarted.
        return {"stop": True}
    if batch.source:
        state.source = batch.source
    state.updated = time.monotonic()
    if batch.close:
        state.session = ""
        state.process = 0
        state.stale = None
        get_state().status = "Rhino sync stopped"
        return {"objects": len(state.objects)}
    with viewport():
        scale: float = 1.0 / unit_scale()
        checked: dict[str, Any] = {}
        mesh: MeshData
        for mesh in batch.meshes:
            _write_mesh(mesh, scale)
        entry: ObjectData
        for entry in batch.objects:
            _write_object(entry, scale, checked)
        identifier: str
        for identifier in batch.remove:
            _remove_object(identifier)
        key: str
        for key in batch.remove_meshes:
            _remove_mesh(key)
        for mesh in batch.meshes:
            # Geometry for an object deleted in the app: its attributes are needed again too.
            if mesh.key in state.objects and _object_block(mesh.key) is None:
                state.resend_objects.add(mesh.key)
        if batch.end:
            _finish_full_sync()
        if state.prune:
            state.prune = False
            _prune_layers()
        if batch.commit:
            controller.record_undo("Rhino sync")
    count: int = len(state.objects)
    get_state().status = f"Rhino: {count} object{'' if count == 1 else 's'} synced"
    return {"objects": count}


def wait(session: str) -> JsonObject:
    """`rhino_wait`: answered only when the plug-in has something to do, so it never needs to ask twice."""
    state: Link = _LINK
    if not session or session != state.session:
        return {"stop": True}
    if state.reset:
        state.reset = False
        return {"reset": True}
    if state.resend_objects or state.resend_meshes:
        reply: JsonObject = {"resend": {"objects": sorted(state.resend_objects), "meshes": sorted(state.resend_meshes)}}
        state.resend_objects.clear()
        state.resend_meshes.clear()
        return reply
    raise Pending()


# ----------------------------------------------------------------------
# Undo, redo, and loading
# ----------------------------------------------------------------------


def verify() -> None:
    """After undo or redo: note what differs from the last sync, and remove what it had removed."""
    state: Link = _LINK
    forget()
    if not state.session:
        return
    if state.stale is not None:
        # In the middle of a full sync: start it again.
        state.reset = True
        return
    _reindex()
    identifier: str
    digest: str
    for identifier, digest in state.objects.items():
        obj: Any = _object_block(identifier)
        if obj is None or obj.get(RHINO_HASH) != digest:
            state.resend_objects.add(identifier)
    key: str
    for key, digest in state.meshes.items():
        mesh: Any = _mesh_block(key)
        if mesh is None or mesh.get(RHINO_HASH) != digest:
            state.resend_meshes.add(key)
    for identifier in tuple(state.object_blocks):
        if identifier not in state.objects:
            # Removed by a later sync and brought back by undo.
            obj = _object_block(identifier)
            if obj is not None:
                bpy.data.objects.remove(obj, do_unlink=True)
            state.object_blocks.pop(identifier, None)
            state.prune = True
    for key in tuple(state.mesh_blocks):
        if key not in state.meshes:
            mesh = _mesh_block(key)
            if mesh is not None and mesh.users == 0:
                bpy.data.meshes.remove(mesh)
            state.mesh_blocks.pop(key, None)
    if state.prune:
        state.prune = False
        _prune_layers()


def scene_replaced() -> None:
    """Another drawing was opened: nothing sent so far is in it."""
    state: Link = _LINK
    forget()
    state.objects.clear()
    state.meshes.clear()
    state.object_mesh.clear()
    state.resend_objects.clear()
    state.resend_meshes.clear()
    state.stale = None
    state.reset = bool(state.session)
