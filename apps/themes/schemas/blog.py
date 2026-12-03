from .registry import THEME_SETTINGS
from .section_options import _opt, _choice

# ---------------------------------------------------------------------------
# Blog: the post list (blog page), one post (article page) and a "Latest
# posts" section for any page. Until posts can be written in the admin, the
# customizer previews these pages with sample posts (see rendering.py).
# ---------------------------------------------------------------------------

THEME_SETTINGS.update({
    "blog_title": {"type": "text", "label": "Blog title", "default": "Blog", "max": 120, "group": "blog"},
    "blog_description": {
        "type": "textarea", "label": "Blog description", "default": "", "max": 500, "group": "blog",
        "help": "Shown under the title on the blog page.",
    },
})


def _post_card_settings():
    """What a post card shows; shared by the blog page and "Latest posts"."""
    return {
        "image_ratio": _choice("layout", "Image shape", ["landscape", "wide", "square", "portrait"], "landscape",
                               ui="segmented"),
        "show_image": _opt("style", "checkbox", "Show cover image", True),
        "show_excerpt": _opt("style", "checkbox", "Show excerpt", True),
        "show_date": _opt("style", "checkbox", "Show date", True),
        "show_author": _opt("style", "checkbox", "Show author", True),
        "show_category": _opt("style", "checkbox", "Show category", True),
        "show_reading_time": _opt("style", "checkbox", "Show reading time", True),
        "card_style": _choice("style", "Card style", ["plain", "bordered", "shadow"], "plain", ui="segmented"),
    }

