"""
Section ("design block") schemas for the starter theme.

Each section type has settings with defaults, optional repeatable blocks
(e.g. slides), and the page templates it may be placed on. A store's own
choices live in StoreTheme.custom_data:

    {
      "settings": {"accent_color": "#161C2C", ...},       # theme-wide
      "templates": {
        "index": {
          "order": ["hero", "featured"],
          "sections": {
            "hero": {"type": "hero", "settings": {...}, "blocks": [...]},
            ...
          }
        },
        "product": {...},
        "collection": {...}
      }
    }

Anything missing falls back to the defaults below.

This package replaces the old flat schemas.py. The submodules build up the
schema registry (SECTIONS, BLOCKS, THEME_SETTINGS, VALUE_CLEANERS, GROUPS)
incrementally, in the exact order the original file did, via imports below:
registry -> sanitize -> value_types -> section_options -> blog ->
content_sections -> blocks -> typography -> theme_layout -> validation.
Each later submodule imports and mutates the same dict/list objects the
earlier ones created, so import order here matters.
"""
import copy
import re
import uuid
from html import escape as html_escape
from html.parser import HTMLParser

from rest_framework import serializers

from .registry import (
    PAGES, PAGE_TEMPLATE, MAX_PAGE_TEMPLATES, is_page_key, base_page, COMMERCE_PAGES,
    THEME_SETTINGS, _HEIGHT, _ALIGN, _COLLECTION, SECTIONS, ALL_PRODUCTS_SETTINGS,
    DEFAULT_TEMPLATES, MAX_SECTIONS_PER_PAGE, _ID, _COLOR, VALUE_CLEANERS,
)
from .sanitize import (
    _RICH_TAGS, _VOID_TAGS, _EMBED_TAGS, _EMBED_VOID, _STYLE_PROPS, _STYLE_VALUE, _STYLE_BAD,
    _NEGATIVE, _CLASS, _FIELD_NAME, _FIELD_ID, _AUTOCOMPLETE, _NUMBER, _MAILTO, _INPUT_TYPES,
    _BUTTON_TYPES, _SAFE_LINK, _SAFE_SRC, _IFRAME_HOSTS, _SIZE, _ALIGN_VALUES,
    _RichTextCleaner, _clean_style, _clean_class, _EmbedCleaner, _run_cleaner,
    sanitize_html, sanitize_embed,
)
from .value_types import (
    _clean_id_list, _html_cleaner, _ANCHOR, _CSS_CLASSES, _clean_optional_color, _clean_anchor,
    _clean_css_class, _clean_number, _CSS_BANNED, _CSS_URL, _CSS_SKIPPED, custom_css_problem,
    _clean_css, CARD_ELEMENTS, _clean_card_elements,
)
from .section_options import _opt, _choice, common_settings, _ALIGN3, LISTING_SOURCES, LISTING_SORTS, _product_list_settings
from .blog import _post_card_settings
from .content_sections import (
    CONTENT_PAGES, WHY_SIPNOW_ICONS, _WHY_SIPNOW_FEATURES, _WHY_SIPNOW_FEATURE_SETTINGS,
    MATCH_QUIZ_ICONS, _MATCH_ANSWERS, STARTER_PAGE_TEMPLATES, GROUPS,
    _n, _title, _text, _icon,
)
from .blocks import (
    _DATETIME, _clean_datetime, ICONS, block_settings, _block, BLOCKS, MAX_GROUP_CHILDREN,
    GENERIC_BLOCK_TYPES, TEXT_PRESETS, HEADING_PRESETS, _PRESETS_LINK, _PRICES_LINK, _card_size,
    _card_preset, _card_color, _CARD_ALIGN, _CARD_ALIGN_LABELS, _card_align, _card_width,
    _card_padding, CARD_CHILD_BLOCKS, PRODUCT_CARD_BLOCK, seed_card_children, _without_card_extras,
    _resolved_children, own,
)
from .typography import (
    FONTS, FONT_KEYS, _clean_font, _clean_font_size, _WEIGHTS, _WEIGHT_LABELS, _TRANSFORMS,
    _TRANSFORM_LABELS, _td, text_settings, section_text_settings, BUTTON_ICONS, button_settings,
)
from .theme_layout import (
    MENU_MAX_LINKS, _LINK_STARTS, _clean_menu, _theme_opt, _THEME_GROUP_OF, _CASES, _CASE_LABELS,
    _THEME_WEIGHTS, _THEME_WEIGHT_LABELS, _CORNERS, THEME_GROUPS, _insert_before_layout,
    _button, _key, _palette, _schema, _spec, _type, extra, settings,
)
from .validation import (
    _from_legacy_int, _clean_value, _clean_settings, _clean_section, _clean_children,
    _with_default_children, RETIRED_SECTION_TYPES, _drop_retired, validate_custom_data, _coerce,
    _with_defaults, default_template, resolve, public_schema,
)
