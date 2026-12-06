"""Blender's own interface in the white look: menus, dialogs, the file browser, editors, and the viewport's grid.

The app starts Blender with its factory theme, which light and dark keep. White recolours every
theme colour into white, light grey, violet, and black, and another look puts the factory colours back.
"""

from __future__ import annotations

from typing import Any, TypeAlias

from .blender import bpy
from .theme import INK, INK_SOFT, PAPER, VIOLET, VIOLET_SOFT, Color, Palette, mix, tone, vivid

Value: TypeAlias = tuple[float, ...]
# A colour property: the theme struct that owns it, its name, and its path below the theme.
Entry: TypeAlias = tuple[Any, str, str]

_WELL: Color = tone("#f1f2f5")
_SOFT: Color = tone("#d9dde4")
_HOVER: Color = tone("#eceef2")
_LINE: Color = tone("#dadde3")
_EDGE: Color = tone("#b9bdc6")
_PANEL: Color = tone("#f6f7f9")
_GREY: Color = tone("#878d99")
# Tags the user puts on their own data keep Blender's colours.
SKIPPED: tuple[str, ...] = ("bone_color_sets", "collection_color", "strip_color")
# Widgets whose face is white paper: text fields, checkboxes, and menus.
_PAPER_WIDGETS: tuple[str, ...] = ("wcol_text", "wcol_option", "wcol_menu_back", "wcol_pie_menu")
# Widgets whose `item` colour lies behind text or fills a bar.
_FILLED_WIDGETS: tuple[str, ...] = ("wcol_text", "wcol_num", "wcol_numslider", "wcol_progress")


def _faded(color: Color, alpha: float) -> Color:
    return (color[0], color[1], color[2], alpha)


# Colours chosen by hand, by path. An alpha given here replaces the factory one.
_FIXED: dict[str, Color] = {
    "user_interface.widget_emboss": _faded(INK, 0.05),
    "user_interface.link": VIOLET,
    # The gaps between the Tool Box, the viewport, and Clayers.
    "user_interface.editor_border": tone("#e3e5ea"),
    "user_interface.editor_outline": _faded(INK, 0.10),
    "user_interface.editor_outline_active": _faded(INK, 0.16),
    "user_interface.widget_text_cursor": VIOLET,
    "user_interface.panel_header": _PANEL,
    "user_interface.panel_back": PAPER,
    "user_interface.panel_sub_back": _faded(INK, 0.04),
    "user_interface.panel_outline": _faded(INK, 0.08),
    "user_interface.panel_active": VIOLET,
    "user_interface.transparent_checker_primary": PAPER,
    "user_interface.transparent_checker_secondary": tone("#e9ebef"),
    "user_interface.gizmo_hi": VIOLET,
    "user_interface.gizmo_primary": VIOLET,
    "user_interface.gizmo_secondary": INK_SOFT,
    "user_interface.gizmo_view_align": INK,
    "user_interface.gizmo_a": VIOLET,
    "user_interface.gizmo_b": INK,
    "view_3d.grid": tone("#c6cad2", 0.6),
    "view_3d.grid_major": tone("#b9bdc6"),
    "view_3d.object_selected": VIOLET,
    "view_3d.object_active": tone("#b85bd0"),
    # Rows chosen in lists: soft grey behind black text.
    "file_browser.selected_file": _SOFT,
    "info.info_selected": _SOFT,
    "preferences.match": VIOLET_SOFT,
}


def _widget(group: str, name: str) -> Color:
    """A widget colour: buttons rest on a soft well and are soft grey when chosen; text is black."""
    if group == "wcol_tooltip":
        # Hints are small dark chips with white text.
        return PAPER if name in ("text", "text_sel", "item") else INK
    if name in ("outline", "outline_sel"):
        return _EDGE if group == "wcol_option" else _LINE
    if name == "inner":
        if group in _PAPER_WIDGETS:
            return PAPER
        return _PANEL if group == "wcol_box" else _WELL
    if name == "inner_sel":
        if group in ("wcol_text", "wcol_option"):
            return PAPER
        return _HOVER if group == "wcol_menu_item" else _SOFT
    if name == "item":
        if group == "wcol_option":
            # The tick.
            return VIOLET
        if group in _FILLED_WIDGETS:
            return VIOLET_SOFT
        return tone("#c3c7cf") if group == "wcol_scroll" else INK_SOFT
    return INK


def _general(value: Value, viewport: bool) -> Color:
    """Any other colour: bright colours become violet, and greys swap dark for light.

    In the viewport and image editor greys are lines and points over a white background, so the
    dark and the white ones are black and the middle ones grey.
    """
    if vivid((value[0], value[1], value[2])):
        return VIOLET
    level: float = (value[0] + value[1] + value[2]) / 3.0
    if viewport:
        return _GREY if 0.35 <= level <= 0.65 else INK
    # Dark backgrounds become near white, and light text black.
    return mix(PAPER, INK, level**2.2 * 1.35)


def recolored(path: str, value: Value) -> Value:
    """A factory theme colour in the white look; `path` is like "user_interface.wcol_menu.inner".

    The result has as many channels as `value`. Alpha is kept unless the colour was chosen by hand.
    """
    parts: list[str] = path.split(".")
    name: str = parts[-1]
    group: str = parts[-2] if len(parts) > 1 else ""
    alpha: float = value[3] if len(value) > 3 else 1.0
    target: Color
    if path in _FIXED:
        target = _FIXED[path]
        alpha = target[3]
    elif group == "wcol_state":
        # Banners and marked fields: light violet behind black text.
        target = VIOLET_SOFT
    elif group.startswith("wcol_"):
        target = _widget(group, name)
    else:
        viewport: bool = parts[0] in ("view_3d", "image_editor") and "space" not in parts
        target = _general(value, viewport)
    result: Color = (target[0], target[1], target[2], alpha)
    return result[: len(value)]


def _collect(struct: Any, path: str, found: list[Entry], seen: set[tuple[int, str]], depth: int = 0) -> None:
    """Find every colour below a theme struct."""
    if depth > 8:
        return
    # A struct's first member shares its address, so the type tells the two apart.
    key: tuple[int, str] = (int(struct.as_pointer()), type(struct).__name__)
    if key in seen:
        return
    seen.add(key)
    prop: Any
    for prop in struct.bl_rna.properties:
        name: str = str(prop.identifier)
        if name == "rna_type" or (depth == 0 and name in SKIPPED):
            continue
        below: str = f"{path}.{name}" if path else name
        if prop.type == "POINTER":
            child: Any = getattr(struct, name, None)
            if child is not None:
                _collect(child, below, found, seen, depth + 1)
        elif prop.type == "COLLECTION":
            index: int
            for index, child in enumerate(getattr(struct, name)):
                _collect(child, f"{below}[{index}]", found, seen, depth + 1)
        elif (
            prop.type == "FLOAT"
            and prop.subtype in ("COLOR", "COLOR_GAMMA")
            and prop.array_length in (3, 4)
            and not prop.is_readonly
        ):
            found.append((struct, name, below))


# Factory colours by path, kept so another look can put them back.
_FACTORY: dict[str, Value] = {}
# Whether Blender's theme currently shows the white look.
_APPLIED: bool = False


def apply(look: Palette) -> None:
    """Show Blender's own interface in the look: recoloured for white, the factory colours otherwise."""
    global _APPLIED
    if not look.native and not _APPLIED:
        return
    found: list[Entry] = []
    _collect(bpy.context.preferences.themes[0], "", found, set())
    owner: Any
    name: str
    path: str
    for owner, name, path in found:
        if not _APPLIED:
            _FACTORY[path] = tuple(float(channel) for channel in getattr(owner, name))
        factory: Value | None = _FACTORY.get(path)
        if factory is None:
            continue
        try:
            setattr(owner, name, recolored(path, factory) if look.native else factory)
        except (AttributeError, TypeError, ValueError):
            # A colour Blender will not take is left as it is.
            continue
    _APPLIED = look.native
