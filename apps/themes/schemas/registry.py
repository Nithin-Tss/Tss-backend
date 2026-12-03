import re

PAGES = ("index", "product", "collection", "blog", "article", "page", "checkout")
# Alternate page templates (Shopify's page.contact): templates/page.<name>.liquid, edited like the Page template
PAGE_TEMPLATE = re.compile(r"^page\.[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_PAGE_TEMPLATES = 100


def is_page_key(key):
    """A page the customizer can edit: a built-in one, or an alternate page template (page.<name>)."""
    return key in PAGES or (isinstance(key, str) and len(key) <= 40 and bool(PAGE_TEMPLATE.match(key)))


def base_page(key):
    """"page.contact" -> "page"; sections are allowed per base page."""
    return key.split(".", 1)[0]
# Pages where product lists make sense (the blog and content pages are for reading)
COMMERCE_PAGES = ("index", "product", "collection")

THEME_SETTINGS = {
    "accent_color": {"type": "color", "label": "Accent color", "default": "#1A1916"},
    "background_color": {"type": "color", "label": "Background color", "default": "#FAF9F6"},
    "text_color": {"type": "color", "label": "Text color", "default": "#1A1916"},
    "currency_symbol": {
        "type": "text", "label": "Currency symbol", "default": "₹", "max": 4, "readonly": True,
        "help": "Preview only. Prices follow your store currency (Settings > General).",
    },
    "announcement": {"type": "text", "label": "Announcement text", "default": ""},
}

_HEIGHT = {"type": "select", "label": "Height", "options": ["small", "medium", "large"], "default": "medium"}
_ALIGN = {"type": "select", "label": "Text alignment", "options": ["left", "center", "right"], "default": "center"}
_COLLECTION = {
    "type": "collection",
    "label": "Collection name or id (empty = newest products)",
    "default": "",
}

SECTIONS = {
    "hero": {
        "name": "Hero banner",
        "pages": PAGES,
        "settings": {
            "image_url": {"type": "image", "label": "Background image URL", "default": ""},
            "heading": {"type": "text", "label": "Heading", "default": "Welcome to our store"},
            "subheading": {"type": "textarea", "label": "Subheading", "default": "Discover products made for you."},
            "button_label": {"type": "text", "label": "Button label", "default": "Shop now"},
            "button_link": {"type": "url", "label": "Button link", "default": "/collections/all"},
            "text_alignment": _ALIGN,
            "overlay_opacity": {"type": "range", "label": "Image overlay (%)", "min": 0, "max": 90, "default": 30},
            "height": _HEIGHT,
        },
    },
    "slideshow": {
        "name": "Slideshow",
        "pages": PAGES,
        "settings": {
            "autoplay": {"type": "checkbox", "label": "Auto-rotate slides", "default": True},
            "interval": {"type": "range", "label": "Seconds per slide", "min": 3, "max": 15, "default": 5},
            "height": _HEIGHT,
        },
        "blocks": {
            "slide": {
                "name": "Slide",
                "settings": {
                    "image_url": {"type": "image", "label": "Image URL", "default": ""},
                    "heading": {"type": "text", "label": "Heading", "default": "New season"},
                    "text": {"type": "textarea", "label": "Text", "default": ""},
                    "button_label": {"type": "text", "label": "Button label", "default": ""},
                    "button_link": {"type": "url", "label": "Button link", "default": ""},
                    "text_alignment": _ALIGN,
                },
            },
        },
        "max_blocks": 8,
    },
    "product-carousel": {
        "name": "Product carousel",
        "pages": COMMERCE_PAGES,
        "uses_products": True,
        "settings": {
            "heading": {"type": "text", "label": "Heading", "default": "Trending now"},
            "collection": _COLLECTION,
            "limit": {"type": "range", "label": "Products to show", "min": 2, "max": 24, "default": 10},
            "autoplay": {"type": "checkbox", "label": "Auto-scroll", "default": False},
            "show_vendor": {"type": "checkbox", "label": "Show vendor", "default": False},
        },
    },
    "product-grid": {
        "name": "Featured products",
        "pages": COMMERCE_PAGES,
        "uses_products": True,
        "settings": {
            "heading": {"type": "text", "label": "Heading", "default": "Featured products"},
            "collection": _COLLECTION,
            "limit": {"type": "range", "label": "Products to show", "min": 1, "max": 24, "default": 8},
            "columns": {"type": "range", "label": "Columns on desktop", "min": 2, "max": 5, "default": 4},
            "show_vendor": {"type": "checkbox", "label": "Show vendor", "default": False},
        },
    },
    "rich-text": {
        "name": "Rich text",
        "pages": PAGES,
        "settings": {
            "heading": {"type": "text", "label": "Heading", "default": "About us"},
            "text": {"type": "textarea", "label": "Text", "default": "Tell customers about your brand."},
            "text_alignment": _ALIGN,
        },
    },
    "promotions": {
        "name": "Promotions",
        "pages": ("index",),
        "settings": {
            "heading": {"type": "text", "label": "Heading", "default": "Promotions"},
            "columns": {
                "type": "select",
                "label": "Cards per row",
                "options": ["2", "3", "4"],
                "default": "3",
            },
            "view_all_label": {"type": "text", "label": "View all button label", "default": "View all"},
            "view_all_collection": {
                "type": "collection",
                "label": "Promotions collection",
                "default": "",
                "empty_label": "None (promotion cards only)",
                "help": "Its products show under the promotion cards, and View all opens its page. "
                        "Add or remove products in the collection to change them.",
            },
            "product_limit": {"type": "range", "label": "Number of products", "min": 1, "max": 12, "default": 8},
            "product_columns": {"type": "range", "label": "Products per row (desktop)", "min": 2, "max": 6, "default": 4},
            "product_columns_mobile": {"type": "range", "label": "Products per row (mobile)", "min": 1, "max": 3, "default": 2},
        },
        "blocks": {
            "promotion": {
                "name": "Promotion card",
                "settings": {
                    "heading": {"type": "text", "label": "Heading", "default": "Special offer"},
                    "text": {"type": "textarea", "label": "Description", "default": ""},
                    "image_url": {"type": "image", "label": "Image URL", "default": ""},
                    "image_alt": {"type": "text", "label": "Image description", "default": ""},
                    "discount_text": {"type": "text", "label": "Discount text", "default": ""},
                    "button_label": {"type": "text", "label": "Button label", "default": ""},
                    "button_link": {"type": "url", "label": "Button link", "default": ""},
                    "background_color": {
                        "type": "color",
                        "label": "Card background",
                        "default": "#F5F5F5",
                    },
                },
            },
        },
        "type_limits": {"promotion": 8},
    },
    "main-product": {
        "name": "Product information",
        "pages": ("product",),
        "required": True,
        "settings": {
            "show_vendor": {"type": "checkbox", "label": "Show vendor", "default": True},
            "show_sku": {"type": "checkbox", "label": "Show SKU", "default": False},
            "show_quantity": {"type": "checkbox", "label": "Show quantity selector", "default": True},
            "image_ratio": {
                "type": "select",
                "label": "Image shape",
                "options": ["square", "portrait", "landscape"],
                "default": "square",
            },
        },
    },
    "main-collection": {
        "name": "Collection products",
        "pages": ("collection",),
        "required": True,
        "settings": {
            "columns": {"type": "range", "label": "Columns on desktop", "min": 2, "max": 5, "default": 4},
            "show_vendor": {"type": "checkbox", "label": "Show vendor", "default": False},
        },
    },
}

# Home page "All products" grid: every Active product on the Online Store, newest
# first, 12 at a time with "Load more", and "View all" to the all-products page
ALL_PRODUCTS_SETTINGS = {
    "heading": "All products",
    "source": "newest",
    "limit": 12,
    "load_more": True,
    "view_all_label": "View all",
    "view_all_link": "/collections/all",
}

DEFAULT_TEMPLATES = {
    "index": {
        "order": ["slideshow", "featured", "carousel", "hero", "about"],
        "sections": {
            "slideshow": {
                "type": "slideshow",
                "settings": {},
                "blocks": [
                    {
                        "type": "slide",
                        "settings": {
                            "heading": "New arrivals",
                            "text": "Fresh picks for this season.",
                            "button_label": "Shop new",
                            "button_link": "/collections/all",
                        },
                    },
                    {
                        "type": "slide",
                        "settings": {
                            "heading": "Best sellers",
                            "text": "The products everyone loves.",
                            "button_label": "Explore",
                            "button_link": "/collections/all",
                        },
                    },
                    {
                        "type": "slide",
                        "settings": {"heading": "Free shipping", "text": "On all orders this week."},
                    },
                ],
            },
            "featured": {"type": "product-grid", "settings": ALL_PRODUCTS_SETTINGS},
            "carousel": {"type": "product-carousel", "settings": {"heading": "Trending now"}},
            "hero": {
                "type": "hero",
                "settings": {
                    "heading": "Made with care",
                    "subheading": "Quality you can feel, prices you will love.",
                    "height": "small",
                },
            },
            "about": {"type": "rich-text", "settings": {}},
        },
    },
    "product": {
        "order": ["main", "related"],
        "sections": {
            "main": {"type": "main-product", "settings": {}},
            "related": {"type": "product-carousel", "settings": {"heading": "You may also like", "limit": 8}},
        },
    },
    "collection": {
        "order": ["main"],
        "sections": {
            "main": {"type": "main-collection", "settings": {}},
        },
    },
}

MAX_SECTIONS_PER_PAGE = 25
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")

# Extra setting types (products, collections, richtext, embed): {type: clean(spec, value, where)}
VALUE_CLEANERS = {}
