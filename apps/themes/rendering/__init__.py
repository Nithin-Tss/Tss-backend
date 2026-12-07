"""
Renders a store's theme to HTML for the public storefront.

Page = layout/theme.liquid
         └ templates/<page>.liquid
             └ sections/<type>.liquid for each section, in the store's order
"""

import hashlib
import html
import json
from contextvars import ContextVar
import re
import uuid
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode, urlsplit

from liquid import DictLoader, Environment
from liquid.exceptions import LiquidError
from markupsafe import Markup, escape

from django.db.models import Avg, Count, Exists, FloatField, IntegerField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.text import slugify

from apps.catalog.models import EXTRA_FIELDS, Collection, CollectionSalesChannel, ProductCollection
from apps.catalog.services import (
    ONLINE, collection_product_ids, include_graph, published_collections, published_products, variant_options,
    walk_included,
)
from apps.commerce import tax as tax_rules
from apps.currency import storefront as fx_storefront
from apps.customers.models import Customer, CustomerAddress
from apps.orders.models import Order, OrderItem

from ..schemas import ALL_PRODUCTS_SETTINGS, CARD_CHILD_BLOCKS, FONTS, TEXT_PRESETS, custom_css_problem, GENERIC_BLOCK_TYPES, SECTIONS, THEME_SETTINGS, base_page, default_template, resolve, sanitize_embed, sanitize_html
from .. import cart as cart_data
from .. import section_sync as sync
from ..customizer import _UNSAFE as _UNSAFE_TOKEN
from ..models import BlogPost, Menu, StorePage, ThemeFile, UrlRedirect
from ..services import _editing_theme, get_store_theme, starter_files, synced_section, theme_files

from .css import (
    WISHLIST_PREVIEW_JS,
    WISHLIST_SAMPLE_CSS,
    FALLBACK_INDEX,
    SHOWN_REVIEWS,
    SECTION_CSS,
    _build_content_mobile_css,
    CONTENT_MOBILE_CSS,
    MOBILE_HEADER_FOOTER_FIX_CSS,
    FONT_BY_KEY,
    TYPE_CSS,
    SHADOWS,
    TEXT_SHADOWS,
    RADII,
    SIZES,
    HOVERS,
    _ICON_SVG,
    _icon_url,
    _font_stack,
    _theme_button,
    _button_vars,
    _has_button_overrides,
    _style_attr,
    TOKEN_COLORS,
    _token,
    HEADING_SPACING,
    _HEX_COLOR,
    PANEL_KEYS,
    _FIELD,
    _MENU,
    _HEADER_ICONS,
    _MOTION,
    MENU_SHADOWS,
    REVEAL_SPEEDS,
    BADGE_CORNERS,
    _FAVICON_URL,
    _PRICE,
    _SALE_PRICE,
    _COMPARE_PRICE,
    _CARD,
    _CARD_UNBORDERED,
    _THEME_RATIO,
    CARD_RATIOS,
    CARD_ALIGN,
    CARD_MAX_WIDTHS,
    CARD_ELEMENT_SELECTORS,
    _card_elements_css,
    _without_card_element,
    _card_css,
    _panel_css,
    _SECTION_ID,
    _section_css,
    store_custom_css,
    theme_css,
    _collect_fonts,
    google_fonts_link,
    text_attrs,
    button_attrs,
    ANIMATION_JS,
    BLOCKS_JS,
    CUSTOM_CSS,
    PRODUCT_INFO_JS,
    SEARCH_JS,
    _stock_config_script,
)
from .catalog import (
    _catalog,
    _sold_count,
    _best_sellers,
    LISTING_SCAN,
    _section_products,
    LOAD_MORE_MAX,
    PAGE_SIZE,
    SORTS,
    DEFAULT_SORT,
    SORT_OPTIONS,
    _number,
    _with_category_ids,
    parse_collection_filters,
    _matches_filters,
    _filter_query,
    FEW_LEFT,
    _few_left_at,
    _few_left_threshold,
    NEW_PRODUCT_DAYS,
    MAX_BADGES,
    product_badges,
    _available,
    product_drop,
    DETAIL_LABELS,
    product_details,
    _clean_text,
    _product_json_ld,
    _CHEVRON,
    _product_info_html,
    collection_url,
    _find_collection,
    _products,
    _chosen_products,
    _CollectionFinder,
    _COLLECTION_PATH,
    _match_quiz_links,
)
from .blocks import (
    _build_card,
    _CARD_BLOCKS_PATH,
    _GRID_ITEMS_PATH,
    _CARD_TAG,
    _GRID_ITEMS_TAG,
    _card_tag_to_blocks,
    _use_card_blocks,
    _with_card_blocks,
    _wrap_attrs,
    _prepare,
    ICON_PATHS,
    SOCIAL_NAMES,
    _VIDEO_FILE,
    _block_html,
    _render_blocks,
    _render_custom,
    WHY_SIPNOW_ICON_PATHS,
    WHY_SIPNOW_CSS,
    _render_why_sipnow,
    _error_box,
    SECTION_PLACEHOLDER,
    _LazyList,
)
from .nav import (
    STOCK_JS,
    shop_url,
    shop_api_url,
    _resolve_link,
    _menu_lines,
    _menu_links,
    redirect_forms,
    _PRODUCT_LINK,
    _COLLECTION_LINK,
    dead_menu_urls,
    menu_resolver,
    NAVBAR_MENU_HANDLES,
    NOT_NAVBAR,
    navbar_menu_links,
    layout_data,
    DEFAULT_CURRENCY_SYMBOL,
    CURRENCY_SYMBOLS,
    currency_symbol,
    _nav,
)
from .engine import (
    CUSTOMER_AUTH_CSS,
    _inject_auth_cart,
    customer_auth_content,
    _ParsedOnceLoader,
    _ENVIRONMENTS,
    _ENVIRONMENTS_MAX,
    _environment,
    _env_key,
    _synced_html,
    _template_slots,
    _fill_slots,
    render_synced_section_fast,
)
from .content import (
    SAMPLE_POSTS,
    _date_text,
    _slug_link,
    _sample_post_drop,
    published_posts,
    _post_drop,
    blog_posts,
    _filtered,
    _blog_drop,
    _article_drop,
    SAMPLE_PAGE,
    published_pages,
    _CONTENT_FORM_JS,
    _PLATFORM_PATHS,
    _CONTENT_LINK,
    _store_links,
    content_html,
    _page_drop,
    _sample_page_drop,
    page_content,
)
from .customer import (
    render_cart_html,
    _customer_drop,
    _STORE_COUNTRY_BY_CURRENCY,
    _sample_customer_drop,
    CUSTOMER_LINK_SCRIPT,
    GUEST_CART_LINK_SCRIPT,
    _append_body_script,
    _with_customer_link,
    _with_guest_cart_link,
)
from .page import (
    render_page,
    _render_page,
)
