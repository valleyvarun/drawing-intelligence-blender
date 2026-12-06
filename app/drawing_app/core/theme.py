"""Colours of the app's looks: light, dark, and white.

Light and dark share their panel colours and differ only in the viewport. White is a calm white
interface in four colours: white, light grey, violet, and black.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TypeAlias

from .state import get_state, srgb_to_linear

Rgb: TypeAlias = tuple[float, float, float]
Color: TypeAlias = tuple[float, float, float, float]
Axes: TypeAlias = tuple[Rgb, Rgb, Rgb]


def tone(code: str, alpha: float = 1.0) -> Color:
    """Colour of a hex code such as "#9731b0", as shown on screen."""
    value: int = int(code.lstrip("#"), 16)
    return ((value >> 16) / 255.0, ((value >> 8) & 255) / 255.0, (value & 255) / 255.0, alpha)


def _grey(value: float, alpha: float = 1.0) -> Color:
    return (value, value, value, alpha)


@dataclass(frozen=True)
class Chat:
    """The chat panel's colours, named as the Crayon plug-in's Agent tab names them."""

    # Text: normal, softer (icons at rest), and hints such as times and placeholders.
    ink: Color
    ink2: Color
    muted: Color
    # Cards (the message box, menus, questions), the page behind the conversation, and wells (the user's
    # message, code, notices, the send button at rest).
    surface: Color
    page: Color
    well: Color
    # Under the pointer and while pressed; chosen things and the stop button, at rest and under the pointer.
    hover: Color
    press: Color
    soft: Color
    soft_hover: Color
    # Hairlines and the edges of cards.
    line: Color
    line2: Color
    # The accent, the lighter end of the tick's gradient, its tint, its focus ring, and what is drawn on it.
    accent: Color
    accent_light: Color
    accent_soft: Color
    accent_ring: Color
    on_accent: Color
    # Failures and the tint behind them.
    danger: Color
    danger_soft: Color
    # Under menus, behind the cross on a picture's corner, and the scroll thumb.
    shadow: Color
    scrim: Color
    scroll: Color


@dataclass(frozen=True)
class Palette:
    """Every colour the app draws with, by what it is used for."""

    name: str
    # Text: normal, hints, switched-off icons, and the status line over the viewport.
    text: Color
    muted: Color
    faint: Color
    status: Color
    # Panels: background, header strips, scroll thumb, and the divider at rest and while dragged.
    panel: Color
    strip: Color
    scroll: Color
    divider: Color
    active_line: Color
    # Buttons: face, under the pointer, chosen, edge, icon, and a dropdown's arrow box.
    button: Color
    button_hover: Color
    button_selected: Color
    button_border: Color
    button_icon: Color
    arrow: Color
    arrow_hover: Color
    # Dot under a chosen icon button; None draws none.
    mark: Color | None
    # Extra corner rounding on buttons and fields.
    round: float
    # Text fields: face, edge, edge while typing, and selected text.
    field: Color
    field_border: Color
    focus: Color
    selection: Color
    # Checkboxes: edge, face, the filled square and tick when on, and the tick's width.
    check_edge: Color
    check_box: Color
    check_fill: Color
    check_mark: Color
    check_width: float
    # The tick is drawn by hand, a little larger than its box.
    hand_tick: bool
    # X, Y and Z letters beside number fields.
    axis_text: tuple[Color, Color, Color]
    slider_track: Color
    slider_fill: Color
    slider_knob: Color
    # Menus and the question box.
    popup: Color
    popup_border: Color
    popup_hover: Color
    separator: Color
    dialog: Color
    dim: Color
    tooltip: Color
    tooltip_text: Color
    # Clayers rows: the active group, the active plane, and the outline of a selected row.
    row_group: Color
    row_plane: Color
    row_outline: Color
    # Chat panel.
    chat: Chat
    # Drawn icons: the cursor's two lines, confirm, cancel, and the object behind "on object".
    cross_a: Color
    cross_b: Color
    confirm: Color
    cancel: Color
    object_fill: Color
    # Tool icons are redrawn in the text and focus colours instead of their own.
    recolor: bool
    # Viewport: background, object outline, mesh wires, ruler numbers and ground marker.
    view_background: Rgb
    view_outline: Rgb
    view_wire: Rgb
    ruler_text: Rgb
    ruler_marker: Rgb
    # Brush outline under the pointer, and a stroke another tool has recognized.
    footprint: Rgb
    recognized: Rgb
    # X, Y and Z in the viewport: axis lines, ruler, gizmo and spokes.
    axes: Axes
    gizmo_back: Color
    gizmo_letter: Color
    hud: Color
    # Blender's own menus, dialogs and windows are recoloured to match.
    native: bool


_SELECTED: Color = (0.16, 0.37, 0.55, 1.0)

# Crayon's dark Agent tab, for the looks whose panels are dark.
CHAT_DARK: Chat = Chat(
    ink=tone("#ecedf0"),
    ink2=tone("#b3b7c1"),
    muted=tone("#868b97"),
    surface=tone("#202126"),
    page=tone("#18191d"),
    well=tone("#2a2b31"),
    hover=(1.0, 1.0, 1.0, 0.06),
    press=(1.0, 1.0, 1.0, 0.10),
    soft=tone("#35363e"),
    soft_hover=tone("#3e3f48"),
    line=(1.0, 1.0, 1.0, 0.08),
    line2=(1.0, 1.0, 1.0, 0.14),
    accent=tone("#b66ad0"),
    accent_light=tone("#c983da"),
    accent_soft=tone("#b66ad0", 0.17),
    accent_ring=tone("#b66ad0", 0.38),
    on_accent=tone("#ffffff"),
    danger=tone("#e5484d"),
    danger_soft=tone("#e5484d", 0.09),
    shadow=(0.0, 0.0, 0.0, 0.22),
    scrim=tone("#121419", 0.72),
    scroll=(1.0, 1.0, 1.0, 0.25),
)

LIGHT: Palette = Palette(
    name="light",
    text=_grey(0.80),
    muted=_grey(0.63),
    faint=_grey(0.43),
    status=(0.7, 0.72, 0.75, 1.0),
    panel=_grey(0.265),
    strip=_grey(0.16),
    scroll=_grey(0.50, 0.7),
    divider=_grey(0.12),
    active_line=(0.30, 0.42, 0.58, 1.0),
    button=_grey(0.16),
    button_hover=_grey(0.22),
    button_selected=_SELECTED,
    button_border=_grey(0.10),
    button_icon=_grey(0.90),
    arrow=_grey(0.21),
    arrow_hover=_grey(0.28),
    mark=None,
    round=0.0,
    field=(0.125, 0.135, 0.14, 1.0),
    field_border=_grey(0.11),
    focus=_SELECTED,
    selection=(0.25, 0.45, 0.65, 0.45),
    check_edge=_grey(0.72),
    check_box=_grey(0.72),
    check_fill=_SELECTED,
    check_mark=_grey(1.0),
    check_width=1.5,
    hand_tick=False,
    axis_text=((0.9, 0.36, 0.36, 1.0), (0.36, 0.85, 0.4, 1.0), (0.32, 0.55, 0.92, 1.0)),
    slider_track=_grey(0.12),
    slider_fill=(0.39, 0.46, 0.53, 1.0),
    slider_knob=(0.70, 0.73, 0.76, 1.0),
    popup=(0.16, 0.17, 0.18, 1.0),
    popup_border=_grey(0.06),
    popup_hover=_SELECTED,
    separator=_grey(0.30),
    dialog=(0.18, 0.19, 0.20, 1.0),
    dim=(0.0, 0.0, 0.0, 0.35),
    tooltip=_grey(0.07, 0.98),
    tooltip_text=_grey(0.80),
    row_group=(0.12, 0.36, 0.12, 1.0),
    row_plane=(0.27, 0.17, 0.23, 1.0),
    row_outline=(1.0, 0.45, 0.05, 1.0),
    chat=CHAT_DARK,
    cross_a=(0.75, 0.35, 0.35, 1.0),
    cross_b=(0.4, 0.7, 0.45, 1.0),
    confirm=(0.45, 0.86, 0.52, 1.0),
    cancel=(0.93, 0.45, 0.42, 1.0),
    object_fill=(0.22, 0.65, 0.8, 1.0),
    recolor=False,
    view_background=(0.32, 0.32, 0.32),
    view_outline=(0.02, 0.02, 0.02),
    view_wire=(0.015, 0.015, 0.015),
    ruler_text=(1.0, 0.85, 0.1),
    ruler_marker=(1.0, 0.85, 0.1),
    footprint=(1.0, 0.85, 0.2),
    recognized=(1.0, 0.38, 0.03),
    axes=(
        (170.0 / 255.0, 96.0 / 255.0, 96.0 / 255.0),
        (113.0 / 255.0, 163.0 / 255.0, 118.0 / 255.0),
        (79.0 / 255.0, 125.0 / 255.0, 160.0 / 255.0),
    ),
    gizmo_back=(0.10, 0.11, 0.12, 1.0),
    gizmo_letter=_grey(0.05),
    hud=_grey(0.9),
    native=False,
)

DARK: Palette = replace(
    LIGHT,
    name="dark",
    view_background=(0.035, 0.035, 0.04),
    view_outline=(0.9, 0.9, 0.9),
    view_wire=(0.9, 0.9, 0.9),
)

# The four colours of the white look, after the Crayon plug-in: black ink, violet, white, light grey.
INK: Color = tone("#15171c")
INK_SOFT: Color = tone("#4a505d")
VIOLET: Color = tone("#9731b0")
VIOLET_SOFT: Color = tone("#d4a9df")
PAPER: Color = tone("#ffffff")
_LINE: Color = tone("#dadde3")

# Crayon's light Agent tab in the white look's four colours: a failure is black, not red.
CHAT_WHITE: Chat = Chat(
    ink=INK,
    ink2=INK_SOFT,
    muted=tone("#878d99"),
    surface=PAPER,
    page=tone("#f6f7f9"),
    well=tone("#f1f2f5"),
    hover=tone("#10141c", 0.045),
    press=tone("#10141c", 0.08),
    soft=tone("#d9dde4"),
    soft_hover=tone("#ccd1d9"),
    line=tone("#10141c", 0.08),
    line2=tone("#10141c", 0.14),
    accent=VIOLET,
    accent_light=tone("#c983da"),
    accent_soft=tone("#9731b0", 0.10),
    accent_ring=tone("#9731b0", 0.30),
    on_accent=PAPER,
    danger=INK,
    danger_soft=tone("#10141c", 0.07),
    shadow=tone("#10141c", 0.07),
    scrim=tone("#121419", 0.72),
    scroll=tone("#10141c", 0.25),
)

WHITE: Palette = Palette(
    name="white",
    text=INK,
    muted=tone("#7b818d"),
    faint=tone("#b7bbc4"),
    status=INK_SOFT,
    panel=tone("#f6f7f9"),
    strip=PAPER,
    scroll=(INK[0], INK[1], INK[2], 0.25),
    divider=tone("#e3e5ea"),
    active_line=VIOLET,
    # Buttons rest on a soft well; the chosen one is soft grey, never the accent and never black.
    button=tone("#f1f2f5"),
    button_hover=tone("#e6e8ed"),
    button_selected=tone("#d9dde4"),
    button_border=_LINE,
    button_icon=INK,
    arrow=tone("#e9ebef"),
    arrow_hover=tone("#dfe2e8"),
    mark=VIOLET,
    round=2.0,
    field=PAPER,
    field_border=_LINE,
    focus=VIOLET,
    selection=(VIOLET[0], VIOLET[1], VIOLET[2], 0.22),
    check_edge=tone("#b9bdc6"),
    check_box=PAPER,
    check_fill=PAPER,
    check_mark=VIOLET,
    check_width=2.3,
    hand_tick=True,
    axis_text=(VIOLET, INK, tone("#878d99")),
    slider_track=tone("#e3e5ea"),
    slider_fill=VIOLET_SOFT,
    slider_knob=VIOLET,
    popup=PAPER,
    popup_border=tone("#d3d6dd"),
    popup_hover=tone("#eceef2"),
    separator=tone("#e6e8ec"),
    dialog=PAPER,
    dim=(INK[0], INK[1], INK[2], 0.25),
    tooltip=(INK[0], INK[1], INK[2], 0.96),
    tooltip_text=PAPER,
    row_group=tone("#eddcf2"),
    row_plane=tone("#e3e6eb"),
    row_outline=VIOLET,
    chat=CHAT_WHITE,
    cross_a=VIOLET,
    cross_b=tone("#878d99"),
    confirm=VIOLET,
    cancel=INK,
    object_fill=VIOLET_SOFT,
    recolor=True,
    view_background=(1.0, 1.0, 1.0),
    view_outline=INK[:3],
    view_wire=INK[:3],
    # The ruler's own shader takes linear colour: soft ink once shown.
    ruler_text=srgb_to_linear(INK_SOFT[:3]),
    ruler_marker=VIOLET[:3],
    footprint=VIOLET[:3],
    recognized=VIOLET[:3],
    # Only the four colours: X is violet, Y black, Z grey.
    axes=(VIOLET[:3], INK[:3], tone("#9aa0ab")[:3]),
    gizmo_back=PAPER,
    gizmo_letter=PAPER,
    hud=INK,
    native=True,
)

PALETTES: dict[str, Palette] = {"light": LIGHT, "dark": DARK, "white": WHITE}


def colors() -> Palette:
    """Palette of the look chosen in the app."""
    return PALETTES.get(get_state().theme, WHITE)


def mix(first: Color, second: Color, amount: float) -> Color:
    """Blend from `first` (0) to `second` (1), alpha included."""
    share: float = max(0.0, min(1.0, amount))
    # The ends are returned as they are, without rounding.
    if share <= 0.0:
        return first
    if share >= 1.0:
        return second
    return (
        first[0] + (second[0] - first[0]) * share,
        first[1] + (second[1] - first[1]) * share,
        first[2] + (second[2] - first[2]) * share,
        first[3] + (second[3] - first[3]) * share,
    )


def vivid(color: Color | Rgb) -> bool:
    """Whether a colour is clearly coloured, not a grey."""
    return max(color[0], color[1], color[2]) - min(color[0], color[1], color[2]) > 0.2


def icon_colors(source: list[Color], ink: Color, accent: Color) -> list[Color]:
    """A tool icon's vertex colours in two colours: greys become ink and bright colours the accent.

    An icon drawn in one colour is all ink. In a mixed icon the darker greys stay lighter than ink,
    so its parts can still be told apart. Alpha is kept.
    """
    plain: bool = all(vivid(color) for color in source) or not any(vivid(color) for color in source)
    soft: Color = mix(ink, PAPER, 0.62)
    brightest: float = max((max(entry[0], entry[1], entry[2]) for entry in source), default=1.0)
    result: list[Color] = []
    color: Color
    for color in source:
        target: Color
        if plain:
            # One family of colour: its lightest parts are ink, darker shades a little softer.
            target = mix(ink, soft, (brightest - max(color[0], color[1], color[2])) / 0.5)
        elif vivid(color):
            target = accent
        else:
            target = mix(ink, soft, (0.9 - (color[0] + color[1] + color[2]) / 3.0) / 0.5)
        result.append((target[0], target[1], target[2], color[3]))
    return result
