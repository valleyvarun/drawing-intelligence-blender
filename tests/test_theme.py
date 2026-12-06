"""The app's looks: light and dark keep their colours, and white uses only white, grey, violet and black.

Runs without Blender: core/theme.py and core/blender_theme.py are loaded with a stand-in theme tree.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from collections.abc import Callable
from dataclasses import fields
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, TypeAlias, cast
from unittest.mock import MagicMock, patch

if TYPE_CHECKING:
    from drawing_app.core.state import AppState
    from drawing_app.core.theme import Chat, Color, Palette

ROOT: Path = Path(__file__).resolve().parents[1]
Value: TypeAlias = tuple[float, ...]


def module(name: str, path: str, modules: dict[str, ModuleType]) -> ModuleType:
    spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
    assert spec is not None and spec.loader is not None
    result: ModuleType = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**modules, name: result}):
        spec.loader.exec_module(result)
    return result


def family(color: Value) -> str:
    """Which of the look's colours a colour belongs to: a grey (white to black), violet, or another."""
    red: float
    green: float
    blue: float
    red, green, blue = color[0], color[1], color[2]
    if max(red, green, blue) - min(red, green, blue) < 0.09:
        return "grey"
    if green <= min(red, blue) + 0.012 and blue >= red - 0.04:
        return "violet"
    return "other"


class Struct:
    """Stands in for one of Blender's theme structs: colours, child structs, and lists of child structs."""

    _next: int = 1

    def __init__(self, **members: object) -> None:
        self._address: int = Struct._next
        Struct._next += 1
        properties: list[SimpleNamespace] = [SimpleNamespace(identifier="rna_type", type="POINTER")]
        name: str
        value: object
        for name, value in members.items():
            setattr(self, name, value)
            if isinstance(value, Struct):
                properties.append(SimpleNamespace(identifier=name, type="POINTER"))
            elif isinstance(value, list):
                properties.append(SimpleNamespace(identifier=name, type="COLLECTION"))
            elif isinstance(value, tuple):
                properties.append(
                    SimpleNamespace(
                        identifier=name,
                        type="FLOAT",
                        subtype="COLOR_GAMMA",
                        array_length=len(cast(Value, value)),
                        is_readonly=False,
                    )
                )
            else:
                properties.append(SimpleNamespace(identifier=name, type="FLOAT", subtype="NONE", array_length=0))
        self.bl_rna: SimpleNamespace = SimpleNamespace(properties=properties)
        self.rna_type: None = None

    def as_pointer(self) -> int:
        return self._address


class Embedded(Struct):
    """A struct at the start of its parent, which Blender reports at the parent's address."""

    def __init__(self, parent_address: int, **members: object) -> None:
        super().__init__(**members)
        self._address = parent_address


def factory_theme() -> Struct:
    """A small copy of Blender's factory theme, with the kinds of colour the white look treats differently."""
    topbar: Struct = Struct()
    setattr(topbar, "space", Embedded(topbar.as_pointer(), back=(0.0941, 0.0941, 0.0941), text=(0.902, 0.902, 0.902)))
    topbar.bl_rna.properties.append(SimpleNamespace(identifier="space", type="POINTER"))
    return Struct(
        user_interface=Struct(
            wcol_menu_back=Struct(
                inner=(0.0941, 0.0941, 0.0941, 0.95), outline=(0.2, 0.2, 0.2, 1.0), text=(0.8, 0.8, 0.8)
            ),
            wcol_menu_item=Struct(
                inner=(0.0941, 0.0941, 0.0941, 0.0), inner_sel=(0.2784, 0.4471, 0.702, 1.0), text_sel=(1.0, 1.0, 1.0)
            ),
            wcol_option=Struct(
                inner=(0.33, 0.33, 0.33, 1.0), inner_sel=(0.28, 0.45, 0.7, 1.0), item=(1.0, 1.0, 1.0, 1.0)
            ),
            wcol_tooltip=Struct(inner=(0.11, 0.11, 0.11, 1.0), text=(0.85, 0.85, 0.85)),
            wcol_state=Struct(error=(0.6, 0.0863, 0.0863, 1.0)),
            editor_border=(0.0863, 0.0863, 0.0863),
            widget_emboss=(0.0, 0.0, 0.0, 0.149),
            icon_folder=(0.8, 0.6784, 0.3882, 1.0),
            roundness=0.4,
        ),
        view_3d=Struct(
            grid=(0.3294, 0.3294, 0.3294, 0.502),
            wire=(0.0, 0.0, 0.0),
            transform=(1.0, 1.0, 1.0),
            gp_wire_edit=(0.6, 0.6, 0.6, 0.502),
            object_active=(1.0, 0.6275, 0.1569),
            face_select=(1.0, 0.6392, 0.0, 0.2),
        ),
        text_editor=Struct(syntax_string=(0.902, 0.8353, 0.451), syntax_comment=(0.5765, 0.5765, 0.5765)),
        file_browser=Struct(selected_file=(0.2784, 0.4471, 0.702)),
        topbar=topbar,
        bone_color_sets=[Struct(normal=(0.6039, 0.0, 0.0))],
        collection_color=[Struct(color=(0.9569, 0.251, 0.251))],
    )


def colours_of(struct: Struct, path: str = "") -> dict[str, Value]:
    found: dict[str, Value] = {}
    prop: SimpleNamespace
    for prop in struct.bl_rna.properties:
        name: str = prop.identifier
        value: object = getattr(struct, name)
        below: str = f"{path}.{name}" if path else name
        if isinstance(value, Struct):
            found.update(colours_of(value, below))
        elif isinstance(value, list):
            index: int
            child: Struct
            for index, child in enumerate(cast("list[Struct]", value)):
                found.update(colours_of(child, f"{below}[{index}]"))
        elif isinstance(value, tuple):
            found[below] = cast(Value, value)
    return found


class ThemeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state: ModuleType = module("_theme_test.core.state", "app/drawing_app/core/state.py", {})
        self.app: AppState = cast("AppState", self.state.get_state())
        self.modules: dict[str, ModuleType] = {self.state.__name__: self.state}
        self.theme: ModuleType = module("_theme_test.core.theme", "app/drawing_app/core/theme.py", self.modules)
        self.modules[self.theme.__name__] = self.theme
        blender: ModuleType = ModuleType("_theme_test.core.blender")
        self.bpy: MagicMock = MagicMock()
        self.blender_theme_tree: Struct = factory_theme()
        self.bpy.context.preferences.themes = [self.blender_theme_tree]
        setattr(blender, "bpy", self.bpy)
        self.modules[blender.__name__] = blender
        self.native: ModuleType = module(
            "_theme_test.core.blender_theme", "app/drawing_app/core/blender_theme.py", self.modules
        )

    def test_the_app_starts_white_and_knows_three_looks(self) -> None:
        self.assertEqual(self.state.THEMES, ("light", "dark", "white"))
        self.assertEqual(set(self.theme.PALETTES), set(self.state.THEMES))
        self.assertEqual(self.app.theme, "white")
        self.assertIs(self.theme.colors(), self.theme.WHITE)
        name: str
        for name in self.state.THEMES:
            self.app.theme = name
            self.assertEqual(self.theme.colors().name, name)
        # A look this version does not know is shown as the default one.
        self.app.theme = "sepia"
        self.assertIs(self.theme.colors(), self.theme.WHITE)

    def test_light_and_dark_keep_the_colours_they_had(self) -> None:
        light: Palette = self.theme.LIGHT
        dark: Palette = self.theme.DARK
        self.assertEqual(light.text, (0.80, 0.80, 0.80, 1.0))
        self.assertEqual(light.muted, (0.63, 0.63, 0.63, 1.0))
        self.assertEqual(light.panel, (0.265, 0.265, 0.265, 1.0))
        self.assertEqual(light.button, (0.16, 0.16, 0.16, 1.0))
        self.assertEqual(light.button_selected, (0.16, 0.37, 0.55, 1.0))
        self.assertEqual(light.field, (0.125, 0.135, 0.14, 1.0))
        # The chat has the plug-in's dark colours in both.
        self.assertIs(light.chat, self.theme.CHAT_DARK)
        self.assertIs(dark.chat, light.chat)
        self.assertEqual(light.chat.surface, (0x20 / 255, 0x21 / 255, 0x26 / 255, 1.0))
        self.assertEqual(light.chat.accent, (0xB6 / 255, 0x6A / 255, 0xD0 / 255, 1.0))
        self.assertEqual(family(light.chat.danger), "other")
        self.assertEqual(light.view_background, (0.32, 0.32, 0.32))
        self.assertEqual(dark.view_background, (0.035, 0.035, 0.04))
        self.assertEqual(light.axes[0], (170.0 / 255.0, 96.0 / 255.0, 96.0 / 255.0))
        self.assertIsNone(light.mark)
        self.assertFalse(light.recolor or light.native or light.hand_tick)
        # The two differ only in the viewport, as before the white look.
        changed: set[str] = {
            entry.name for entry in fields(light) if getattr(light, entry.name) != getattr(dark, entry.name)
        }
        self.assertEqual(changed, {"name", "view_background", "view_outline", "view_wire"})

    def test_white_uses_only_white_grey_violet_and_black(self) -> None:
        white: Palette = self.theme.WHITE
        entry: object
        for entry in fields(white):
            name: str = getattr(entry, "name")
            value: object = getattr(white, name)
            if not isinstance(value, tuple):
                continue
            if name == "ruler_text":
                # Kept linear for the ruler's shader; shown, it is soft ink.
                value = self.state.linear_to_srgb(cast("tuple[float, float, float]", value))
            parts: tuple[object, ...] = cast("tuple[object, ...]", value)
            shades: list[Value] = (
                [cast(Value, part) for part in parts] if isinstance(parts[0], tuple) else [cast(Value, parts)]
            )
            shade: Value
            for shade in shades:
                self.assertNotEqual(family(shade), "other", (name, shade))
        # The chat keeps to the same four: even a failure is black, not red.
        chat: Chat = white.chat
        self.assertIs(chat, self.theme.CHAT_WHITE)
        for entry in fields(chat):
            name = getattr(entry, "name")
            self.assertNotEqual(family(cast(Value, getattr(chat, name))), "other", name)
        self.assertEqual(chat.danger, self.theme.INK)
        self.assertEqual(chat.accent, (0x97 / 255, 0x31 / 255, 0xB0 / 255, 1.0))
        self.assertEqual(chat.surface, (1.0, 1.0, 1.0, 1.0))
        self.assertEqual(family(chat.accent), "violet")
        self.assertEqual(white.view_background, (1.0, 1.0, 1.0))
        self.assertEqual(family(white.focus), "violet")
        self.assertEqual(family(white.button_selected), "grey")
        self.assertLess(max(white.text[:3]), 0.12)
        self.assertGreater(min(white.panel[:3]), 0.95)
        self.assertTrue(white.recolor and white.native and white.hand_tick)

    def test_icons_in_two_colours(self) -> None:
        ink: Color = self.theme.INK
        accent: Color = self.theme.VIOLET
        mint: Color = (117 / 255, 1.0, 175 / 255, 1.0)
        light: Color = (0.9, 0.9, 0.9, 1.0)
        dim: Color = (0.56, 0.56, 0.56, 0.5)
        # An icon drawn in one colour is all ink.
        self.assertEqual(self.theme.icon_colors([mint, mint, mint], ink, accent), [ink, ink, ink])
        self.assertEqual(self.theme.icon_colors([light, light], ink, accent), [ink, ink])
        mixed: list[Color] = self.theme.icon_colors([mint, light, dim], ink, accent)
        self.assertEqual(mixed[0], accent)
        self.assertEqual(mixed[1], ink)
        # The darker grey stays a grey lighter than ink, and keeps its alpha.
        self.assertEqual(family(mixed[2]), "grey")
        self.assertGreater(mixed[2][0], ink[0] + 0.2)
        self.assertEqual(mixed[2][3], 0.5)
        self.assertEqual(self.theme.icon_colors([], ink, accent), [])

    def test_blender_colours_in_the_white_look(self) -> None:
        recolored: Callable[[str, Value], Value] = self.native.recolored
        white: Palette = self.theme.WHITE
        # Menus are white paper with black text; their alpha and channel count stay.
        self.assertEqual(
            recolored("user_interface.wcol_menu_back.inner", (0.09, 0.09, 0.09, 0.95)), (1.0, 1.0, 1.0, 0.95)
        )
        self.assertEqual(recolored("user_interface.wcol_menu_item.text_sel", (1.0, 1.0, 1.0)), white.text[:3])
        self.assertEqual(recolored("user_interface.wcol_menu_item.inner", (0.09, 0.09, 0.09, 0.0))[3], 0.0)
        # A checkbox is a white box with a violet tick; a hint is a dark chip with white text.
        self.assertEqual(
            recolored("user_interface.wcol_option.inner_sel", (0.28, 0.45, 0.7, 1.0)), (1.0, 1.0, 1.0, 1.0)
        )
        self.assertEqual(family(recolored("user_interface.wcol_option.item", (1.0, 1.0, 1.0, 1.0))), "violet")
        self.assertEqual(recolored("user_interface.wcol_tooltip.inner", (0.11, 0.11, 0.11, 1.0)), white.text)
        self.assertEqual(recolored("user_interface.wcol_tooltip.text", (0.85, 0.85, 0.85)), (1.0, 1.0, 1.0))
        # Elsewhere dark backgrounds become near white, light text black, and colours violet.
        back: Value = recolored("file_browser.space.back", (0.1569, 0.1569, 0.1569))
        self.assertGreater(min(back), 0.95)
        text: Value = recolored("text_editor.space.text", (0.902, 0.902, 0.902))
        self.assertEqual(text, white.text[:3])
        self.assertEqual(family(recolored("text_editor.syntax_string", (0.902, 0.8353, 0.451))), "violet")
        self.assertEqual(family(recolored("user_interface.wcol_state.error", (0.6, 0.0863, 0.0863, 1.0))), "violet")
        # In the viewport black and white lines are black, and the middle greys grey.
        self.assertEqual(recolored("view_3d.wire", (0.0, 0.0, 0.0)), white.text[:3])
        self.assertEqual(recolored("view_3d.transform", (1.0, 1.0, 1.0)), white.text[:3])
        self.assertEqual(family(recolored("view_3d.gp_wire_edit", (0.6, 0.6, 0.6, 0.502))), "grey")
        self.assertEqual(recolored("view_3d.face_select", (1.0, 0.6392, 0.0, 0.2))[3], 0.2)
        # A chosen row is soft grey, so black text reads on it.
        self.assertEqual(family(recolored("file_browser.selected_file", (0.2784, 0.4471, 0.702))), "grey")

    def test_white_recolours_blender_and_other_looks_put_its_colours_back(self) -> None:
        factory: dict[str, Value] = colours_of(self.blender_theme_tree)
        # Light and dark leave Blender's theme alone.
        self.native.apply(self.theme.LIGHT)
        self.native.apply(self.theme.DARK)
        self.assertEqual(colours_of(self.blender_theme_tree), factory)
        self.native.apply(self.theme.WHITE)
        white: dict[str, Value] = colours_of(self.blender_theme_tree)
        path: str
        value: Value
        for path, value in white.items():
            if path.startswith(("bone_color_sets", "collection_color")):
                # The user's own colour tags stay.
                self.assertEqual(value, factory[path], path)
                continue
            self.assertEqual(len(value), len(factory[path]), path)
            self.assertNotEqual(family(value), "other", (path, value))
            self.assertEqual(value, self.native.recolored(path, factory[path]), path)
        # A struct at its parent's address is still reached.
        self.assertGreater(min(white["topbar.space.back"]), 0.95)
        self.assertNotEqual(white["user_interface.editor_border"], factory["user_interface.editor_border"])
        # White again starts from the factory colours, not from its own.
        self.native.apply(self.theme.WHITE)
        self.assertEqual(colours_of(self.blender_theme_tree), white)
        self.native.apply(self.theme.DARK)
        self.assertEqual(colours_of(self.blender_theme_tree), factory)
        self.native.apply(self.theme.WHITE)
        self.assertEqual(colours_of(self.blender_theme_tree), white)
        self.native.apply(self.theme.LIGHT)
        self.assertEqual(colours_of(self.blender_theme_tree), factory)

    def test_a_colour_blender_refuses_does_not_stop_the_rest(self) -> None:
        class Stubborn(Struct):
            def __setattr__(self, name: str, value: object) -> None:
                if name == "inner" and hasattr(self, "bl_rna"):
                    raise TypeError("read-only")
                super().__setattr__(name, value)

        tree: Struct = Struct(
            user_interface=Struct(
                wcol_menu_back=Stubborn(inner=(0.09, 0.09, 0.09, 1.0), text=(0.8, 0.8, 0.8)),
                editor_border=(0.0863, 0.0863, 0.0863),
            )
        )
        self.bpy.context.preferences.themes = [tree]
        self.native.apply(self.theme.WHITE)
        found: dict[str, Value] = colours_of(tree)
        self.assertEqual(found["user_interface.wcol_menu_back.inner"], (0.09, 0.09, 0.09, 1.0))
        self.assertEqual(found["user_interface.wcol_menu_back.text"], self.theme.WHITE.text[:3])
        self.assertGreater(found["user_interface.editor_border"][0], 0.8)


if __name__ == "__main__":
    unittest.main()
