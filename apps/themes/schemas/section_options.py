from .registry import SECTIONS, _COLLECTION

def _opt(group, type_, label, default, **extra):
    return {"type": type_, "label": label, "default": default, "group": group, **extra}


def _choice(group, label, options, default, ui=None, **extra):
    spec = _opt(group, "select", label, default, options=list(options), **extra)
    if ui:
        spec["ui"] = ui
    return spec


def common_settings(width="wide", spacing_top=48, spacing_bottom=48, alignment="default"):
    """Layout, style and advanced options every section has."""
    return {
        "width": _choice("layout", "Width", ["full", "wide", "narrow"], width, ui="segmented"),
        "spacing_top": _opt("layout", "range", "Top spacing", spacing_top, min=0, max=120, step=4, unit="px"),
        "spacing_bottom": _opt("layout", "range", "Bottom spacing", spacing_bottom, min=0, max=120, step=4, unit="px"),
        "padding_x": _opt(
            "layout", "range", "Left and right padding", 20, min=0, max=80, step=4, unit="px",
            help="Space between the content and the edges of the screen.",
        ),
        "content_alignment": _choice(
            "layout", "Content alignment", ["default", "left", "center", "right"], alignment, ui="segmented",
        ),
        "background_color": _opt("style", "color_optional", "Background colour", ""),
        "text_color": _opt("style", "color_optional", "Text colour", ""),
        "heading_size": _choice("style", "Heading size", ["small", "medium", "large"], "medium", ui="segmented"),
        "heading_weight": _choice(
            "style", "Heading weight", ["regular", "medium", "semibold", "bold"], "bold",
        ),
        "border_radius": _opt(
            "style", "range", "Corner radius", 0, min=0, max=40, step=2, unit="px",
            help="Rounds the corners of the section's background.",
        ),
        "divider": _choice(
            "style", "Divider line", ["none", "top", "bottom", "both"], "none",
            labels={"both": "Top and bottom"},
        ),
        "visibility": _choice(
            "advanced", "Show on", ["both", "desktop", "mobile"], "both", ui="segmented",
            labels={"both": "All devices", "desktop": "Desktop only", "mobile": "Mobile only"},
        ),
        "animation": _choice(
            "advanced", "Entrance animation", ["none", "fade", "slide-up"], "none",
            labels={"fade": "Fade in", "slide-up": "Slide up"},
        ),
        "anchor_id": _opt(
            "advanced", "anchor", "Section ID", "", max=50,
            help="Lets a menu link jump here: link to #your-id. Letters, numbers, - and _.",
        ),
        "css_class": _opt(
            "advanced", "css_class", "Custom CSS class", "", max=100,
            help="Adds your own class names, for styles written in the code editor.",
        ),
        "custom_css": _opt(
            "advanced", "css", "Custom CSS", "", max=500,
            help="Only for this section. Plain declarations style the section itself; rules like "
                 "\".heading { color: red }\" style what is inside it. Not shown on checkout.",
        ),
    }


_ALIGN3 = ["left", "center", "right"]

SECTIONS["hero"]["settings"] = {
    "label_text": _opt("content", "text", "Label above the heading", "", max=80),
    "heading": _opt("content", "text", "Heading", "Welcome to our store"),
    "subheading": _opt("content", "textarea", "Sub-text", "Discover products made for you."),
    "button_label": _opt("content", "text", "Button text", "Shop now", help="Leave empty to hide the button."),
    "button_link": _opt("content", "url", "Button link", "/collections/all"),
    "button_new_tab": _opt("content", "checkbox", "Open the button link in a new tab", False),
    "button2_label": _opt("content", "text", "Second button text", "", help="Optional."),
    "button2_link": _opt("content", "url", "Second button link", ""),
    "button2_new_tab": _opt("content", "checkbox", "Open the second button link in a new tab", False),
    "image_url": _opt("content", "image", "Background image", ""),
    "image_alt": _opt("content", "text", "Image description", "", max=200, help="Optional. Read aloud by screen readers."),
    "mobile_image_url": _opt(
        "content", "image", "Mobile image", "", help="Optional. Shown on phones instead of the background image.",
    ),
    "video_url": _opt(
        "content", "url", "Background video", "",
        help="Optional. A direct link to an .mp4 or .webm file; it plays muted behind the text.",
    ),
    "height": _choice(
        "layout", "Height", ["small", "medium", "large", "full", "custom"], "medium",
        labels={"full": "Full screen"},
    ),
    "custom_height": _opt(
        "layout", "number", "Custom height", 560, min=200, max=1400, unit="px", show_if={"height": "custom"},
    ),
    "vertical_position": _choice("layout", "Text position", ["top", "middle", "bottom"], "middle", ui="segmented"),
    "text_alignment": _choice("layout", "Text alignment", _ALIGN3, "center", ui="segmented"),
    "text_max_width": _opt("layout", "range", "Maximum text width", 720, min=320, max=1100, step=20, unit="px"),
    "overlay_color": _opt("style", "color", "Image overlay colour", "#000000"),
    "overlay_opacity": _opt("style", "range", "Image overlay opacity", 30, min=0, max=90, unit="%"),
    "button_style": _choice("style", "Button style", ["filled", "outline"], "filled", ui="segmented"),
    "button_color": _opt("style", "color_optional", "Button colour", "", help="None uses the theme's colour."),
    "image_position": _choice("style", "Image position", ["center", "top", "bottom"], "center", ui="segmented"),
    "parallax": _opt(
        "style", "checkbox", "Parallax effect", False, help="The image stays still while the page scrolls.",
    ),
    **common_settings(width="full", spacing_top=0, spacing_bottom=0),
}

SECTIONS["slideshow"]["settings"] = {
    "heading": _opt("content", "text", "Section heading", "", help="Optional. Shown above the slideshow."),
    "height": _choice("layout", "Height", ["small", "medium", "large", "full"], "medium", labels={"full": "Full screen"}),
    "show_arrows": _opt("layout", "checkbox", "Show arrows", True),
    "show_dots": _opt("layout", "checkbox", "Show dots", True),
    "autoplay": _opt("style", "checkbox", "Autoplay", True),
    "interval": _opt("style", "range", "Speed", 5, min=3, max=10, unit="s", help="Seconds each slide is shown."),
    "transition": _choice("style", "Transition", ["slide", "fade"], "slide", ui="segmented"),
    "overlay_opacity": _opt("style", "range", "Image overlay opacity", 30, min=0, max=90, unit="%"),
    **common_settings(width="full", spacing_top=0, spacing_bottom=0),
}
SECTIONS["slideshow"]["blocks"]["slide"]["settings"] = {
    "media_type": _choice("content", "Type", ["image", "video"], "image", ui="segmented", labels={"image": "Image", "video": "Video"}),
    "image_url": _opt("content", "image", "Image", ""),
    "image_alt": dict(_opt("content", "text", "Image description", "", max=200, help="Optional. Read aloud by screen readers."), show_if={"media_type": "image"}),
    "mobile_image_url": _opt(
        "content", "image", "Mobile image", "", help="Optional. Shown on phones.", show_if={"media_type": "image"},
    ),
    "video_url": _opt(
        "content", "url", "Video link", "", show_if={"media_type": "video"},
        help="Link to an MP4 or WEBM file. The image above is shown until it loads.",
    ),
    "heading": _opt("content", "text", "Heading", "New season"),
    "text": _opt("content", "textarea", "Sub-text", ""),
    "button_label": _opt("content", "text", "Button text", ""),
    "button_link": _opt("content", "url", "Button link", ""),
    "text_alignment": _choice("content", "Text alignment", _ALIGN3, "center", ui="segmented"),
    "image_fit": _choice(
        "layout", "Image fit", ["cover", "contain"], "cover", ui="segmented", show_if={"media_type": "image"},
        labels={"cover": "Fill (crop)", "contain": "Fit (whole image)"},
    ),
    "image_focus": _choice(
        "layout", "Image focus", ["center", "top", "bottom", "left", "right"], "center",
        show_if={"media_type": "image"}, help="Which part stays visible when the image is cropped.",
    ),
    "content_direction": _choice(
        "layout", "Direction", ["vertical", "horizontal"], "vertical", ui="segmented",
        labels={"vertical": "Vertical", "horizontal": "Horizontal"},
    ),
    "content_align": _choice(
        "layout", "Alignment", ["", "start", "center", "end"], "",
        labels={"": "Same as text alignment", "start": "Start", "center": "Center", "end": "End"},
    ),
    "content_position": _choice(
        "layout", "Position", ["top", "center", "bottom"], "center",
        labels={"top": "Top", "center": "Center", "bottom": "Bottom"},
    ),
    "content_gap": _opt("layout", "range", "Gap", 16, min=0, max=100, unit="px"),
    "background_color": _opt("style", "color_optional", "Background colour", ""),
    "overlay": _opt("style", "checkbox", "Media overlay", True),
    "overlay_color": _opt("style", "color", "Overlay colour", "#000000", show_if={"overlay": True}),
    "overlay_style": _choice(
        "style", "Overlay style", ["solid", "gradient"], "solid", ui="segmented", show_if={"overlay": True},
        labels={"solid": "Solid", "gradient": "Gradient"},
    ),
    "gradient_direction": _choice(
        "style", "Gradient direction", ["up", "down"], "up", ui="segmented",
        show_if={"overlay": True, "overlay_style": "gradient"}, labels={"up": "Up", "down": "Down"},
    ),
    "padding_top": _opt("layout", "range", "Top padding", 48, min=0, max=200, unit="px"),
    "padding_bottom": _opt("layout", "range", "Bottom padding", 48, min=0, max=200, unit="px"),
    "padding_left": _opt("layout", "range", "Left padding", 20, min=0, max=200, unit="px"),
    "padding_right": _opt("layout", "range", "Right padding", 20, min=0, max=200, unit="px"),
}


# Where a product section gets its products, and how it can sort them (rendering._section_products)
LISTING_SOURCES = ["collection", "products", "newest", "best_sellers", "all", "featured", "on_sale", "new_arrivals", "related"]
LISTING_SORTS = ["manual", "newest", "oldest", "price-asc", "price-desc", "name-asc", "name-desc", "best_selling"]


def _product_list_settings(layout, limit, heading):
    return {
        "heading": _opt("content", "text", "Section heading", heading),
        "subheading": _opt("content", "textarea", "Sub-text", ""),
        "source": _choice(
            "content", "Products to show", LISTING_SOURCES, "collection",
            labels={
                "collection": "From a collection", "products": "Hand-picked products", "best_sellers": "Best sellers",
                "newest": "Newest products", "all": "All products", "featured": "Featured",
                "on_sale": "On sale", "new_arrivals": "New arrivals", "related": "Related products (product page only)",
            },
            help='"Featured" shows products tagged "featured". "Related products" shows products from the same '
                 "category or with the same tags, on the product page.",
        ),
        "collection": dict(_COLLECTION, group="content", label="Collection", show_if={"source": "collection"}),
        "products": _opt("content", "products", "Products", [], max=12, show_if={"source": "products"}),
        "new_days": _opt("content", "range", "New arrivals: added in the last", 14, min=1, max=90, unit=" days",
                         show_if={"source": "new_arrivals"}),
        "sort": _choice(
            "content", "Sort by", LISTING_SORTS, "manual",
            labels={
                "manual": "Manual (as picked / source order)", "newest": "Newest", "oldest": "Oldest",
                "price-asc": "Price, low to high", "price-desc": "Price, high to low",
                "name-asc": "Name, A-Z", "name-desc": "Name, Z-A", "best_selling": "Best selling",
            },
        ),
        "only_on_sale": _opt("content", "checkbox", "Only products on sale", False),
        "stock_filter": _choice(
            "content", "Stock status", ["all", "in_stock", "out_of_stock"], "all", ui="segmented",
            labels={"all": "All", "in_stock": "In stock", "out_of_stock": "Out of stock"},
        ),
        "price_min": _opt("content", "number", "Lowest price", 0, min=0, max=1000000, help="0 means no lowest price."),
        "price_max": _opt("content", "number", "Highest price", 0, min=0, max=1000000, help="0 means no highest price."),
        "limit": _opt("content", "range", "Number of products", limit, min=2, max=12),
        "pagination": _opt(
            "content", "checkbox", "Paginate the products", False, show_if={"layout": ["grid", "list"]},
            help="Shows page numbers under the products instead of one long list.",
        ),
        "per_page": _opt("content", "range", "Products per page", 8, min=2, max=48, show_if={"pagination": True}),
        "max_pages": _opt("content", "range", "Maximum pages", 3, min=1, max=10, show_if={"pagination": True}),
        "empty_text": _opt("content", "text", "Text when no products are found", "No products found.", max=200),
        "load_more": _opt(
            "content", "checkbox", "Show \"Load more\" button", False,
            help="Shows the number of products above first, then more on each click.",
        ),
        "view_all_label": _opt("content", "text", "\"View all\" button text", "", help="Leave empty to hide it."),
        "view_all_link": _opt("content", "url", "\"View all\" link", "/collections/all"),
        "layout": _choice("layout", "Display as", ["grid", "list", "carousel"], layout, ui="segmented",
                          labels={"grid": "Grid", "list": "List", "carousel": "Carousel"}),
        "columns": _opt("layout", "range", "Products per row (desktop)", 5, min=2, max=6,
                        show_if={"layout": ["grid", "carousel"]}),
        "columns_mobile": _opt("layout", "range", "Products per row (mobile)", 2, min=1, max=3,
                               show_if={"layout": ["grid", "carousel"]}),
        "gap": _opt("layout", "range", "Gap between cards", 8, min=0, max=48, step=2, unit="px"),
        "image_ratio": _choice("layout", "Image shape", ["", "square", "portrait", "landscape"], "", ui="segmented",
                               labels={"": "Theme"}, help="Theme uses the shape set in Theme settings > Product cards."),
        "show_arrows": _opt("layout", "checkbox", "Show arrows", True, show_if={"layout": "carousel"}),
        "autoplay": _opt("layout", "checkbox", "Auto-scroll", False, show_if={"layout": "carousel"}),
        "show_price": _opt("style", "checkbox", "Show price", True),
        "show_vendor": _opt("style", "checkbox", "Show vendor", False),
        "show_rating": _opt("style", "checkbox", "Show rating", False, help="From approved product reviews."),
        "show_tags": _opt("style", "checkbox", "Show product tags", False),
        "show_add_to_cart": _opt(
            "style", "checkbox", "Show \"Add to cart\" button", False,
            help="Opens the product page, where shoppers pick options and add it to the cart.",
        ),
        "card_background": _opt("style", "color_optional", "Card background", ""),
        "card_border": _opt("style", "checkbox", "Card border", False),
        "card_hover": _choice(
            "style", "Card hover effect", ["none", "zoom", "lift", "shadow"], "zoom", ui="segmented",
            labels={"zoom": "Zoom"},
        ),
        **common_settings(),
    }


SECTIONS["product-carousel"]["settings"] = _product_list_settings("carousel", 10, "Trending now")
SECTIONS["product-grid"]["settings"] = _product_list_settings("grid", 8, "Featured products")
SECTIONS["product-grid"]["settings"]["empty_text"]["default"] = "No products yet."
SECTIONS["product-carousel"]["settings"]["empty_text"]["default"] = "Products you publish will appear here."

SECTIONS["rich-text"]["settings"] = {
    "heading": _opt("content", "text", "Section heading", "About us"),
    "text": _opt("content", "richtext", "Text", "<p>Tell customers about your brand.</p>", max=20000),
    "button_label": _opt("content", "text", "Button text", "", help="Optional."),
    "button_link": _opt("content", "url", "Button link", "/collections/all"),
    "image_url": _opt("content", "image", "Image", "", help="Optional."),
    "image_alt": dict(_opt("content", "text", "Image description", "", max=200, help="Optional. Read aloud by screen readers."), show_if={"image_url": "*"}),
    "image_position": _choice(
        "content", "Image position", ["left", "right", "top"], "left", ui="segmented", show_if={"image_url": "*"},
    ),
    "image_ratio": _choice(
        "layout", "Image shape", ["original", "square", "portrait", "landscape", "wide"], "original",
        labels={"original": "Original", "wide": "Wide (21:9)"}, show_if={"image_url": "*"},
        help="Original keeps the picture's own proportions.",
    ),
    "image_fit": _choice(
        "layout", "Image fit", ["cover", "contain"], "cover", ui="segmented", show_if={"image_url": "*"},
        labels={"cover": "Fill (crop)", "contain": "Fit (whole image)"},
    ),
    "image_focus": _choice(
        "layout", "Image focus", ["center", "top", "bottom", "left", "right"], "center", show_if={"image_url": "*"},
        help="Which part stays visible when the image is cropped.",
    ),
    "text_width": _choice("layout", "Text width", ["narrow", "medium", "wide"], "medium", ui="segmented"),
    "text_alignment": _choice("layout", "Text alignment", _ALIGN3, "center", ui="segmented"),
    "text_columns": _choice("layout", "Columns", ["1", "2"], "1", ui="segmented"),
    "text_size": _choice("style", "Text size", ["small", "medium", "large"], "medium", ui="segmented"),
    "line_spacing": _choice("style", "Line spacing", ["tight", "normal", "relaxed"], "normal", ui="segmented"),
    "quote_style": _choice(
        "style", "Quote style", ["plain", "bordered", "highlighted"], "bordered", ui="segmented",
        help="How quotes in the text look.",
    ),
    **common_settings(),
}

SECTIONS["custom"]["settings"] = {
    "heading": _opt("content", "text", "Section name", "New section", max=200),
    "show_heading": _opt("content", "checkbox", "Show the name as a heading", True),
    **common_settings(alignment="left"),
}

# "Load more" only works on the grid, so the carousel doesn't offer it
SECTIONS["product-carousel"]["settings"].pop("load_more", None)

SECTIONS["main-collection"]["settings"] = {
    "show_image": _opt("content", "checkbox", "Show the collection image", True),
    "show_description": _opt("content", "checkbox", "Show the collection description", True),
    "show_count": _opt("content", "checkbox", "Show the number of products", True),
    "show_sort": _opt("content", "checkbox", "Show the \"Sort by\" menu", True),
    "show_filters": _opt(
        "content", "checkbox", "Show filters", True,
        help="Availability, price, vendor and tag filters built from the collection's products.",
    ),
    "show_search": _opt("content", "checkbox", "Show the search box", True, help="Shoppers reach it from the header's magnifier."),
    "empty_text": _opt("content", "text", "Text when there are no products", "No products yet.", max=200),
    "columns": _opt("layout", "range", "Products per row (desktop)", 5, min=2, max=6),
    "columns_mobile": _opt("layout", "range", "Products per row (mobile)", 2, min=1, max=3),
    "per_page": _opt("layout", "range", "Products per page", 20, min=8, max=48, step=4),
    "gap": _opt("layout", "range", "Gap between cards", 8, min=0, max=48, step=2, unit="px"),
    "image_ratio": _choice("layout", "Image shape", ["", "square", "portrait", "landscape"], "", ui="segmented",
                           labels={"": "Theme"}, help="Theme uses the shape set in Theme settings > Product cards."),
    "show_price": _opt("style", "checkbox", "Show price", True),
    "show_vendor": _opt("style", "checkbox", "Show vendor", False),
    "show_rating": _opt("style", "checkbox", "Show rating", False, help="From approved product reviews."),
    "show_tags": _opt("style", "checkbox", "Show product tags", False),
    "show_add_to_cart": _opt(
        "style", "checkbox", "Show \"Add to cart\" button", False,
        help="Opens the product page, where shoppers pick options and add it to the cart.",
    ),
    "card_background": _opt("style", "color_optional", "Card background", ""),
    "card_border": _opt("style", "checkbox", "Card border", False),
    "card_hover": _choice(
        "style", "Card hover effect", ["none", "zoom", "lift", "shadow"], "zoom", ui="segmented",
        labels={"zoom": "Zoom image"},
    ),
    **common_settings(),
}

SECTIONS["main-product"]["settings"] = {
    "show_vendor": _opt("content", "checkbox", "Show vendor", True),
    "show_price": _opt("content", "checkbox", "Show price", True),
    "show_stock": _opt("content", "checkbox", "Show stock message", True),
    "low_stock_threshold": _opt(
        "content", "range", "\"Only a few left\" at or below", 5, min=1, max=20, show_if={"show_stock": True},
        help="Shows the low-stock message when this many or fewer are in stock.",
    ),
    "show_sku": _opt("content", "checkbox", "Show SKU", False),
    "show_quantity": _opt("content", "checkbox", "Show quantity selector", True),
    "show_description": _opt("content", "checkbox", "Show description", True),
    "add_to_cart_label": _opt("content", "text", "Add to cart button text", "Add to cart", max=40),
    "sold_out_label": _opt("content", "text", "Sold out button text", "Sold out", max=40),
    "disable_out_of_stock": _opt(
        "content", "checkbox", "Disable Add to cart when out of stock", True,
        help="When enabled, the button becomes disabled and displays the sold out label when stock is 0.",
    ),
    "variant_style": _choice(
        "content", "Options shown as", ["buttons", "dropdown"], "buttons", ui="segmented",
        labels={"buttons": "Tier cards", "dropdown": "Dropdown"},
        help="Tier cards show every option with its price, for products sold in sizes or tiers.",
    ),
    "show_badges": _opt("content", "checkbox", "Show badges on the image", True, help="Sold out, Few left, New and your own \"badge:\" tags."),
    "image_zoom": _choice(
        "layout", "Image zoom", ["hover", "lightbox", "none"], "hover",
        labels={"hover": "Magnify on hover", "lightbox": "Open full size on click", "none": "Off"},
    ),
    "show_thumbnails": _opt("layout", "checkbox", "Show image thumbnails", True),
    "media_position": _choice("layout", "Image position", ["left", "right"], "left", ui="segmented"),
    "image_ratio": _choice("layout", "Image shape", ["square", "portrait", "landscape"], "square", ui="segmented"),
    "image_fit": _choice(
        "layout", "Image fit", ["cover", "contain"], "contain", ui="segmented",
        labels={"cover": "Fill (crop)", "contain": "Fit (whole image)"},
    ),
    **common_settings(),
}


def _card_style_settings():
    """
    The "Product card" sidebar's style options, kept on the section so every card in it changes together. The
    defaults ("", the "auto" number, False) add no CSS, so a section saved before these existed looks the same.
    Their group is not one of the section panel's, which leaves them to the card sidebar.
    """
    def number(label, low, high, default=0, unit="px", step=1):
        return _opt("card_style", "range", label, default, min=low, max=high, step=step, unit=unit, auto=True)

    def choice(label, labels):
        return _choice("card_style", label, ["", *labels], "", ui="segmented", labels={"": "Theme", **labels})

    def color(label):
        return _opt("card_style", "color_optional", label, "")

    align = {"left": "Left", "center": "Center", "right": "Right"}
    settings = {
        "cs_columns_tablet": number("Columns (tablet)", 0, 6, unit=""),
        "cs_align": choice("Alignment", align),
        "cs_max_width": number("Max width", 0, 1600, step=20),
        "cs_border_width": number("Border width", -1, 8, -1),
        "cs_border_color": color("Border colour"),
        "cs_radius": number("Corner radius", -1, 40, -1),
        "cs_padding": number("Padding", -1, 40, -1),
        "cs_shadow": choice("Shadow", {"none": "None", "soft": "Soft", "medium": "Medium"}),
        "cs_card_width": number("Card width", 0, 480),
        "cs_image_ratio": choice("Image ratio", {"square": "Square", "4x5": "4:5", "3x4": "3:4"}),
        "cs_image_fit": choice("Image fit", {"cover": "Fill", "contain": "Fit"}),
    }
    for part, name in (("title", "Title"), ("price", "Price"), ("compare", "Compare price")):
        settings.update({
            f"cs_{part}_color": color(f"{name} colour"),
            f"cs_{part}_size": number(f"{name} size", 0, 48),
            f"cs_{part}_weight": choice(f"{name} weight", {"400": "400", "500": "500", "600": "600", "700": "700"}),
            f"cs_{part}_align": choice(f"{name} alignment", align),
        })
    settings.update({
        "cs_button_style": choice("Button style", {"filled": "Filled", "outline": "Outline"}),
        "cs_button_color": color("Button colour"),
        "cs_button_text_color": color("Button text colour"),
        "cs_button_radius": number("Button radius", -1, 40, -1),
        "cs_button_full": _opt("card_style", "checkbox", "Full-width button", False),
        "cs_badge_position": _choice(
            "card_style", "Badge position", ["", "top-left", "top-right", "bottom-left", "bottom-right"], "",
            labels={"": "Theme"},
        ),
        "cs_badge_color": color("Badge colour"),
        "cs_badge_size": number("Badge text size", 0, 24),
        "cs_heart_position": choice("Heart position", {"top-left": "Left", "top-right": "Right"}),
        "cs_heart_color": color("Heart colour"),
        "cs_heart_size": number("Heart size", 0, 56),
    })
    return settings


for _type in ("product-grid", "product-carousel", "main-collection", "promotions"):
    SECTIONS[_type]["settings"] = {**SECTIONS[_type]["settings"], **_card_style_settings()}
