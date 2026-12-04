import re
import uuid

from rest_framework import serializers

from .registry import PAGES, SECTIONS, VALUE_CLEANERS, _ALIGN, _COLOR
from .sanitize import sanitize_html, sanitize_embed

# ---------------------------------------------------------------------------
# Page builder: extra setting types
# ---------------------------------------------------------------------------


def _clean_id_list(spec, value, where):
    limit = spec.get("max", 24)
    if not isinstance(value, list) or len(value) > limit:
        raise serializers.ValidationError(f"{where} must be a list of at most {limit} items.")
    ids = []
    for item in value:
        try:
            ids.append(str(uuid.UUID(str(item))))
        except ValueError:
            raise serializers.ValidationError(f"{where} contains an invalid id.")
    return list(dict.fromkeys(ids))


def _html_cleaner(cleaner):
    def clean(spec, value, where):
        if not isinstance(value, str):
            raise serializers.ValidationError(f"{where} must be text.")
        if len(value) > spec.get("max", 20000):
            raise serializers.ValidationError(f"{where} is too long.")
        return cleaner(value).strip()

    return clean


VALUE_CLEANERS.update({
    "products": _clean_id_list,
    "collections": _clean_id_list,
    "richtext": _html_cleaner(sanitize_html),
    "embed": _html_cleaner(sanitize_embed),
})


# A section the owner names and fills with any blocks, in any order
SECTIONS["custom"] = {
    "name": "Custom section",
    "pages": PAGES,
    "settings": {
        "heading": {"type": "text", "label": "Section name", "default": "New section", "max": 200},
        "show_heading": {"type": "checkbox", "label": "Show the name as a heading", "default": True},
        "text_alignment": dict(_ALIGN, default="left"),
    },
    "blocks": {
        "heading": {
            "name": "Heading",
            "settings": {
                "text": {"type": "text", "label": "Text", "default": "Heading", "max": 300},
                "size": {"type": "select", "label": "Size", "options": ["small", "medium", "large"], "default": "medium"},
            },
        },
        "text": {
            "name": "Text",
            "settings": {
                "body": {"type": "richtext", "label": "Text", "default": "<p>Write something here.</p>", "max": 20000},
            },
        },
        "image": {
            "name": "Image",
            "settings": {
                "image_url": {"type": "image", "label": "Image", "default": ""},
                "alt": {"type": "text", "label": "Description (for screen readers)", "default": "", "max": 300},
                "link": {"type": "url", "label": "Link (optional)", "default": ""},
            },
        },
        "button": {
            "name": "Button",
            "settings": {
                "label": {"type": "text", "label": "Button text", "default": "Shop now", "max": 100},
                "link": {"type": "url", "label": "Button link", "default": "/collections/all"},
                "style": {"type": "select", "label": "Style", "options": ["filled", "outline"], "default": "filled"},
            },
        },
        "products": {
            "name": "Product list",
            "settings": {
                "products": {"type": "products", "label": "Products", "default": [], "max": 24},
                "columns": {"type": "range", "label": "Columns on desktop", "min": 2, "max": 5, "default": 4},
            },
        },
        "collections": {
            "name": "Collection list",
            "settings": {
                "collections": {"type": "collections", "label": "Collections", "default": [], "max": 12},
            },
        },
        "html": {
            "name": "Custom HTML / embed",
            "settings": {
                "html": {"type": "embed", "label": "HTML or embed code", "default": "", "max": 20000},
            },
        },
    },
    "max_blocks": 30,
}


# ---------------------------------------------------------------------------
# Page builder: section options. Every option has a group for the customizer
# ("content", "layout", "style", "advanced"); "ui", "unit", "help", "labels"
# and "show_if" only affect how the customizer shows it.
# ---------------------------------------------------------------------------

_ANCHOR = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_CSS_CLASSES = re.compile(r"^[A-Za-z0-9_\- ]*$")


def _clean_optional_color(spec, value, where):
    if value in ("", None):
        return ""
    if not isinstance(value, str) or not _COLOR.match(value.strip()):
        raise serializers.ValidationError(f"{where} must be a color like #1A2B3C, or empty.")
    return value.strip().upper()


def _clean_anchor(spec, value, where):
    if not isinstance(value, str):
        raise serializers.ValidationError(f"{where} must be text.")
    value = value.strip().lstrip("#").lower()
    if value and (len(value) > spec.get("max", 50) or not _ANCHOR.match(value)):
        raise serializers.ValidationError(f"{where} may only use letters, numbers, - and _.")
    return value


def _clean_css_class(spec, value, where):
    if not isinstance(value, str):
        raise serializers.ValidationError(f"{where} must be text.")
    value = " ".join(value.split())
    if len(value) > spec.get("max", 100) or not _CSS_CLASSES.match(value):
        raise serializers.ValidationError(f"{where} may only use letters, numbers, -, _ and spaces.")
    return value


def _clean_number(spec, value, where):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise serializers.ValidationError(f"{where} must be a number.")
    if not spec["min"] <= value <= spec["max"]:
        raise serializers.ValidationError(f"{where} must be between {spec['min']} and {spec['max']}.")
    return int(value)


VALUE_CLEANERS.update({
    "color_optional": _clean_optional_color,
    "anchor": _clean_anchor,
    "css_class": _clean_css_class,
    "number": _clean_number,
})


# Custom CSS (Theme settings and each section's Advanced options) is untrusted: it goes into a <style> tag,
# so nothing may close the tag, load other files, run script or reach outside its braces.
_CSS_BANNED = re.compile(r"<|>\s*<|\\|@import|@charset|@namespace|expression\s*\(|javascript:|vbscript:|behavior\s*:"
                         r"|-moz-binding|image-set\s*\(|src\s*\(", re.I)
_CSS_URL = re.compile(r"url\(\s*(['\x22]?)([^)]*)\)", re.I)
_CSS_SKIPPED = re.compile(r"/\*.*?\*/|\x22[^\x22\n]*\x22|'[^'\n]*'", re.S)


def custom_css_problem(css):
    """Why a custom CSS value can't be used, or None when it is safe."""
    if _CSS_BANNED.search(css):
        return "can't contain <, \\, @import, @charset, @namespace, expression(), script links or src()."
    for _quote, address in _CSS_URL.findall(css):
        if not address.strip().strip("'\x22").startswith("https://"):
            return "can only load pictures and fonts from https:// addresses."
    if css.lower().count("url(") != len(_CSS_URL.findall(css)):
        return "has a url( that is not closed."
    # Braces are counted outside strings and comments, which the browser skips too
    bare = _CSS_SKIPPED.sub("", css)
    if any(mark in bare for mark in ("'", '"', "/*", "*/")):
        return "has an unclosed quote or comment."
    depth = 0
    for char in bare:
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth < 0:
            return "has a } without its {."
    if depth:
        return "has a { without its }."
    return None


def _clean_css(spec, value, where):
    if not isinstance(value, str):
        raise serializers.ValidationError(f"{where} must be text.")
    value = value.strip()
    if len(value) > spec["max"]:
        raise serializers.ValidationError(f"{where} can be at most {spec['max']} characters.")
    problem = custom_css_problem(value)
    if problem:
        raise serializers.ValidationError(f"{where} {problem}")
    return value


VALUE_CLEANERS["css"] = _clean_css


# The product card's elements, in order. "-vendor" is switched off. "" keeps each section's own card as it is.
CARD_ELEMENTS = ["image", "vendor", "title", "rating", "price", "stock", "button", "wishlist"]


def _clean_card_elements(spec, value, where):
    if not isinstance(value, str):
        raise serializers.ValidationError(f"{where} must be text.")
    seen, out = set(), []
    for part in value.split(","):
        part = part.strip()
        name = part.lstrip("-")
        if not part:
            continue
        if name not in CARD_ELEMENTS:
            raise serializers.ValidationError(f"{where}: {name} is not a card element.")
        if name not in seen:
            seen.add(name)
            out.append(part)
    # Elements missing from the list go at the end, switched off, so the list is always complete
    out += [f"-{name}" for name in CARD_ELEMENTS if name not in seen] if out else []
    return ",".join(out)


VALUE_CLEANERS["card_elements"] = _clean_card_elements


