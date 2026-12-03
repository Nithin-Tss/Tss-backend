from rest_framework import serializers

from .registry import THEME_SETTINGS, VALUE_CLEANERS
from .section_options import _opt
from .blocks import TEXT_PRESETS

# ---------------------------------------------------------------------------
# Page builder: fonts, text options and button options. Options marked
# "theme_default" start empty/at their default and then follow the theme
# settings; the customizer shows "Reset to theme default" once one is changed.
# ---------------------------------------------------------------------------

# key, label, CSS font stack, Google Fonts family (None = no download), weights to load
FONTS = [
    ("system", "System default", 'system-ui,-apple-system,"Segoe UI",Roboto,sans-serif', None, ""),
    ("serif", "Serif (default)", 'Georgia,"Times New Roman",serif', None, ""),
    ("mono", "Monospace (default)", 'ui-monospace,SFMono-Regular,Menlo,Consolas,monospace', None, ""),
    ("arial", "Arial", "Arial,Helvetica,sans-serif", None, ""),
    ("georgia", "Georgia", "Georgia,serif", None, ""),
    ("verdana", "Verdana", "Verdana,Geneva,sans-serif", None, ""),
    ("trebuchet", "Trebuchet MS", '"Trebuchet MS",Helvetica,sans-serif', None, ""),
    ("times", "Times New Roman", '"Times New Roman",Times,serif', None, ""),
    ("inter", "Inter", '"Inter",system-ui,sans-serif', "Inter", "300;400;500;600;700;800"),
    ("poppins", "Poppins", '"Poppins",system-ui,sans-serif', "Poppins", "300;400;500;600;700;800"),
    ("roboto", "Roboto", '"Roboto",system-ui,sans-serif', "Roboto", "300;400;500;700"),
    ("open-sans", "Open Sans", '"Open Sans",system-ui,sans-serif', "Open Sans", "300;400;500;600;700;800"),
    ("montserrat", "Montserrat", '"Montserrat",system-ui,sans-serif', "Montserrat", "300;400;500;600;700;800"),
    ("lato", "Lato", '"Lato",system-ui,sans-serif', "Lato", "300;400;700"),
    ("dm-sans", "DM Sans", '"DM Sans",system-ui,sans-serif', "DM Sans", "300;400;500;600;700;800"),
    ("raleway", "Raleway", '"Raleway",system-ui,sans-serif', "Raleway", "300;400;500;600;700;800"),
    ("nunito", "Nunito", '"Nunito",system-ui,sans-serif', "Nunito", "300;400;500;600;700;800"),
    ("work-sans", "Work Sans", '"Work Sans",system-ui,sans-serif', "Work Sans", "300;400;500;600;700;800"),
    ("manrope", "Manrope", '"Manrope",system-ui,sans-serif', "Manrope", "300;400;500;600;700;800"),
    ("rubik", "Rubik", '"Rubik",system-ui,sans-serif', "Rubik", "300;400;500;600;700;800"),
    ("space-grotesk", "Space Grotesk", '"Space Grotesk",system-ui,sans-serif', "Space Grotesk", "300;400;500;600;700"),
    ("oswald", "Oswald", '"Oswald",Impact,sans-serif', "Oswald", "300;400;500;600;700"),
    ("playfair", "Playfair Display", '"Playfair Display",Georgia,serif', "Playfair Display", "400;500;600;700;800"),
    ("merriweather", "Merriweather", '"Merriweather",Georgia,serif', "Merriweather", "300;400;700"),
    ("lora", "Lora", '"Lora",Georgia,serif', "Lora", "400;500;600;700"),
    ("pt-serif", "PT Serif", '"PT Serif",Georgia,serif', "PT Serif", "400;700"),
    ("libre-baskerville", "Libre Baskerville", '"Libre Baskerville",Georgia,serif', "Libre Baskerville", "400;700"),
]
FONT_KEYS = {f[0] for f in FONTS}


def _clean_font(spec, value, where):
    if value in ("", None):
        return ""
    if value not in FONT_KEYS:
        raise serializers.ValidationError(f"{where} is not one of the available fonts.")
    return value


def _clean_font_size(spec, value, where):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise serializers.ValidationError(f"{where} must be a number.")
    value = int(value)
    if value != 0 and not spec["min"] <= value <= spec["max"]:
        raise serializers.ValidationError(f"{where} must be between {spec['min']} and {spec['max']}, or 0 for the theme size.")
    return value


VALUE_CLEANERS.update({"font": _clean_font, "font_size": _clean_font_size})

_WEIGHTS = ["", "300", "400", "500", "600", "700", "800"]
_WEIGHT_LABELS = {"": "Theme default", "300": "Light", "400": "Regular", "500": "Medium", "600": "Semi-bold", "700": "Bold", "800": "Extra bold"}
_TRANSFORMS = ["", "none", "uppercase", "lowercase", "capitalize"]
_TRANSFORM_LABELS = {"": "Theme default", "none": "As typed", "uppercase": "UPPERCASE", "lowercase": "lowercase", "capitalize": "Capitalize"}
def _td(group, type_, label, default, **extra):
    """An option that follows the theme until changed."""
    return _opt(group, type_, label, default, theme_default=True, **extra)


def text_settings(presets=TEXT_PRESETS):
    """Text options for a block: font, size, weight, style, colour, spacing, alignment, shadow, links."""
    return {
        "t_font": _td("text", "font", "Font", ""),
        "t_size": _td("text", "font_size", "Font size (desktop)", 0, min=10, max=96, unit="px", presets=presets,
                      help="Theme uses the theme's size."),
        "t_size_mobile": _td("text", "font_size", "Font size (mobile)", 0, min=10, max=96, unit="px", presets=presets),
        "t_weight": _td("text", "select", "Font weight", "", options=_WEIGHTS, labels=_WEIGHT_LABELS),
        "t_italic": _td("text", "checkbox", "Italic", False),
        "t_underline": _td("text", "checkbox", "Underline", False),
        "t_strike": _td("text", "checkbox", "Strikethrough", False),
        "t_transform": _td("text", "select", "Letter case", "", options=_TRANSFORMS, labels=_TRANSFORM_LABELS),
        "t_color": _td("text", "color_optional", "Text colour", ""),
        "t_line_height": _td(
            "text", "select", "Line height", "", options=["", "1", "1.2", "1.4", "1.6", "1.8", "2"],
            labels={"": "Theme default", "1": "1 (tight)", "1.6": "1.6 (normal)", "2": "2 (loose)"},
        ),
        "t_letter_spacing": _td("text", "range", "Letter spacing", 0, min=-2, max=12, unit="px"),
        "t_word_spacing": _td("text", "range", "Word spacing", 0, min=0, max=24, unit="px"),
        "t_align": _td(
            "text", "select", "Text alignment", "", options=["", "left", "center", "right", "justify"],
            labels={"": "Auto"}, ui="segmented",
        ),
        "t_shadow": _td("text", "select", "Text shadow", "none", options=["none", "soft", "strong"], ui="segmented"),
        "t_link_color": _td("text", "color_optional", "Link colour", ""),
        "t_link_hover": _td("text", "checkbox", "Underline links only on hover", False,
                            help="Off: links are always underlined."),
    }


def section_text_settings():
    """Text options for a whole section: its fonts, shadow and links."""
    return {
        "t_heading_font": _td("text", "font", "Heading font", ""),
        "t_body_font": _td("text", "font", "Body font", ""),
        "t_shadow": _td("text", "select", "Text shadow", "none", options=["none", "soft", "strong"], ui="segmented"),
        "t_link_color": _td("text", "color_optional", "Link colour", ""),
        "t_link_hover": _td("text", "checkbox", "Underline links only on hover", False),
    }


BUTTON_ICONS = ["", "arrow", "cart", "bag", "heart", "star", "check", "external", "mail", "phone", "download"]


def button_settings():
    """Button style, colours, size, shape, typography, effects and alignment."""
    return {
        "b_icon": _td("button", "select", "Icon", "", options=BUTTON_ICONS, labels={"": "No icon", "external": "External link"}),
        "b_icon_position": _td("button", "select", "Icon position", "right", options=["left", "right"], ui="segmented",
                               show_if={"b_icon": "*"}),
        "b_style": _td(
            "button", "select", "Style", "", options=["", "filled", "outline", "soft", "text", "link"],
            labels={"": "Theme default", "soft": "Soft (light background)", "text": "Text only", "link": "Link style"},
        ),
        "b_bg": _td("button", "color_optional", "Background colour", ""),
        "b_text": _td("button", "color_optional", "Text colour", ""),
        "b_border": _td("button", "color_optional", "Border colour", ""),
        "b_hover_bg": _td("button", "color_optional", "Hover background", ""),
        "b_hover_text": _td("button", "color_optional", "Hover text colour", ""),
        "b_hover_border": _td("button", "color_optional", "Hover border colour", ""),
        "b_size": _td("button", "select", "Size", "", options=["", "small", "medium", "large"], labels={"": "Theme"}, ui="segmented"),
        "b_height": _td("button", "number", "Custom height", 0, min=0, max=96, unit="px", help="0 uses the size above."),
        "b_padding_x": _td("button", "number", "Side padding", 0, min=0, max=80, unit="px", help="0 uses the size above."),
        "b_radius": _td(
            "button", "select", "Corners", "", options=["", "square", "slight", "rounded", "pill"],
            labels={"": "Theme", "slight": "Slight"}, ui="segmented",
        ),
        # "" follows the theme's border width; saved numbers from before are read by _coerce
        "b_border_width": _td("button", "select", "Border width", "", options=["", "0", "1", "2", "3", "4"],
                              labels={"": "Theme", "0": "None", "1": "1px", "2": "2px", "3": "3px", "4": "4px"},
                              ui="segmented", int_legacy=1),
        "b_full_width": _td("button", "checkbox", "Full width", False),
        "b_font": _td("button", "font", "Font", ""),
        "b_font_size": _td("button", "font_size", "Font size", 0, min=10, max=40, unit="px",
                           presets={"Small": 13, "Medium": 15, "Large": 17, "Extra large": 20}),
        "b_weight": _td("button", "select", "Font weight", "", options=_WEIGHTS, labels=_WEIGHT_LABELS),
        "b_transform": _td("button", "select", "Letter case", "", options=_TRANSFORMS, labels=_TRANSFORM_LABELS),
        "b_shadow": _td("button", "select", "Shadow", "none", options=["none", "soft", "strong"], ui="segmented"),
        "b_hover": _td(
            "button", "select", "Hover effect", "", options=["", "none", "lift", "darken", "grow"],
            labels={"": "Theme default"},
        ),
        "b_speed": _td("button", "range", "Transition speed", 150, min=0, max=600, step=50, unit="ms"),
        "b_align": _td("button", "select", "Button alignment", "", options=["", "left", "center", "right"],
                       labels={"": "Auto"}, ui="segmented"),
        "b_gap": _td("button", "range", "Space between buttons", 12, min=0, max=48, step=2, unit="px",
                     help="When two buttons sit side by side."),
    }


# Theme-wide defaults new sections and blocks start with
THEME_SETTINGS.update({
    "heading_font": {"type": "font", "label": "Heading font", "default": "playfair"},
    "body_font": {"type": "font", "label": "Body font", "default": "system"},
    "base_font_size": {"type": "number", "label": "Base font size", "default": 16, "min": 12, "max": 22, "unit": "px",
                       "help": "The size of normal text across the store."},
    "button_style": {"type": "select", "label": "Button style", "default": "filled",
                     "options": ["filled", "outline", "soft", "text", "link"],
                     "labels": {"soft": "Soft (light background)", "text": "Text only", "link": "Link style"}},
    "button_bg": {"type": "color_optional", "label": "Button colour", "default": "", "help": "None uses the accent colour."},
    "button_text": {"type": "color_optional", "label": "Button text colour", "default": ""},
    "button_radius": {"type": "select", "label": "Button corners", "default": "slight", "ui": "segmented",
                      "options": ["square", "slight", "rounded", "pill"], "labels": {"slight": "Slight"}},
    "button_hover": {"type": "select", "label": "Button hover effect", "default": "darken",
                     "options": ["none", "lift", "darken", "grow"]},
})


