from .registry import PAGES, SECTIONS, DEFAULT_TEMPLATES, _COLLECTION
from .section_options import _opt, _choice, common_settings, _ALIGN3
from .blog import _post_card_settings

# ---------------------------------------------------------------------------
# Newsletter sign-up, "Responsibly drink" style notice box.
# Their markup is in starter/sections/<type>.liquid.
# ---------------------------------------------------------------------------

CONTENT_PAGES = ("index", "product", "collection", "blog", "article", "page")

SECTIONS["newsletter"] = {
    "name": "Newsletter",
    "pages": CONTENT_PAGES,
    "settings": {
        "heading": _opt("content", "text", "Heading", "Join our newsletter", max=120),
        "subheading": _opt("content", "textarea", "Sub-text", "New products and offers, straight to your inbox.", max=300),
        "placeholder": _opt("content", "text", "Email placeholder", "Your email address", max=60),
        "button_label": _opt("content", "text", "Button text", "Subscribe", max=40),
        "success_message": _opt("content", "text", "Message after signing up", "Thanks for subscribing!", max=200),
        "consent_text": _opt("content", "text", "Small print", "", max=200, help="Optional. Shown under the form."),
        "image_url": _opt("content", "image", "Image", "", help="Optional. Shown beside the form."),
        "image_alt": dict(_opt("content", "text", "Image description", "", max=200), show_if={"image_url": "*"}),
        "layout": _choice("layout", "Form layout", ["inline", "stacked"], "inline", ui="segmented"),
        "text_alignment": _choice("layout", "Text alignment", _ALIGN3, "center", ui="segmented"),
        **common_settings(width="narrow"),
    },
}

SECTIONS["static-text"] = {
    "name": "Notice box",
    "pages": CONTENT_PAGES,
    "settings": {
        "heading": _opt("content", "text", "Heading", "Please drink responsibly", max=120),
        "text": _opt(
            "content", "richtext", "Text", "<p>Alcohol is for adults of legal drinking age only. Enjoy responsibly.</p>",
            max=5000,
        ),
        "icon": _choice(
            "content", "Icon", ["none", "alert", "info", "shield", "check"], "alert",
            labels={"alert": "Warning", "info": "Information", "shield": "Shield", "check": "Tick"},
        ),
        "box_style": _choice("style", "Box style", ["bordered", "filled", "plain"], "bordered", ui="segmented"),
        "border_color": _opt("style", "color_optional", "Border colour", ""),
        "text_size": _choice("style", "Text size", ["small", "medium", "large"], "small", ui="segmented"),
        "text_alignment": _choice("layout", "Text alignment", _ALIGN3, "center", ui="segmented"),
        **common_settings(width="narrow", spacing_top=24, spacing_bottom=24),
    },
}

# "Why SipNow": eyebrow, heading and sub-text over a panel of four icon features.
# Markup and styles are in rendering.py (_render_why_sipnow).
WHY_SIPNOW_ICONS = ["award", "bolt", "tag", "bars", "truck", "heart", "gift", "shield", "bottle", "glass"]
_WHY_SIPNOW_FEATURES = [
    ("Premium Quality", "Handpicked products selected for exceptional taste and quality.", "award"),
    ("Fast Delivery", "Your favourites arrive quickly, carefully packed and ready to enjoy.", "bolt"),
    ("Best Prices", "Premium bottles and delicious discoveries at prices you will love.", "tag"),
    ("Huge Selection", "Explore a cellar of wines, spirits and drinks for every occasion.", "bars"),
]
_WHY_SIPNOW_FEATURE_SETTINGS = {}
for _n, (_title, _text, _icon) in enumerate(_WHY_SIPNOW_FEATURES, 1):
    _WHY_SIPNOW_FEATURE_SETTINGS[f"feature_{_n}_icon"] = _choice(
        "content", f"Feature {_n} icon", WHY_SIPNOW_ICONS, _icon,
        labels={"award": "Star award", "bolt": "Lightning bolt", "tag": "Price tag", "bars": "Selection bars"},
    )
    _WHY_SIPNOW_FEATURE_SETTINGS[f"feature_{_n}_title"] = _opt("content", "text", f"Feature {_n} title", _title, max=80)
    _WHY_SIPNOW_FEATURE_SETTINGS[f"feature_{_n}_text"] = _opt("content", "textarea", f"Feature {_n} text", _text, max=300)

SECTIONS["why-sipnow"] = {
    "name": "Why SipNow",
    "pages": CONTENT_PAGES,
    "settings": {
        "eyebrow": _opt("content", "text", "Eyebrow", "The SipNow difference", max=80),
        "heading": _opt("content", "text", "Heading", "Why SipNow", max=120),
        "subheading": _opt("content", "textarea", "Sub-text", "Four reasons our inner circle keeps coming back.", max=300),
        **_WHY_SIPNOW_FEATURE_SETTINGS,
        "heading_colour": _opt("style", "color", "Heading and feature title colour", "#4B163F"),
        "body_colour": _opt("style", "color", "Sub-text and description colour", "#3D3438"),
        "eyebrow_colour": _opt("style", "color", "Eyebrow colour", "#8A5A18"),
        "section_background": _opt("style", "color", "Section background", "#FFFFFF"),
        "panel_background": _opt("style", "color", "Panel background", "#F7F7F5"),
        "icon_background": _opt("style", "color", "Icon box colour", "#F5E8B8"),
        "icon_colour": _opt("style", "color", "Icon colour", "#5B3B12"),
        **common_settings(width="full", spacing_top=0, spacing_bottom=0),
    },
}

# "Find your match" quiz: a banner whose button opens a popup quiz. Markup, styles and script
# are all in starter/sections/match-quiz.liquid (so Edit code can change them).
# Two ways to pick the result: "priority" (each answer has its own result and the questions are checked in
# the order of "Question priority") or "picks" (Result blocks; the key picked most often wins).
MATCH_QUIZ_ICONS = ["none", "star", "heart", "leaf", "sun", "moon", "flame", "drop", "coffee", "cup", "gift", "bolt", "snowflake"]

_MATCH_ANSWERS = {}
for _n in range(1, 5):
    _MATCH_ANSWERS[f"answer_{_n}_label"] = _opt(
        "content", "text", f"Answer {_n}", "", max=80, help="Leave empty to hide this answer." if _n > 2 else "",
    )
    _MATCH_ANSWERS[f"answer_{_n}_icon"] = _choice(
        "content", f"Answer {_n} icon", MATCH_QUIZ_ICONS, "none", labels={"none": "No icon", "drop": "Drop", "cup": "Glass"},
    )
    _MATCH_ANSWERS[f"answer_{_n}_result_name"] = _opt(
        "content", "text", f"Answer {_n} result name", "", max=120,
        help="Priority order: the result name. Empty = the title of the collection below.",
    )
    _MATCH_ANSWERS[f"answer_{_n}_result_text"] = _opt(
        "content", "textarea", f"Answer {_n} result text", "", max=400, help="Priority order: the text under the result name.",
    )
    _MATCH_ANSWERS[f"answer_{_n}_link"] = dict(
        _COLLECTION, group="content", label=f"Answer {_n} result collection",
        help="Priority order: the Shop Now button goes to this collection.",
    )
    _MATCH_ANSWERS[f"answer_{_n}_key"] = _opt(
        "content", "text", f"Answer {_n} result key", "", max=40,
        help="Most picks: the key of the Result block this answer counts towards, e.g. cider.",
    )


SECTIONS["match-quiz"] = {
    "name": "Find your match quiz",
    "pages": CONTENT_PAGES,
    "settings": {
        "heading": _opt("content", "text", "Heading", "Can't decide? Let our Sommelier guide you.", max=120),
        "subheading": _opt(
            "content", "textarea", "Sub-text",
            "Discover a considered selection chosen to match your taste, your table, and every occasion in between.", max=300,
        ),
        "button_label": _opt("content", "text", "Button text", "FIND YOUR MATCH", max=40),
        "image_url": _opt("content", "image", "Image", "", help="Shown on the right of the banner."),
        "image_alt": dict(_opt("content", "text", "Image description", "", max=200), show_if={"image_url": "*"}),
        "result_logic": _choice(
            "content", "Result logic", ["priority", "picks"], "priority",
            labels={"priority": "Priority order", "picks": "Most picks"},
            help="Priority order: each answer has its own result. Most picks: Result blocks, the key picked most often wins.",
        ),
        "question_priority": dict(
            _opt(
                "content", "text", "Question priority", "4,3,1,2", max=40,
                help="The question numbers in the order they are checked: the first one whose answer has a result decides.",
            ),
            show_if={"result_logic": "priority"},
        ),
        "panel_color": _opt("style", "color", "Panel background colour", "#fff6e3"),
        "panel_text_color": _opt("style", "color", "Panel text colour", "#24151a"),
        "accent_color": _opt("style", "color", "Accent colour", "#6b2737", help="Button, progress line and selected answer."),
        "popup_color": _opt("style", "color", "Popup background colour", "#fffaf2"),
        "text_alignment": _choice("layout", "Text alignment", _ALIGN3, "left", ui="segmented"),
        **{
            key: (dict(spec, default="expert-match-quiz") if key == "anchor_id" else spec)
            for key, spec in common_settings(width="wide").items()
        },
    },
    "blocks": {
        "question": {
            "name": "Question",
            "settings": {"question": _opt("content", "text", "Question", "What's your style?", max=200), **_MATCH_ANSWERS},
        },
        "result": {
            "name": "Result",
            "settings": {
                "result_key": _opt(
                    "content", "text", "Result key", "", max=40,
                    help="Most picks: answers with this key count towards this result (also the fallback when no answer has its own result).",
                ),
                "name": _opt("content", "text", "Name", "Cider", max=120),
                "text": _opt("content", "textarea", "Text", "A crisp, refreshing pick for you.", max=400),
                "button_label": _opt("content", "text", "Button text", "Shop now", max=40),
                "link": _opt("content", "url", "Link", "/collections/all", help="A collection page or any address."),
            },
        },
    },
    "type_limits": {"question": 8, "result": 12},
}


SECTIONS["main-blog"] = {
    "name": "Blog posts",
    "pages": ("blog",),
    "required": True,
    "settings": {
        "show_header": _opt("content", "checkbox", "Show blog title and description", True),
        "show_filters": _opt("content", "checkbox", "Show category links", True),
        "posts_per_page": _opt("content", "range", "Posts per page", 9, min=3, max=24),
        "layout": _choice("layout", "Layout", ["grid", "list", "featured"], "grid", ui="segmented",
                          labels={"featured": "First post large"}),
        "columns": _opt("layout", "range", "Posts per row (desktop)", 3, min=1, max=4, show_if={"layout": "grid"}),
        **_post_card_settings(),
        **common_settings(),
    },
}

SECTIONS["main-article"] = {
    "name": "Article",
    "pages": ("article",),
    "required": True,
    "settings": {
        "show_cover": _opt("content", "checkbox", "Show cover image", True),
        "show_author": _opt("content", "checkbox", "Show author", True),
        "show_date": _opt("content", "checkbox", "Show date", True),
        "show_reading_time": _opt("content", "checkbox", "Show reading time", True),
        "show_tags": _opt("content", "checkbox", "Show tags", True),
        "show_share": _opt("content", "checkbox", "Show share links", True),
        "show_author_bio": _opt("content", "checkbox", "Show author bio under the post", True),
        "show_prev_next": _opt("content", "checkbox", "Show previous and next post", True),
        "related_count": _opt("content", "range", "Related posts", 3, min=0, max=6, help="0 hides them."),
        "content_width": _choice("layout", "Text width", ["narrow", "medium", "wide"], "medium", ui="segmented"),
        "cover_style": _choice("layout", "Cover image", ["contained", "full"], "contained", ui="segmented",
                               labels={"full": "Full width"}),
        **common_settings(),
    },
}

# Pages (About us, Shipping policy, ...): written in the admin (Pages); /pages/<handle> shows one.
SECTIONS["main-page"] = {
    "name": "Page content",
    "pages": ("page",),
    "required": True,
    "settings": {
        "show_title": _opt("content", "checkbox", "Show page title", True),
        "show_updated": _opt("content", "checkbox", "Show \"last updated\" date", False),
        "title_align": _choice("layout", "Title alignment", ["left", "center"], "left", ui="segmented"),
        "content_width": _choice("layout", "Text width", ["narrow", "medium", "wide"], "medium", ui="segmented"),
        **common_settings(),
    },
}

SECTIONS["featured-posts"] = {
    "name": "Latest posts",
    "pages": PAGES,
    "uses_articles": True,
    "settings": {
        "heading": _opt("content", "text", "Section heading", "From the blog"),
        "subheading": _opt("content", "textarea", "Sub-text", ""),
        "category": _opt("content", "text", "Category", "", max=120,
                         help="Optional. Only posts from this category; empty shows all."),
        "limit": _opt("content", "range", "Number of posts", 3, min=1, max=12),
        "view_all_label": _opt("content", "text", "\"View all\" link text", "View all posts",
                               help="Leave empty to hide it."),
        "layout": _choice("layout", "Display as", ["grid", "list"], "grid", ui="segmented"),
        "columns": _opt("layout", "range", "Posts per row (desktop)", 3, min=1, max=4, show_if={"layout": "grid"}),
        **_post_card_settings(),
        **common_settings(),
    },
}

DEFAULT_TEMPLATES["blog"] = {"order": ["main"], "sections": {"main": {"type": "main-blog", "settings": {}}}}
DEFAULT_TEMPLATES["article"] = {"order": ["main"], "sections": {"main": {"type": "main-article", "settings": {}}}}
DEFAULT_TEMPLATES["page"] = {"order": ["main"], "sections": {"main": {"type": "main-page", "settings": {}}}}
DEFAULT_TEMPLATES["checkout"] = {"order": ["main"], "sections": {"main": {"type": "main-checkout", "settings": {}}}}

SECTIONS["main-checkout"] = {
    "name": "Checkout form",
    "pages": ("checkout",),
    "required": True,
    "settings": {
        "heading": _opt("content", "text", "Heading", "Checkout"),
        "show_order_summary": _opt("content", "checkbox", "Show order summary", True),
        "show_discount_box": _opt("content", "checkbox", "Show discount box", True),
        "show_phone_field": _opt("content", "checkbox", "Show phone field", True),
        "show_company_field": _opt("content", "checkbox", "Show company field", False),
        "show_notes": _opt("content", "checkbox", "Show order notes", True),
        "order_button_text": _opt("content", "text", "Place order button text", "Place order"),
        **common_settings(),
    },
}

# Page templates every store starts with besides the base Page template. Each has a file
# (starter/templates/page.<name>.liquid) and these sections; a store can edit or delete them.
STARTER_PAGE_TEMPLATES = {
    "page.about": {
        "order": ["intro", "main"],
        "sections": {
            "intro": {"type": "rich-text", "settings": {
                "heading": "Our story",
                "text": "Tell customers who you are, how the store started and what you care about.",
            }},
            "main": {"type": "main-page", "settings": {}},
        },
    },
    "page.contact": {
        "order": ["main"],
        "sections": {"main": {"type": "main-page", "settings": {"title_align": "center", "content_width": "narrow"}}},
    },
    "page.faq": {
        "order": ["main", "questions"],
        "sections": {
            "main": {"type": "main-page", "settings": {"title_align": "center", "content_width": "narrow"}},
            "questions": {"type": "custom", "settings": {"heading": "Frequently asked questions"}, "blocks": [
                {"type": "accordion", "settings": {"open_first": True}},
            ]},
        },
    },
    "page.policy": {
        "order": ["main"],
        "sections": {"main": {"type": "main-page", "settings": {"content_width": "narrow", "show_updated": True}}},
    },
}

GROUPS = [
    {"id": "content", "label": "Content"},
    {"id": "layout", "label": "Layout"},
    {"id": "style", "label": "Style"},
    {"id": "advanced", "label": "Advanced"},
]


