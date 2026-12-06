"""Icon blend-state regressions without starting Blender or using a GPU."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from collections.abc import MutableSequence
from importlib import import_module
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, patch

if TYPE_CHECKING:
    from drawing_app.core.state import AppState
    from drawing_app.core.theme import Palette

ROOT: Path = Path(__file__).resolve().parents[1]
# paint.py loads numpy; loaded here first, it is not loaded again under each test's module table.
import_module("numpy")


class IconRenderingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gpu: MagicMock = MagicMock()
        self.blf: MagicMock = MagicMock()
        self.bpy: MagicMock = MagicMock()
        self.batch: MagicMock = MagicMock()
        self.blend: str = "ALPHA"
        self.gpu.state.blend_get.side_effect = self.get_blend
        self.gpu.state.blend_set.side_effect = self.set_blend
        blender: ModuleType = ModuleType("_icon_test.core.blender")
        setattr(blender, "gpu", self.gpu)
        setattr(blender, "blf", self.blf)
        setattr(blender, "bpy", self.bpy)
        setattr(blender, "batch_for_shader", MagicMock(return_value=self.batch))
        setattr(blender, "Matrix", MagicMock())
        # The app's state, its looks, and the chat's line shapes are the real modules.
        state: ModuleType = self.load("_icon_test.core.state", "app/drawing_app/core/state.py", {})
        self.app: AppState = cast("AppState", state.get_state())
        theme_spec: ModuleSpec | None = importlib.util.spec_from_file_location(
            "_icon_test.core.theme", ROOT / "app/drawing_app/core/theme.py"
        )
        assert theme_spec is not None and theme_spec.loader is not None
        theme: ModuleType = importlib.util.module_from_spec(theme_spec)
        spec: ModuleSpec | None = importlib.util.spec_from_file_location(
            "_icon_test.ui.paint", ROOT / "app/drawing_app/ui/paint.py"
        )
        assert spec is not None and spec.loader is not None
        self.paint: ModuleType = importlib.util.module_from_spec(spec)
        vector: ModuleType = self.load("_icon_test.ui.vector", "app/drawing_app/ui/vector.py", {})
        glyphs: ModuleType = self.load(
            "_icon_test.ui.glyphs", "app/drawing_app/ui/glyphs.py", {vector.__name__: vector}
        )
        modules: dict[str, ModuleType] = {
            blender.__name__: blender,
            state.__name__: state,
            theme_spec.name: theme,
            vector.__name__: vector,
            glyphs.__name__: glyphs,
        }
        with patch.dict(sys.modules, modules):
            theme_spec.loader.exec_module(theme)
            spec.loader.exec_module(self.paint)
        setattr(self.paint, "_FONT", 0)

    @staticmethod
    def load(name: str, path: str, modules: dict[str, ModuleType]) -> ModuleType:
        spec: ModuleSpec | None = importlib.util.spec_from_file_location(name, ROOT / path)
        assert spec is not None and spec.loader is not None
        result: ModuleType = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {**modules, name: result}):
            spec.loader.exec_module(result)
        return result

    def get_blend(self) -> str:
        return self.blend

    def set_blend(self, mode: str) -> None:
        self.blend = mode

    def finish_text(self, _font: int, _label: str) -> None:
        self.blend = "NONE"

    def assert_alpha_draw(self, _shader: MagicMock) -> None:
        self.assertEqual(self.blend, "ALPHA")

    def assert_premultiplied_draw(self, _shader: MagicMock) -> None:
        self.assertEqual(self.blend, "ALPHA_PREMULT")

    def test_label_preserves_blending_for_following_icons(self) -> None:
        self.blf.draw.side_effect = self.finish_text
        self.paint.text("Drawing", 0, 0)
        self.assertEqual(self.blend, "ALPHA")
        self.blf.draw.assert_called_once()

    def test_all_raster_icons_draw_transparently_even_after_blending_is_disabled(self) -> None:
        # The classic looks draw the pictures as they are.
        self.app.theme = "light"
        name: str
        for name in ("paint", "pipe", "plane"):
            with self.subTest(icon=name):
                self.blend = "NONE"
                self.bpy.data.images.load.return_value.alpha_mode = "STRAIGHT"
                self.batch.draw.side_effect = self.assert_alpha_draw
                self.paint.icon(name, 0, 0, 32)
                self.assertEqual(self.blend, "NONE")

    def test_premultiplied_image_restores_blending_even_on_failure(self) -> None:
        self.app.theme = "light"
        self.bpy.data.images.load.return_value.alpha_mode = "PREMUL"
        self.batch.draw.side_effect = self.assert_premultiplied_draw
        self.paint.image("brush_sphere.png", 0, 0, 32)
        self.assertEqual(self.blend, "ALPHA")
        self.batch.draw.side_effect = RuntimeError("draw failed")
        with self.assertRaises(RuntimeError):
            self.paint.image("brush_sphere.png", 0, 0, 32)
        self.assertEqual(self.blend, "ALPHA")

    def test_grease_pencil_uses_original_geometry_instead_of_text(self) -> None:
        self.app.theme = "light"
        self.paint.icon("grease", 0, 0, 32)
        self.batch.draw.assert_called_once()
        self.blf.draw.assert_not_called()
        self.assertIn(("grease", ""), self.paint._ICON_BATCHES)

    def test_white_look_redraws_icons_in_its_own_colours(self) -> None:
        self.app.theme = "white"
        self.paint.icon("grease", 0, 0, 32)
        self.assertIn(("grease", "white"), self.paint._ICON_BATCHES)
        shades: list[tuple[float, float, float, float]] = self.paint.batch_for_shader.call_args.args[2]["color"]
        look: Palette = cast("Palette", self.paint.colors())
        shade: tuple[float, float, float, float]
        for shade in shades:
            # Every vertex is black, a grey, or the violet accent.
            grey: bool = max(shade[:3]) - min(shade[:3]) < 0.06
            self.assertTrue(grey or shade[:3] == look.focus[:3], shade)

    def test_white_look_draws_picture_icons_from_a_recoloured_texture(self) -> None:
        self.app.theme = "white"
        picture: MagicMock = self.bpy.data.images.load.return_value
        picture.alpha_mode = "STRAIGHT"
        picture.size = (2, 1)
        # One bright blue pixel and one half-transparent white one.
        source: list[float] = [0.1, 0.3, 0.9, 1.0, 1.0, 1.0, 1.0, 0.5]

        def fill(target: MutableSequence[float]) -> None:
            target[:] = source

        picture.pixels.foreach_get.side_effect = fill
        self.batch.draw.side_effect = self.assert_premultiplied_draw
        self.assertTrue(self.paint.image("brush_oval.png", 0, 0, 32))
        self.assertEqual(self.blend, "ALPHA")
        self.gpu.texture.from_image.assert_not_called()
        self.gpu.types.GPUTexture.assert_called_once()
        self.assertTrue(self.paint.image("brush_oval.png", 0, 0, 32))
        # The recoloured picture is built once and kept.
        self.gpu.types.GPUTexture.assert_called_once()
        pixels: list[float] = [float(value) for value in self.gpu.types.Buffer.call_args.args[2]]
        # Blue became a violet: red and blue above green. White stayed white, premultiplied by its alpha.
        self.assertGreater(pixels[0], pixels[1])
        self.assertGreater(pixels[2], pixels[1])
        value: float
        for value in pixels[4:8]:
            self.assertAlmostEqual(value, 0.5, places=5)


if __name__ == "__main__":
    unittest.main()
