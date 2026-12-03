import re

from rest_framework import serializers

from .registry import SECTIONS, VALUE_CLEANERS
from .section_options import _opt, _choice

# ---------------------------------------------------------------------------
# Page builder: blocks. Every section can hold these blocks (after its own
# content); a custom section is made only of them. Each block also has its
# own spacing, alignment and width.
# ---------------------------------------------------------------------------

_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")


def _clean_datetime(spec, value, where):
    if not isinstance(value, str):
        raise serializers.ValidationError(f"{where} must be text.")
    value = value.strip()[:16]
    if value and not _DATETIME.match(value):
        raise serializers.ValidationError(f"{where} must be a date and time like 2026-12-31T23:59.")
    return value


VALUE_CLEANERS["datetime"] = _clean_datetime

ICONS = ["star", "heart", "truck", "shield", "gift", "leaf", "clock", "phone", "mail", "check", "return", "sparkle"]


def block_settings():
    """Spacing, alignment and width every block has."""
    return {
        "spacing_top": _opt("layout", "range", "Top spacing", 0, min=0, max=80, step=4, unit="px"),
        "spacing_bottom": _opt("layout", "range", "Bottom spacing", 0, min=0, max=80, step=4, unit="px"),
        "alignment": _choice("layout", "Alignment", ["default", "left", "center", "right"], "default", ui="segmented"),
        "width": _choice(
            "layout", "Width", ["auto", "full", "narrow"], "auto", ui="segmented",
            help="Full spans every column of a multi-column section; narrow keeps the block slim.",
        ),
    }


def _block(name, **settings):
    return {"name": name, "settings": {**settings, **block_settings()}}


BLOCKS = {
    "heading": _block(
        "Heading",
        text=_opt("content", "text", "Text", "Heading", max=300),
        size=_choice("content", "Size", ["small", "medium", "large"], "medium", ui="segmented"),
    ),
    "text": _block(
        "Text",
        body=_opt("content", "richtext", "Text", "<p>Write something here.</p>", max=20000),
    ),
    "image": _block(
        "Image",
        image_url=_opt("content", "image", "Image", ""),
        alt=_opt("content", "text", "Description (for screen readers)", "", max=300),
        link=_opt("content", "url", "Link (optional)", ""),
    ),
    "button": _block(
        "Button",
        label=_opt("content", "text", "Button text", "Shop now", max=100),
        link=_opt("content", "url", "Button link", "/collections/all"),
        new_tab=_opt("content", "checkbox", "Open in a new tab", False),
        style=_choice("content", "Style", ["filled", "outline"], "filled", ui="segmented"),
    ),
    "video": _block(
        "Video",
        url=_opt(
            "content", "url", "Video file link", "",
            help="A direct link to an .mp4 or .webm file. YouTube and Vimeo links can't play here.",
        ),
        poster=_opt("content", "image", "Cover image", "", help="Optional. Shown before the video plays."),
        autoplay=_opt("content", "checkbox", "Play automatically (muted, looping)", False),
        controls=_opt("content", "checkbox", "Show player controls", True),
    ),
    "products": _block(
        "Product list",
        products=_opt("content", "products", "Products", [], max=24),
        columns=_opt("content", "range", "Columns on desktop", 4, min=2, max=5),
    ),
    "collections": _block(
        "Collection list",
        collections=_opt("content", "collections", "Collections", [], max=12),
    ),
    "divider": _block(
        "Divider",
        line_style=_choice("content", "Line style", ["solid", "dashed", "dotted"], "solid", ui="segmented"),
        thickness=_opt("content", "range", "Thickness", 1, min=1, max=6, unit="px"),
        color=_opt("content", "color_optional", "Colour", "", help="None uses a light line."),
    ),
    "spacer": _block(
        "Spacer",
        height=_opt("content", "range", "Height", 40, min=8, max=200, step=4, unit="px"),
    ),
    "icon_text": _block(
        "Icon with text",
        icon=_choice("content", "Icon", ICONS, "star"),
        title=_opt("content", "text", "Title", "Free shipping", max=120),
        text=_opt("content", "textarea", "Text", "On all orders over ₹999."),
        icon_position=_choice("content", "Icon position", ["top", "left"], "top", ui="segmented"),
    ),
    "list": _block(
        "List",
        items=_opt("content", "textarea", "Items", "First item\nSecond item\nThird item", help="One item per line."),
        list_style=_choice("content", "Style", ["bullets", "numbers", "checks"], "bullets", ui="segmented"),
    ),
    "quote": _block(
        "Quote",
        text=_opt("content", "textarea", "Quote", "The best purchase I've made this year."),
        author=_opt("content", "text", "Author", "", max=120),
        quote_style=_choice("content", "Style", ["plain", "bordered", "highlighted"], "bordered", ui="segmented"),
    ),
    "social": _block(
        "Social links",
        instagram=_opt("content", "url", "Instagram", ""),
        facebook=_opt("content", "url", "Facebook", ""),
        x=_opt("content", "url", "X (Twitter)", ""),
        tiktok=_opt("content", "url", "TikTok", ""),
        youtube=_opt("content", "url", "YouTube", ""),
        pinterest=_opt("content", "url", "Pinterest", ""),
        linkedin=_opt("content", "url", "LinkedIn", ""),
    ),
    "countdown": _block(
        "Countdown timer",
        title=_opt("content", "text", "Title", "Sale ends in", max=120),
        end=_opt("content", "datetime", "Ends at", "", help="Uses the shopper's own time zone."),
        expired_text=_opt("content", "text", "Text after it ends", "This offer has ended.", max=200),
    ),
    "accordion": _block(
        "Accordion (FAQ)",
        items=_opt(
            "content", "textarea", "Questions and answers",
            "How long does delivery take?\nUsually 3 to 5 working days.\n\nCan I return an item?\nYes, within 30 days.",
            max=10000,
            help="Question on the first line, answer below it. Leave an empty line between questions.",
        ),
        open_first=_opt("content", "checkbox", "Open the first question", False),
    ),
    "map": _block(
        "Map or embed",
        address=_opt("content", "text", "Address", "", max=300, help="Shows this address on Google Maps."),
        embed=_opt(
            "content", "embed", "Or embed code", "", max=20000,
            help="Optional. Used instead of the address, e.g. a Google Maps or Calendly embed.",
        ),
        height=_opt("content", "range", "Height", 360, min=160, max=800, step=10, unit="px"),
    ),
    "html": _block(
        "Custom HTML",
        html=_opt("content", "embed", "HTML", "", max=20000),
    ),
    # Shopify's Icon, Menu, Marquee and Jumbo text blocks
    "icon": _block(
        "Icon",
        icon=_choice("content", "Icon", ICONS, "star"),
        size=_opt("content", "range", "Size", 40, min=16, max=96, step=2, unit="px"),
        link=_opt("content", "url", "Link (optional)", ""),
    ),
    "menu": _block(
        "Menu",
        heading=_opt("content", "text", "Heading", "", max=120),
        links=_opt("content", "menu", "Links", "Shop | /collections/all\nAbout | /pages/about", help="One link per line: Label | /page"),
        direction=_choice("content", "Direction", ["vertical", "horizontal"], "vertical", ui="segmented"),
    ),
    "marquee": _block(
        "Marquee",
        text=_opt("content", "text", "Text", "Free shipping on orders over ₹999", max=200),
        speed=_opt("content", "range", "Speed (seconds per loop)", 20, min=5, max=60, unit="s"),
        pause_on_hover=_opt("content", "checkbox", "Pause on hover", True),
    ),
    "logo": _block(
        "Logo",
        image_url=_opt("content", "image", "Logo image", ""),
        text=_opt("content", "text", "Store name (used when no image)", "", max=120),
        width=_opt("content", "range", "Width", 120, min=40, max=400, step=4, unit="px"),
        link=_opt("content", "url", "Link", "/"),
    ),
    "collection_card": _block(
        "Collection card",
        collections=_opt("content", "collections", "Collection", [], max=1),
        image_url=_opt("content", "image", "Image (optional)", ""),
        label=_opt("content", "text", "Label (optional)", "", max=120),
    ),
    "collection_link": _block(
        "Collection link",
        collections=_opt("content", "collections", "Collection", [], max=1),
        label=_opt("content", "text", "Label (optional)", "", max=120),
    ),
    "product_card": _block(
        "Product card",
        products=_opt("content", "products", "Product", [], max=1),
    ),
    "group": _block(
        "Group",
        direction=_choice("layout", "Direction", ["vertical", "horizontal"], "vertical", ui="segmented"),
        gap=_opt("layout", "range", "Gap", 16, min=0, max=64, step=2, unit="px"),
        items_align=_choice("layout", "Align items", ["start", "center", "end", "stretch"], "start", ui="segmented"),
        justify=_choice("layout", "Distribute", ["start", "center", "end", "space-between"], "start"),
        padding=_opt("layout", "range", "Inner padding", 0, min=0, max=80, step=4, unit="px"),
        background=_opt("style", "color_optional", "Background", "", help="None keeps the section background."),
        radius=_opt("style", "range", "Corner radius", 0, min=0, max=40, step=2, unit="px"),
    ),
    "jumbo_text": _block(
        "Jumbo text",
        text=_opt("content", "text", "Text", "Big, bold statement", max=200),
        size=_choice("content", "Size", ["large", "xlarge", "huge"], "xlarge", ui="segmented"),
    ),
}

for _spec in BLOCKS.values():
    _spec["generic"] = True  # the customizer offers these inside a group
BLOCKS["group"]["nests"] = True  # holds its own "children" blocks (one level deep, never another group)
MAX_GROUP_CHILDREN = 12

GENERIC_BLOCK_TYPES = set(BLOCKS)

for _type, _schema in SECTIONS.items():
    own = {k: v for k, v in _schema.get("blocks", {}).items() if k not in GENERIC_BLOCK_TYPES}
    _schema["blocks"] = {**own, **BLOCKS}
    _schema["max_blocks"] = 40

SECTIONS["slideshow"]["type_limits"] = {"slide": 8}

# The product's Additional details (allergens, storage, ...) as accordion rows
# under the description. Every product page has exactly one: it can be hidden,
# not deleted (resolve() adds it back to older saved layouts).
SECTIONS["main-product"]["blocks"] = {
    "product_info": {
        "name": "Product information",
        "settings": {
            "heading": _opt("content", "text", "Heading", "Product information", max=120, help="Leave empty for no heading."),
            "open_first": _opt("content", "checkbox", "Open the first row by default", False),
            "allow_multiple": _opt(
                "content", "checkbox", "Allow several rows open at once", False,
                help="Off: opening a row closes the one that was open.",
            ),
            "font_size": _opt("style", "range", "Font size", 16, min=12, max=24, unit="px"),
            "divider_color": _opt("style", "color_optional", "Divider color", "", help="None uses the theme's light line."),
        },
    },
    # The heart that saves the product to the shopper's wishlist (see snippets/wishlist.liquid)
    "wishlist_heart": {
        "name": "Wishlist heart",
        "settings": {
            "label": _opt("content", "text", "Label", "Add to wishlist", max=40, help="Leave empty to show only the heart."),
            "size": _opt("style", "range", "Icon size", 20, min=16, max=40, step=2, unit="px"),
            "align": _choice("style", "Position", ["left", "center", "right"], "left", ui="segmented"),
        },
    },
    # A cart icon with the number of items, for the product page (see snippets/cart.liquid). The cart's drawer and
    # checkout options are the header's "Cart icon" block's.
    "cart_icon": {
        "name": "Cart icon",
        "settings": {
            "label": _opt("content", "text", "Label (for screen readers)", "Cart", max=40),
            "show_count": _opt("content", "checkbox", "Show the number of items", True),
            "opens": _choice(
                "content", "Clicking the icon opens", ["page", "drawer"], "page", ui="segmented",
                labels={"page": "Cart page", "drawer": "Side drawer"},
            ),
            "size": _opt("style", "range", "Icon size", 24, min=18, max=40, step=2, unit="px"),
            "align": _choice("style", "Position", ["left", "center", "right"], "left", ui="segmented"),
        },
    },
    **SECTIONS["main-product"]["blocks"],
}
SECTIONS["main-product"]["type_limits"] = {"product_info": 1, "wishlist_heart": 1, "cart_icon": 1}

# The wishlist heart on product cards (snippets/wishlist.liquid) is a block the same way: the owner picks "Wishlist
# heart" in "Add block", hides it with the eye or deletes it, and the cards always show the heart while the block
# is there and visible. It works on its own: nothing in it depends on the cart icon block. (The old "Show wishlist
# heart" checkbox is gone: a saved `show_wishlist: true` is read as a Wishlist heart block, see resolve().)
# The cart icon on product cards (see snippets/product-card.liquid and snippets/cart.liquid). Nothing adds it: the
# owner picks "Cart icon" in "Add block" (one per section), hides it with the block's eye or deletes it, and the
# cards show the icon on hover while the block is there and visible.
# ---------------------------------------------------------------------------
# The product card as blocks (starter theme). Every product section (grid, carousel, collection page, promotions)
# has a built-in "Product card" block ("card_layout", one per section, see required_blocks below): its children are
# the card's parts, in order, and every one of the section's cards is drawn from it, so one setting changes that part
# on every card. resolve() adds the block to a section that was saved without it, with the parts seeded from the
# section's current card settings, so the cards look as they did. The defaults reproduce the plain card exactly (0
# and "" mean "as the theme has it"). The block can't be hidden or deleted, only its parts can. The old flat card
# settings, "Cart icon" and "Wishlist heart" blocks are only read when the block is first built (and by a section
# whose own code was edited, which keeps drawing the old card: see rendering.py).
TEXT_PRESETS = {"Small": 14, "Medium": 16, "Large": 20, "Extra large": 28}
HEADING_PRESETS = {"Small": 20, "Medium": 28, "Large": 40, "Extra large": 56}

# Where "Edit ... in theme settings" links go: a group of the theme settings panel (THEME_GROUPS)
_PRESETS_LINK = {"label": "Edit presets in theme settings", "group": "typography"}
_PRICES_LINK = {"label": "Edit price formatting in theme settings", "group": "prices"}


def _card_size(label="Custom text size"):
    return _opt("text", "range", label, 0, min=0, max=48, unit="px", box=True,
                help="0 uses the preset (or the theme's size).")


def _card_preset(link=True):
    """The theme's own text presets (Small ... Extra large), as sizes; empty follows the theme."""
    return _choice("text", "Preset", [""] + list(TEXT_PRESETS), "", labels={"": "Theme"},
                   **({"link": _PRESETS_LINK} if link else {}))


def _card_color(label="Text color"):
    return _opt("style", "color_optional", label, "")


_CARD_ALIGN = ["", "left", "center", "right"]
_CARD_ALIGN_LABELS = {"": "Theme"}


def _card_align(group="layout", label="Alignment"):
    # three icon buttons (left, center, right); none picked follows the theme
    return _choice(group, label, _CARD_ALIGN, "", ui="icons", labels=_CARD_ALIGN_LABELS)


def _card_width():
    return _choice("layout", "Width", ["fit", "fill"], "fill", ui="segmented", labels={"fit": "Fit", "fill": "Fill"})


def _card_padding():
    return {
        f"padding_{side}": _opt("padding", "range", side.capitalize(), 0, min=0, max=60, unit="px", box=True)
        for side in ("top", "bottom", "left", "right")
    }


# What each part is (shown at the top of its panel). Settings left at their defaults leave the card as it was.
CARD_CHILD_BLOCKS = {
    "card_image": {
        "name": "Media",
        "description": "Displays media from parent product",
        "settings": {
            "ratio": _choice("layout", "Aspect ratio", ["", "square", "portrait", "landscape"], "",
                             labels={"": "Auto", "square": "Square", "portrait": "Portrait", "landscape": "Landscape"},
                             help="Adjusted in some layouts. Auto follows the shape set in Theme settings > Product cards."),
            "border_style": _choice("style", "Border style", ["none", "solid"], "none", ui="segmented",
                                    labels={"none": "None", "solid": "Solid"}),
            "border_width": _opt("style", "range", "Border thickness", 1, min=1, max=8, unit="px", box=True,
                                 show_if={"border_style": "solid"}),
            "border_color": _opt("style", "color_optional", "Border color", "", show_if={"border_style": "solid"}),
            "radius": _opt("style", "range", "Corner radius", 0, min=0, max=40, unit="px", box=True),
            "hover_image": _opt("style", "checkbox", "Show the second image on hover", False,
                                help="Only for products that have a second image."),
            **_card_padding(),
        },
    },
    "card_badge": {
        "name": "Badge",
        "description": "Displays badges from parent product",
        "settings": {
            "align": _card_align(),
            "size": _card_size(),
            "color": _card_color(),
            "background": _opt("style", "color_optional", "Background color", ""),
            **_card_padding(),
        },
    },
    "card_vendor": {
        "name": "Vendor",
        "description": "Displays vendor from parent product",
        "settings": {
            "align": _card_align(),
            "preset": _card_preset(link=False),
            "size": _card_size(),
            "color": _card_color(),
            **_card_padding(),
        },
    },
    "card_title": {
        "name": "Product title",
        "description": "Displays title from parent product",
        "settings": {
            "width": _card_width(),
            "max_width": _choice("layout", "Max width", ["narrow", "normal", "none"], "none", ui="segmented",
                                 labels={"narrow": "Narrow", "normal": "Normal", "none": "None"}),
            "align": _card_align(),
            "preset": _card_preset(),
            "size": _card_size(),
            "max_lines": _opt("text", "range", "Maximum lines", 2, min=1, max=4),
            "color": _card_color(),
            "background_on": _opt("style", "checkbox", "Background", False),
            "background": _opt("style", "color_optional", "Background color", "", show_if={"background_on": "*"}),
            **_card_padding(),
        },
    },
    "card_rating": {
        "name": "Rating",
        "description": "Displays rating from parent product",
        "settings": {
            "align": _card_align(),
            "preset": _card_preset(link=False),
            "size": _card_size(),
            "color": _card_color(),
            **_card_padding(),
        },
    },
    "card_price": {
        "name": "Price",
        "description": "Displays price from parent product",
        "links": [_PRICES_LINK],
        "settings": {
            "sale_first": _opt("content", "checkbox", "Show sale price first", True,
                               help="Off: the compare-at price comes before the sale price."),
            "show_compare": _opt("content", "checkbox", "Show the compare-at price", True),
            "show_tax": _opt("content", "checkbox", "Tax information", False,
                             help="Shows \"Taxes included\" under the price."),
            "preset": _card_preset(),
            "size": _card_size(),
            "width": _card_width(),
            "align": _card_align(),
            "color": _card_color(),
            **_card_padding(),
        },
    },
    "card_tags": {
        "name": "Tags",
        "description": "Displays tags from parent product",
        "settings": {
            "align": _card_align(),
            "preset": _card_preset(link=False),
            "size": _card_size(),
            "color": _card_color(),
            **_card_padding(),
        },
    },
    "card_button": {
        "name": "Add to cart button",
        "description": "Shows an Add to cart button that opens the product",
        "settings": {
            "label": _opt("content", "text", "Button text", "", max=40,
                           help="Empty uses the text set in Theme settings > Product cards."),
            "align": _card_align(),
            "color": _card_color(),
            "background": _opt("style", "color_optional", "Background color", ""),
            **_card_padding(),
        },
    },
    "card_cart_icon": {
        "name": "Cart icon",
        "description": "Shows a quick add-to-cart button over the image",
        "settings": {
            "label": _opt("content", "text", "Label (for screen readers)", "Add to cart", max=40),
            "size": _opt("style", "range", "Icon size", 44, min=32, max=64, step=2, unit="px", box=True),
            "color": _card_color("Icon color"),
            "background": _opt("style", "color_optional", "Background color", ""),
        },
    },
    "card_wishlist": {
        "name": "Wishlist heart",
        "description": "Shows the wishlist heart over the image",
        "settings": {
            "label": _opt("content", "text", "Label (tooltip)", "Add to wishlist", max=40),
            "size": _opt("style", "range", "Icon size", 20, min=16, max=40, step=2, unit="px", box=True),
        },
    },
}

PRODUCT_CARD_BLOCK = {
    "name": "Product card",
    "settings": {},
    "nests": True,
    "child_blocks": CARD_CHILD_BLOCKS,
}


def seed_card_children(settings, raw_blocks):
    """
    The children a new "Product card" block starts with: the card the section shows today, part by part. Parts
    the section does not show are there too, hidden, so the owner can switch them on. `settings` are the section's
    own settings (show_vendor, image_ratio, ...), `raw_blocks` its blocks (the old "Cart icon" and "Wishlist
    heart" blocks become the card's cart icon and heart).
    """
    settings = settings if isinstance(settings, dict) else {}
    legacy = {
        t: next((b for b in raw_blocks or [] if isinstance(b, dict) and b.get("type") == t), None)
        for t in ("cart_icon", "wishlist_heart")
    }

    def child(type_, hidden=False, **values):
        return {"type": type_, "hidden": hidden, "settings": values}

    def from_block(type_, block, keys):
        saved = block.get("settings") if isinstance(block, dict) and isinstance(block.get("settings"), dict) else {}
        return child(type_, hidden=block is None or bool(block.get("hidden")),
                     **{k: saved[k] for k in keys if k in saved})

    ratio = settings.get("image_ratio")
    return [
        child("card_image", ratio=ratio if ratio in ("square", "portrait", "landscape") else ""),
        child("card_badge"),
        child("card_vendor", hidden=not settings.get("show_vendor", False)),
        child("card_title"),
        child("card_rating", hidden=not settings.get("show_rating", False)),
        child("card_price", hidden=not settings.get("show_price", True)),
        child("card_tags", hidden=not settings.get("show_tags", False)),
        child("card_button", hidden=not settings.get("show_add_to_cart", False)),
        from_block("card_cart_icon", legacy["cart_icon"], ("label", "size")),
        from_block("card_wishlist", legacy["wishlist_heart"], ("label", "size")),
    ]


def _without_card_extras(blocks):
    """A section with a "Product card" block has its cart icon and heart inside it: the section's own are dropped."""
    if not any(b.get("type") == "card_layout" for b in blocks):
        return blocks
    return [b for b in blocks if b.get("type") not in ("cart_icon", "wishlist_heart")]


def _resolved_children(block_schema, schema, block, section):
    """A nested block's children with defaults filled in. A product card saved without any starts as the current card."""
    # Local import: validation.py imports this module, so the reverse import must happen at call time.
    from .validation import _with_default_children, _with_defaults
    own = block_schema.get("child_blocks")
    if own is None:
        return _with_default_children(schema, block.get("children"))
    raw = block.get("children")
    if raw is None:
        raw = seed_card_children(section.get("settings"), section.get("blocks"))
    return [
        {
            "type": c["type"],
            "hidden": bool(c.get("hidden", False)),
            "settings": _with_defaults(own[c["type"]]["settings"], c.get("settings") if isinstance(c.get("settings"), dict) else {}),
        }
        for c in (raw if isinstance(raw, list) else [])
        if isinstance(c, dict) and c.get("type") in own
    ][:MAX_GROUP_CHILDREN]


for _type in ("product-grid", "product-carousel", "main-collection", "promotions"):
    SECTIONS[_type]["blocks"] = {
        "card_layout": PRODUCT_CARD_BLOCK,
        "cart_icon": {
            "name": "Cart icon",
            "settings": {
                "label": _opt("content", "text", "Label (for screen readers)", "Add to cart", max=40),
                "size": _opt("style", "range", "Icon size", 44, min=32, max=64, step=2, unit="px"),
            },
        },
        **SECTIONS[_type]["blocks"],
    }
    SECTIONS[_type]["blocks"] = {
        "wishlist_heart": {
            "name": "Wishlist heart",
            "settings": {
                "label": _opt("content", "text", "Label (tooltip)", "Add to wishlist", max=40),
                "size": _opt("style", "range", "Icon size", 20, min=16, max=40, step=2, unit="px"),
            },
        },
        **SECTIONS[_type]["blocks"],
    }
    SECTIONS[_type]["type_limits"] = {**SECTIONS[_type].get("type_limits", {}), "cart_icon": 1, "wishlist_heart": 1,
                                      "card_layout": 1}
SECTIONS["main-product"]["required_blocks"] = ["product_info"]
for _type in ("product-grid", "product-carousel", "main-collection", "promotions"):
    SECTIONS[_type]["required_blocks"] = ["card_layout"]

SECTIONS["custom"]["settings"] = {
    "heading": SECTIONS["custom"]["settings"]["heading"],
    "show_heading": SECTIONS["custom"]["settings"]["show_heading"],
    "columns": _opt("layout", "range", "Columns", 1, min=1, max=4, help="On phones, blocks always stack."),
    "block_gap": _opt("layout", "range", "Gap between blocks", 20, min=0, max=64, step=2, unit="px"),
    "vertical_align": _choice(
        "layout", "Vertical alignment", ["top", "center", "bottom", "stretch"], "top", ui="segmented",
        help="How blocks line up in a row when they have different heights.",
    ),
    **{k: v for k, v in SECTIONS["custom"]["settings"].items() if k not in ("heading", "show_heading")},
}


