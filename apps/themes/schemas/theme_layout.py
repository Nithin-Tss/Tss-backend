from rest_framework import serializers

from .registry import SECTIONS, THEME_SETTINGS, VALUE_CLEANERS
from .content_sections import GROUPS
from .blocks import BLOCKS, TEXT_PRESETS, HEADING_PRESETS
from .typography import _WEIGHTS, _WEIGHT_LABELS, text_settings, section_text_settings, button_settings

# ---------------------------------------------------------------------------
# Page layout: announcement bar, header (logo + navigation) and footer. These
# are theme-wide, so they live in THEME_SETTINGS and show in the customizer's
# "Theme settings" panel; layout/theme.liquid and the header/footer snippets
# read them.
# ---------------------------------------------------------------------------

MENU_MAX_LINKS = 12
_LINK_STARTS = ("/", "https://", "http://", "mailto:", "tel:", "#")


def _clean_menu(spec, value, where):
    """One link per line: "Label | /page" (a bare "/page" or address uses itself as the label)."""
    if not isinstance(value, str):
        raise serializers.ValidationError(f"{where} must be text.")
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    if len(lines) > MENU_MAX_LINKS:
        raise serializers.ValidationError(f"{where} can have at most {MENU_MAX_LINKS} links.")
    for number, line in enumerate(lines, 1):
        label, _, url = line.partition("|")
        label, url = label.strip(), url.strip()
        if not url and label.startswith(_LINK_STARTS):  # a bare link is its own label
            label, url = label, label
        if not url or not label:
            raise serializers.ValidationError(f"{where}, line {number}: write it as  Label | /page")
        if len(label) > 60:
            raise serializers.ValidationError(f"{where}, line {number}: the label is too long.")
        if not url.startswith(_LINK_STARTS) or url.startswith("//"):
            raise serializers.ValidationError(
                f"{where}, line {number}: the link must be a page (/...), a web address, mailto:, tel: or #section."
            )
    return "\n".join(lines)


VALUE_CLEANERS["menu"] = _clean_menu


def _theme_opt(group, type_, label, default, **extra):
    return {"type": type_, "label": label, "default": default, "group": group, **extra}


THEME_SETTINGS.update({
    "announcement_show": _theme_opt("announcement", "checkbox", "Show the announcement bar", True),
    "announcement_link": _theme_opt("announcement", "url", "Link (optional)", "", help="Makes the whole bar a link."),
    "announcement_bg": _theme_opt("announcement", "color_optional", "Bar colour", "", help="None uses the accent colour."),
    "announcement_text": _theme_opt("announcement", "color_optional", "Text colour", ""),
    "header_layout": _theme_opt(
        "header", "select", "Logo position", "left", options=["left", "center"], ui="segmented",
        labels={"left": "Left", "center": "Centred"},
    ),
    "header_logo_text": _theme_opt("header", "text", "Logo text", "", max=60, help="Empty uses the store name."),
    "header_logo_url": _theme_opt("header", "image", "Logo image", "", help="Optional. Shown instead of the logo text."),
    "header_logo_height": _theme_opt("header", "range", "Logo image height", 36, min=16, max=96, step=2, unit="px"),
    "header_show_nav": _theme_opt("header", "checkbox", "Show the navigation menu", True),
    "header_menu": _theme_opt(
        "header", "menu", "Menu links", "",
        help="One link per line: Label | /page. Leave empty for Home, Shop all and your collections.",
    ),
    "header_collections": _theme_opt(
        "header", "range", "Collections in the automatic menu", 4, min=0, max=8,
        help="Used only when the menu links above are empty.",
    ),
    "header_sticky": _theme_opt("header", "checkbox", "Keep the header at the top while scrolling", True),
    "header_border": _theme_opt("header", "checkbox", "Line under the header", True),
    "header_bg": _theme_opt("header", "color_optional", "Header colour", "", help="None uses the background colour."),
    "header_text": _theme_opt("header", "color_optional", "Header text colour", ""),
    "footer_text": _theme_opt("footer", "textarea", "About text", "", max=600, help="Shown at the top of the footer."),
    "footer_show_links": _theme_opt("footer", "checkbox", "Show the navigation links", True),
    "footer_menu": _theme_opt(
        "footer", "menu", "Footer links", "",
        help="One link per line: Label | /page. Leave empty for Home and Shop all.",
    ),
    "footer_instagram": _theme_opt("footer", "url", "Instagram", ""),
    "footer_facebook": _theme_opt("footer", "url", "Facebook", ""),
    "footer_x": _theme_opt("footer", "url", "X (Twitter)", ""),
    "footer_tiktok": _theme_opt("footer", "url", "TikTok", ""),
    "footer_youtube": _theme_opt("footer", "url", "YouTube", ""),
    "footer_pinterest": _theme_opt("footer", "url", "Pinterest", ""),
    "footer_linkedin": _theme_opt("footer", "url", "LinkedIn", ""),
    "footer_copyright": _theme_opt(
        "footer", "text", "Copyright line", "", max=200, help="Empty shows © the year and the store name.",
    ),
    "footer_bg": _theme_opt("footer", "color_optional", "Footer colour", "", help="None uses the background colour."),
    "footer_text_color": _theme_opt("footer", "color_optional", "Footer text colour", ""),
})

# Where each theme-wide setting appears in the "Theme settings" panel
_THEME_GROUP_OF = {
    "accent_color": "colors", "background_color": "colors", "text_color": "colors",
    "currency_symbol": "store", "announcement": "announcement",
    "heading_font": "typography", "body_font": "typography", "base_font_size": "typography",
    "button_style": "buttons", "button_bg": "buttons", "button_text": "buttons",
    "button_radius": "buttons", "button_hover": "buttons",
    "disable_out_of_stock_add_to_cart": "products", "sold_out_button_label": "products",
}
for _key, _spec in THEME_SETTINGS.items():
    _spec.setdefault("group", _THEME_GROUP_OF.get(_key, "store"))

THEME_SETTINGS.update({
    "disable_out_of_stock_add_to_cart": _theme_opt(
        "products", "checkbox", "Disable Add to Cart when out of stock", True,
        help="Automatically disable the Add to Cart button and display the Sold Out label for unavailable products.",
    ),
    "sold_out_button_label": _theme_opt(
        "products", "text", "Sold out button text", "Sold out", max=40,
        help="Text displayed on the button when a product or variant is out of stock.",
    ),
})

# Theme settings panel: colour palette, typography and button styles. theme_css (rendering.py)
# turns them into :root variables; styles.liquid and TYPE_CSS read them.
# "contrast": two lists of colour keys (the first one with a value is used) the editor checks.
_CASES = ["none", "uppercase", "lowercase", "capitalize"]
_CASE_LABELS = {"none": "As typed", "uppercase": "UPPERCASE", "lowercase": "lowercase", "capitalize": "Capitalize"}
_THEME_WEIGHTS = ["300", "400", "500", "600", "700", "800"]
_THEME_WEIGHT_LABELS = {k: v for k, v in _WEIGHT_LABELS.items() if k}

THEME_SETTINGS["text_color"]["contrast"] = [["text_color"], ["background_color"]]
THEME_SETTINGS["accent_color"]["help"] = "Buttons, the announcement bar and highlights."
THEME_SETTINGS["base_font_size"]["label"] = "Body text size (desktop)"

THEME_SETTINGS.update({
    "heading_color": _theme_opt(
        "colors", "color_optional", "Heading colour", "", help="None uses the text colour.",
        contrast=[["heading_color", "text_color"], ["background_color"]],
    ),
    "link_color": _theme_opt(
        "colors", "color_optional", "Link colour", "", help="Links inside text. None uses the text colour.",
        contrast=[["link_color", "text_color"], ["background_color"]],
    ),
    "border_color": _theme_opt(
        "colors", "color_optional", "Border and divider colour", "",
        help="None mixes the text and background colours.",
    ),
    "base_font_size_mobile": _theme_opt(
        "typography", "font_size", "Body text size (mobile)", 0, min=12, max=22, unit="px",
        presets={"Small": 14, "Medium": 16, "Large": 18}, help="Theme uses the desktop size.",
    ),
    "body_weight": _theme_opt("typography", "select", "Body font weight", "400", options=["300", "400", "500"],
                              labels=_THEME_WEIGHT_LABELS),
    "body_line_height": _theme_opt(
        "typography", "select", "Body line height", "1.55", options=["1.3", "1.45", "1.55", "1.7", "1.9"],
        labels={"1.3": "1.3 (tight)", "1.55": "1.55 (normal)", "1.9": "1.9 (loose)"},
    ),
    "heading_size": _theme_opt(
        "typography", "font_size", "Section heading size (desktop)", 0, min=16, max=72, unit="px",
        presets={"Small": 24, "Medium": 30, "Large": 40}, help="Theme scales between 22 and 30px.",
    ),
    "heading_size_mobile": _theme_opt(
        "typography", "font_size", "Section heading size (mobile)", 0, min=16, max=56, unit="px",
        presets={"Small": 20, "Medium": 24, "Large": 30},
    ),
    "heading_line_height": _theme_opt(
        "typography", "select", "Heading line height", "1.1", options=["1", "1.1", "1.2", "1.3", "1.4"],
        labels={"1": "1 (tight)", "1.1": "1.1 (normal)", "1.4": "1.4 (loose)"},
    ),
    "heading_letter_spacing": _theme_opt(
        "typography", "select", "Heading letter spacing", "tight", options=["tight", "normal", "wide", "wider"],
        ui="segmented",
    ),
    "heading_case": _theme_opt("typography", "select", "Heading letter case", "none", options=_CASES,
                               labels=_CASE_LABELS),
    "button_border": _theme_opt("buttons", "color_optional", "Button border colour", "",
                                help="None matches the button colour."),
    "button_border_width": _theme_opt("buttons", "range", "Button border width", 1, min=0, max=4, unit="px"),
    "button_hover_bg": _theme_opt("buttons", "color_optional", "Hover button colour", "",
                                  help="None keeps the button colour (with the hover effect)."),
    "button_hover_text": _theme_opt("buttons", "color_optional", "Hover text colour", ""),
    "button_size": _theme_opt("buttons", "select", "Button size", "medium", options=["small", "medium", "large"],
                              ui="segmented"),
    "button_padding_x": _theme_opt("buttons", "number", "Button side padding", 0, min=0, max=80, unit="px",
                                   help="0 uses the size above."),
    "button_font": _theme_opt("buttons", "font", "Button font", "", allow_empty=True,
                              help="Theme font uses the body font."),
    "button_font_size": _theme_opt("buttons", "font_size", "Button font size", 0, min=10, max=24, unit="px",
                                   presets={"Small": 13, "Medium": 15, "Large": 17}, help="Theme uses the size above."),
    "button_weight": _theme_opt("buttons", "select", "Button font weight", "600", options=_THEME_WEIGHTS,
                                labels=_THEME_WEIGHT_LABELS),
    "button_case": _theme_opt("buttons", "select", "Button letter case", "none", options=_CASES, labels=_CASE_LABELS),
    "button_focus_color": _theme_opt("buttons", "color_optional", "Keyboard focus ring", "",
                                     help="Shown when a button is reached with Tab. None uses the accent colour."),
    "button_disabled_opacity": _theme_opt("buttons", "range", "Disabled button opacity", 55, min=20, max=90, step=5,
                                          unit="%", help="For example, Add to cart when a product is sold out."),
    "button2_bg": _theme_opt("buttons", "color_optional", "Secondary button colour", "",
                             help="Outline buttons, e.g. the hero's second button. None is transparent."),
    "button2_text": _theme_opt(
        "buttons", "color_optional", "Secondary button text colour", "", help="None uses the primary border colour.",
        contrast=[["button2_text", "button_border", "button_bg", "accent_color"], ["button2_bg", "background_color"]],
    ),
    "button2_border": _theme_opt("buttons", "color_optional", "Secondary button border colour", ""),
    "link_underline": _theme_opt(
        "buttons", "select", "Text link underline", "always", options=["always", "hover", "none"], ui="segmented",
        labels={"hover": "On hover"}, help="Links inside text. Sections can still set their own.",
    ),
})
THEME_SETTINGS["button_text"]["contrast"] = [["button_text", "background_color"], ["button_bg", "accent_color"]]
# "palette": the palette colour an empty value follows; the editor shows "Follows the palette" or "Own colour"
for _key, _palette in (
    ("button_bg", "Accent"), ("button_text", "Background"), ("announcement_bg", "Accent"),
    ("announcement_text", "Background"), ("header_bg", "Background"), ("header_text", "Text"),
    ("footer_bg", "Background"), ("heading_color", "Text"), ("link_color", "Text"),
):
    THEME_SETTINGS[_key]["palette"] = _palette

# Prices: product cards, the product page and cart lines (rendering._panel_css). Empty or 0 keeps the theme's look.
THEME_SETTINGS.update({
    "price_color": _theme_opt("prices", "color_optional", "Price colour", "", palette="Text",
                              help="Product cards, the product page and the cart."),
    "price_sale_color": _theme_opt("prices", "color_optional", "Sale price colour", "",
                                   help="The price of a product with a compare-at price. None uses the price colour."),
    "price_compare_color": _theme_opt("prices", "color_optional", "Compare-at price colour", "",
                                      help="The crossed-out price. None keeps the theme's grey."),
    "price_show_compare": _theme_opt("prices", "checkbox", "Show compare-at price", True,
                                     help="The crossed-out price next to a sale price."),
    "price_size": _theme_opt("prices", "font_size", "Price size (desktop)", 0, min=12, max=40, unit="px",
                             presets={"Small": 16, "Medium": 20, "Large": 26}, help="Theme uses its own size."),
    "price_size_mobile": _theme_opt("prices", "font_size", "Price size (mobile)", 0, min=12, max=32, unit="px",
                                    presets={"Small": 14, "Medium": 17, "Large": 20}),
    "price_weight": _theme_opt("prices", "select", "Price font weight", "", options=_WEIGHTS, labels=_WEIGHT_LABELS),
})

# Product cards: theme defaults for every product card (the --card-* variables of styles.liquid).
# A section's own card background, hover effect and image shape win over these.
THEME_SETTINGS.update({
    "card_bg": _theme_opt("cards", "color_optional", "Card background", "", palette="Background",
                          help="A section's own card background wins."),
    "card_border_width": _theme_opt("cards", "range", "Card border width", 1, min=0, max=4, unit="px"),
    "card_border_color": _theme_opt("cards", "color_optional", "Card border colour", "",
                                    help="None uses the border and divider colour."),
    "card_radius": _theme_opt("cards", "range", "Card corner radius", 6, min=0, max=32, unit="px"),
    "card_padding": _theme_opt("cards", "range", "Card padding", 16, min=0, max=32, unit="px"),
    "card_shadow": _theme_opt("cards", "select", "Card shadow", "none", options=["none", "soft", "strong"],
                              ui="segmented"),
    "card_image_ratio": _theme_opt("cards", "select", "Image shape", "square",
                                   options=["square", "portrait", "landscape"], ui="segmented",
                                   help="For sections whose image shape is Theme."),
    "card_image_fit": _theme_opt("cards", "select", "Image fit", "contain", options=["contain", "cover"], ui="segmented",
                                 labels={"contain": "Whole image", "cover": "Fill the frame"}),
    "card_image_padding": _theme_opt("cards", "range", "Image padding", 8, min=0, max=32, unit="px"),
    "card_text_align": _theme_opt("cards", "select", "Text alignment", "left", options=["left", "center", "right"],
                                  ui="segmented"),
    "card_title_size": _theme_opt("cards", "font_size", "Title size (desktop)", 0, min=11, max=28, unit="px",
                                  presets={"Small": 13, "Medium": 15, "Large": 18}, help="Theme uses 14px."),
    "card_title_size_mobile": _theme_opt("cards", "font_size", "Title size (mobile)", 0, min=11, max=24, unit="px",
                                         presets={"Small": 12, "Medium": 14, "Large": 16}, help="Theme uses 13px."),
    "card_title_weight": _theme_opt("cards", "select", "Title font weight", "", options=_WEIGHTS,
                                    labels=_WEIGHT_LABELS),
    "card_zoom": _theme_opt("cards", "range", "Image zoom on hover", 104, min=100, max=115, unit="%",
                            help="100% is off. Sections with the Lift or None hover effect don't zoom. "
                                 "Off for shoppers who ask for reduced motion."),
    "card_title_color": _theme_opt("cards", "color_optional", "Title colour", "", help="None keeps the theme's dark text."),
    "card_title_lines": _theme_opt("cards", "select", "Title maximum lines", "2", options=["1", "2", "3"], ui="segmented",
                                   help="Longer titles end with ...."),
    "card_title_align": _theme_opt("cards", "select", "Title alignment", "", options=["", "left", "center", "right"],
                                   ui="segmented", labels={"": "Same as card"}),
    "product_card_gap": _theme_opt("cards", "range", "Space between the parts of a card", 0, min=0, max=32, unit="px",
                                   help="0 keeps the theme's spacing. (The gap between cards is set on each section.)"),
    "product_card_hover_image": _theme_opt("cards", "checkbox", "Show the second image on hover", False,
                                           help="Only for products that have a second image."),
    "product_card_button_text": _theme_opt("cards", "text", "Button text", "Add to cart", max=40,
                                           help="A section's own Product card button text wins."),
    "product_card_button_bg": _theme_opt("cards", "color_optional", "Button colour", "", palette="Accent"),
    "product_card_button_color": _theme_opt("cards", "color_optional", "Button text colour", "", palette="Background"),
    "product_card_button_width": _theme_opt("cards", "select", "Button width", "auto", options=["auto", "full"],
                                            ui="segmented", labels={"auto": "Auto", "full": "Full width"}),
    "product_card_elements": _theme_opt(
        "cards", "card_elements", "Card elements", "",
        help="Switch parts of the card on or off and drag to change their order. A section's own "
             "Product card block wins for what it changes.",
    ),
})

# Badges, logo, page, animations, cart, drawers, search, icons, inputs, popovers (rendering._panel_css).
# Every default keeps the theme's own look.
_CORNERS = {"pill": "999px", "rounded": "6px", "square": "0px"}
THEME_SETTINGS.update({
    "badge_bg": _theme_opt("badges", "color_optional", "Badge colour", "", help="Sold out, Few left and tag badges. None is dark navy."),
    "badge_text": _theme_opt("badges", "color_optional", "Badge text colour", "", help="None is white."),
    "badge_new_bg": _theme_opt("badges", "color_optional", '"New" badge colour', "", palette="Accent"),
    "badge_corners": _theme_opt("badges", "select", "Badge corners", "pill", options=list(_CORNERS), ui="segmented"),
    "sale_badge_show": _theme_opt("badges", "checkbox", "Show the sale ribbon", True,
                                  help='The "Hot deal" ribbon on products with a compare-at price.'),
    "sale_badge_bg": _theme_opt("badges", "color_optional", "Sale ribbon colour", "", help="None is deep red."),
    "sale_badge_text": _theme_opt("badges", "color_optional", "Sale ribbon text colour", "", help="None is white."),
    "sale_badge_label": _theme_opt("badges", "text", "Sale badge text", "Hot deal", max=30),
    "sale_badge_position": _theme_opt("badges", "select", "Sale badge position", "top-left",
                                      options=["top-left", "top-right"], ui="segmented",
                                      labels={"top-left": "Top left", "top-right": "Top right"}),
    "sale_badge_style": _theme_opt("badges", "select", "Sale badge style", "ribbon", options=["ribbon", "pill"],
                                   ui="segmented", labels={"ribbon": "Corner ribbon", "pill": "Pill"}),
    "favicon_url": _theme_opt("logo", "image", "Favicon", "", help="The small icon in the browser tab. A square PNG, 32 x 32 px or larger."),
    "logo_height_mobile": _theme_opt("logo", "range", "Logo image height (mobile)", 0, min=0, max=80, step=2, unit="px",
                                     help="0 keeps the header's logo height."),
    "page_width": _theme_opt("page", "range", "Page width", 0, min=0, max=1920, step=20, unit="px",
                             help="The widest the page content gets. 0 keeps the theme's width. "
                                  "Sections set to Narrow or Full width keep theirs."),
    "animations_enabled": _theme_opt("animations", "checkbox", "Motion effects", True,
                                     help="Sections that fade or slide in, scrolling text and image zoom on hover. "
                                          "Always off for shoppers who ask for reduced motion."),
    "animation_speed": _theme_opt("animations", "select", "Reveal speed", "normal", options=["fast", "normal", "slow"],
                                  ui="segmented", help="How long a section takes to fade or slide in."),
    "button_hover_border": _theme_opt("buttons", "color_optional", "Hover border colour", "",
                                      help="None keeps the border colour."),
    "button_press": _theme_opt("buttons", "select", "Pressed effect", "none", options=["none", "shrink"], ui="segmented",
                               help="While a button is clicked or tapped."),
    "cart_count_bg": _theme_opt("cart", "color_optional", "Cart count colour", "", palette="Accent",
                                help="The bubble with the number of items on the cart icon."),
    "cart_count_text": _theme_opt("cart", "color_optional", "Cart count text colour", "", palette="Background"),
    "drawer_width": _theme_opt("drawers", "range", "Cart drawer width", 420, min=320, max=640, step=10, unit="px",
                               help="Never wider than the screen."),
    "drawer_bg": _theme_opt("drawers", "color_optional", "Drawer colour", "", palette="Background"),
    "drawer_overlay": _theme_opt("drawers", "range", "Page dimming behind the drawer", 45, min=0, max=80, step=5, unit="%"),
    "search_submit_bg": _theme_opt("search", "color_optional", "Search button colour", "", palette="Accent",
                                   help="The header search's Search button."),
    "search_submit_text": _theme_opt("search", "color_optional", "Search button text colour", "", palette="Background"),
    "search_panel_width": _theme_opt("search", "range", "Search box width", 360, min=260, max=560, step=10, unit="px"),
    "icon_size": _theme_opt("icons", "range", "Header icon size", 20, min=16, max=32, unit="px",
                            help="Search, account and wishlist icons. The cart icon stays 4px larger."),
    "icon_stroke": _theme_opt("icons", "select", "Icon line weight", "2", options=["1.5", "2", "2.5"], ui="segmented",
                              labels={"1.5": "Thin", "2": "Regular", "2.5": "Bold"}),
    "input_corners": _theme_opt("inputs", "select", "Field corners", "theme",
                                options=["theme", "square", "slight", "rounded", "pill"], ui="segmented",
                                labels={"theme": "Theme"},
                                help="Sign-in, account, newsletter and header search fields. Checkout keeps its own."),
    "input_border_color": _theme_opt("inputs", "color_optional", "Field border colour", "",
                                     help="None uses the border and divider colour."),
    "input_bg": _theme_opt("inputs", "color_optional", "Field background", "", palette="Background"),
    "input_focus_color": _theme_opt("inputs", "color_optional", "Field focus colour", "", palette="Accent"),
    "input_height": _theme_opt("inputs", "range", "Field height", 0, min=0, max=64, step=2, unit="px",
                               help="0 keeps each field's own height."),
    "popover_radius": _theme_opt("popovers", "range", "Menu corner radius", 8, min=0, max=24, unit="px",
                                 help="Header dropdown and mega menus."),
    "popover_shadow": _theme_opt("popovers", "select", "Menu shadow", "theme", options=["none", "theme", "strong"],
                                 ui="segmented", labels={"theme": "Soft"}),
    "popover_border": _theme_opt("popovers", "checkbox", "Menu border", True),
    "custom_css": _theme_opt("custom_css", "css", "Custom CSS", "", max=1500,
                             help="Added to every storefront page after the theme's styles. Not shown on checkout "
                                  "or in the admin. No @import, scripts or http:// links."),
})

THEME_GROUPS = [
    {"id": "colors", "label": "Color palette"},
    {"id": "typography", "label": "Typography"},
    {"id": "buttons", "label": "Buttons"},
    {"id": "prices", "label": "Prices"},
    {"id": "cards", "label": "Product cards"},
    {"id": "badges", "label": "Badges"},
    {"id": "logo", "label": "Logo and favicon"},
    {"id": "page", "label": "Page"},
    {"id": "animations", "label": "Animations"},
    {"id": "cart", "label": "Cart"},
    {"id": "drawers", "label": "Drawers"},
    {"id": "search", "label": "Search"},
    {"id": "icons", "label": "Icons"},
    {"id": "inputs", "label": "Input fields"},
    {"id": "popovers", "label": "Menus and popovers"},
    {"id": "custom_css", "label": "Custom CSS"},
    {"id": "products", "label": "Products & inventory"},
    {"id": "header", "label": "Header and navigation"},
    {"id": "footer", "label": "Footer"},
    {"id": "blog", "label": "Blog"},
    {"id": "store", "label": "Store"},
]


def _insert_before_layout(settings, extra):
    """Put `extra` options after the section/block's content options, before layout."""
    first = [(k, v) for k, v in settings.items() if v.get("group", "content") == "content"]
    rest = [(k, v) for k, v in settings.items() if v.get("group", "content") != "content"]
    return {**dict(first), **extra, **dict(rest)}


# Blocks: text options on text blocks, button options on the button block
for _key in ("heading", "text", "quote", "list", "icon_text", "accordion", "countdown", "social"):
    BLOCKS[_key]["settings"] = _insert_before_layout(
        BLOCKS[_key]["settings"], text_settings(HEADING_PRESETS if _key == "heading" else TEXT_PRESETS),
    )
# Slides: text options for the slide's heading, sub-text and links
SECTIONS["slideshow"]["blocks"]["slide"]["settings"] = _insert_before_layout(
    SECTIONS["slideshow"]["blocks"]["slide"]["settings"], text_settings(HEADING_PRESETS),
)
_button = {k: v for k, v in BLOCKS["button"]["settings"].items() if k != "style"}
BLOCKS["button"]["settings"] = _insert_before_layout(_button, button_settings())

# Sections: fonts and links for every section, button options where there are buttons
for _type, _schema in SECTIONS.items():
    extra = section_text_settings()
    if _type in ("hero", "slideshow", "rich-text", "custom", "product-carousel", "product-grid", "main-product", "main-collection"):
        extra.update(button_settings())
    settings = {k: v for k, v in _schema["settings"].items() if not (_type == "hero" and k in ("button_style", "button_color"))}
    _schema["settings"] = _insert_before_layout(settings, extra)

GROUPS[:] = [
    {"id": "content", "label": "Content"},
    {"id": "text", "label": "Text"},
    {"id": "button", "label": "Button"},
    {"id": "layout", "label": "Layout"},
    {"id": "style", "label": "Style"},
    {"id": "padding", "label": "Padding"},
    {"id": "advanced", "label": "Advanced"},
]
