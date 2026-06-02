from __future__ import annotations

from typing import NamedTuple

from pptx.dml.color import RGBColor


class Palette(NamedTuple):
    name: str
    primary: str
    secondary: str
    accent: str
    bg: str
    text_dark: str
    text_light: str


PALETTES: dict[str, Palette] = {
    "accenture_default": Palette(
        name="Accenture Default",
        primary="#A100FF",
        secondary="#0A2540",
        accent="#7B2FFF",
        bg="#F5F0FA",
        text_dark="#1A1A2E",
        text_light="#FFFFFF",
    ),
    "accenture_bold": Palette(
        name="Accenture Bold",
        primary="#A100FF",
        secondary="#460073",
        accent="#D966FF",
        bg="#F8F4FC",
        text_dark="#2D004D",
        text_light="#FFFFFF",
    ),
    "accenture_executive": Palette(
        name="Accenture Executive",
        primary="#7B2FFF",
        secondary="#0A2540",
        accent="#A100FF",
        bg="#F0F2F5",
        text_dark="#1A1A2E",
        text_light="#FFFFFF",
    ),
    "accenture_soft": Palette(
        name="Accenture Soft",
        primary="#B44DFF",
        secondary="#2D1B4E",
        accent="#D199FF",
        bg="#FAF7FF",
        text_dark="#2D1B4E",
        text_light="#FFFFFF",
    ),
    "accenture_navy": Palette(
        name="Accenture Navy",
        primary="#A100FF",
        secondary="#0D1B2A",
        accent="#5C33FF",
        bg="#F0F2F5",
        text_dark="#0D1B2A",
        text_light="#FFFFFF",
    ),
    "purple_slate": Palette(
        name="Purple Slate",
        primary="#8B5CF6",
        secondary="#1E293B",
        accent="#A78BFA",
        bg="#F8FAFC",
        text_dark="#1E293B",
        text_light="#FFFFFF",
    ),
    "deep_violet": Palette(
        name="Deep Violet",
        primary="#6D28D9",
        secondary="#1F1147",
        accent="#8B5CF6",
        bg="#FAF5FF",
        text_dark="#1F1147",
        text_light="#FFFFFF",
    ),
    "royal_purple": Palette(
        name="Royal Purple",
        primary="#9333EA",
        secondary="#312E81",
        accent="#C084FC",
        bg="#FAFAFE",
        text_dark="#312E81",
        text_light="#FFFFFF",
    ),
    "midnight_purple": Palette(
        name="Midnight Purple",
        primary="#A100FF",
        secondary="#1A0533",
        accent="#7C3AED",
        bg="#F3F0F7",
        text_dark="#1A0533",
        text_light="#FFFFFF",
    ),
    "indigo_plum": Palette(
        name="Indigo Plum",
        primary="#6366F1",
        secondary="#3B0764",
        accent="#A855F7",
        bg="#F5F3FF",
        text_dark="#3B0764",
        text_light="#FFFFFF",
    ),
    "burgundy_luxury": Palette(
        name="Burgundy Luxury",
        primary="#5D1D2E",
        secondary="#951233",
        accent="#C15937",
        bg="#FAF7F2",
        text_dark="#5D1D2E",
        text_light="#FFFFFF",
    ),
    "classic_navy": Palette(
        name="Classic Navy",
        primary="#1C2833",
        secondary="#2E4053",
        accent="#7B2FFF",
        bg="#F4F6F6",
        text_dark="#1C2833",
        text_light="#FFFFFF",
    ),
    "warm_blush": Palette(
        name="Warm Blush",
        primary="#A49393",
        secondary="#4A3F3F",
        accent="#E8B4B8",
        bg="#FAF7F2",
        text_dark="#4A3F3F",
        text_light="#FFFFFF",
    ),
}

_DEFAULT_PALETTE_ID = "accenture_default"


def get_palette(palette_id: str | None) -> Palette:
    if palette_id and palette_id in PALETTES:
        return PALETTES[palette_id]
    return PALETTES[_DEFAULT_PALETTE_ID]


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def palette_rgb(palette_id: str | None, field: str) -> RGBColor:
    palette = get_palette(palette_id)
    hex_value: str = getattr(palette, field)
    r, g, b = hex_to_rgb(hex_value)
    return RGBColor(r, g, b)
