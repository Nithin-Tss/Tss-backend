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

from .catalog import _chosen_products, collection_url
from .css import TEXT_SHADOWS, _card_css, _card_style_css, _font_stack, _section_css, button_attrs, google_fonts_link, text_attrs


def _build_card(section_id, index, block, editor=False, settings=None):
    """
    What the section's templates get as `section.card`: the visible parts of its "Product card" block, ready for
    snippets/product-card-blocks.liquid, and the section's card CSS. `index` is the block's place in the section's
    blocks and every part carries its own place (`index`), for the customizer's click-to-select.
    """
    uid = re.sub(r"[^A-Za-z0-9_-]", "", str(section_id)) or "card"
    parts = [dict(c, index=i) for i, c in enumerate(block.get("children") or []) if not c.get("hidden")]

    def mark(path, kind=None):
        # In the customizer's preview every card, and every part of it, says which block it is ("2" the card,
        # "2.1" its second part), what kind and what name (for the label on hover), so a click selects it and
        # the preview can outline it on every card. The store itself gets nothing.
        if not editor:
            return ""
        name = CARD_CHILD_BLOCKS[kind]["name"] if kind else "Product card"
        return Markup(f' data-tss-block="{path}" data-tss-card data-tss-kind="{kind or "card"}" data-tss-name="{escape(name)}"')

    first = lambda kind: next((c["settings"] for c in parts if c["type"] == kind), None)
    body_types = ("card_vendor", "card_title", "card_rating", "card_price", "card_tags", "card_button")
    return {
        "uid": uid,
        "index": index,
        "image": first("card_image"),
        "badge": first("card_badge"),
        "cart": first("card_cart_icon"),
        "wishlist": first("card_wishlist"),
        "body": [dict(c["settings"], type=c["type"], index=c["index"], mark=mark(f"{index}.{c['index']}", c["type"]))
                 for c in parts if c["type"] in body_types],
        "mark": mark(index),
        "marks": {c["type"]: mark(f"{index}.{c['index']}", c["type"]) for c in parts},
        "has_cart": first("card_cart_icon") is not None,
        "has_wishlist": first("card_wishlist") is not None,
        # The section's own card styles come after the parts', so they win where both set the same thing
        "css": Markup(_card_css(uid, parts) + _card_style_css(uid, settings or {})),
    }


_CARD_BLOCKS_PATH = "snippets/product-card-blocks.liquid"


_GRID_ITEMS_PATH = "snippets/product-grid-items.liquid"


_CARD_TAG = re.compile(r"""\{%-?\s*render\s+(['"])product-card\1\s*,(?P<args>.*?)-?%\}""", re.S)


_GRID_ITEMS_TAG = re.compile(r"""(?P<head>\{%-?\s*render\s+(['"])product-grid-items\2\s*,)(?P<args>.*?-?%\})""", re.S)


def _card_tag_to_blocks(match, card):
    """`{% render 'product-card', ... %}` -> the "Product card" block's card when the section has one, the original tag otherwise."""
    args = match.group("args")
    product = re.search(r"\bproduct\s*:\s*([\w.]+)", args)
    if not product:
        return match.group(0)
    extra = "".join(
        f", {key}: {found.group(1)}"
        for key in ("wishlist_ids", "return_url")
        for found in [re.search(rf"\b{key}\s*:\s*([\w.]+)", args)] if found
    )
    blocks = f"{{% render 'product-card-blocks', product: {product.group(1)}, card: {card}{extra} %}}"
    return f"{{%- if {card} -%}}{blocks}{{%- else -%}}{match.group(0)}{{%- endif -%}}"


def _use_card_blocks(source, card):
    """
    `source` (a section or the product-grid-items snippet) with its product cards drawn from `card` (the section's
    "Product card" block) when there is one. Done in memory for the render only: the owner's file is never changed.
    Returns None when the code has no place we can hook into (it draws its cards some other way).
    """
    found = False
    if "product-card-blocks" not in source:
        changed = _CARD_TAG.sub(lambda m: _card_tag_to_blocks(m, card), source)
        if changed != source:
            found, source = True, changed
            # The part's CSS and the cart / wishlist scripts normally come from the section's own code
            head = ""
            if f"{card}.css" not in source:
                head += f"{{%- if {card} -%}}<style>{{{{ {card}.css }}}}</style>{{%- endif -%}}"
            if f"{card}.has_cart" not in source:
                head += f"{{%- if {card}.has_cart -%}}{{% render 'cart', mode: 'script' %}}{{%- endif -%}}"
            if f"{card}.has_wishlist" not in source:
                head += f"{{%- if {card}.has_wishlist -%}}{{% render 'wishlist', with_script: true %}}{{%- endif -%}}"
            source = head + source
    if card == "section.card":
        # The section hands its card on to the snippet that draws the list
        changed = _GRID_ITEMS_TAG.sub(
            lambda m: m.group(0) if re.search(r"\bcard\s*:", m.group("args")) else f"{m.group('head')} card: {card},{m.group('args')}",
            source,
        )
        if changed != source:
            found, source = True, changed
    return source if found else None


def _with_card_blocks(files):
    """
    The theme's files as they are rendered: every section with the built-in "Product card" block draws its cards
    from snippets/product-card-blocks.liquid, whether or not the owner edited snippets/product-card.liquid.
    A section (or snippets/product-grid-items.liquid) the owner edited keeps their code; the card block is hooked
    into the places where it calls the plain card. Nothing is saved. A section that draws its cards some other
    way (its own markup, another snippet) stays as it is: its card settings only add the cart icon and heart.
    """
    shown = dict(files)
    if _CARD_BLOCKS_PATH not in shown:
        starter = starter_files().get(_CARD_BLOCKS_PATH)
        if starter is None:
            return shown
        shown[_CARD_BLOCKS_PATH] = starter
    for section_type, schema in SECTIONS.items():
        path = f"sections/{section_type}.liquid"
        source = shown.get(path)
        if source and "card_layout" in schema.get("blocks", {}) and "section.card" not in source:
            changed = _use_card_blocks(source, "section.card")
            if changed is not None:
                shown[path] = changed
    items = shown.get(_GRID_ITEMS_PATH)
    if items:
        changed = _use_card_blocks(items, "card")
        if changed is not None:
            shown[_GRID_ITEMS_PATH] = changed
    return shown


def _wrap_attrs(section_id, s, theme=None):
    """The wrapper every section gets: spacing, width, colours, visibility, animation, ID, classes."""
    classes = [
        "tss-wrap",
        f"tss-w-{s.get('width', 'wide')}",
        f"tss-hs-{s.get('heading_size', 'medium')}",
        f"tss-hw-{s.get('heading_weight', 'bold')}",
        f"tss-vis-{s.get('visibility', 'both')}",
        f"tss-div-{s.get('divider', 'none')}",
    ]
    if s.get("content_alignment", "default") != "default":
        classes.append(f"tss-align-{s['content_alignment']}")
    if s.get("animation", "none") != "none":
        classes.append(f"tss-anim-{s['animation']}")
    classes += (s.get("css_class") or "").split()
    if _section_css(section_id, s):
        extra_attrs_css = f' data-tss-css="{section_id}"'
    else:
        extra_attrs_css = ""

    style = [
        f"--tss-pt:{int(s.get('spacing_top', 48))}px",
        f"--tss-pb:{int(s.get('spacing_bottom', 48))}px",
        f"--tss-px:{int(s.get('padding_x', 20))}px",
        f"--tss-radius:{int(s.get('border_radius', 0))}px",
    ]
    if s.get("background_color"):
        style.append(f"--tss-bg:{s['background_color']}")
    if s.get("text_color"):
        style.append(f"--tss-color:{s['text_color']}")

    extra_attrs = extra_attrs_css
    if s.get("t_body_font"):
        style.append(f"font-family:{_font_stack(s['t_body_font'], 'inherit')}")
    if s.get("t_heading_font"):
        style.append(f"--tss-section-hfont:{_font_stack(s['t_heading_font'], 'inherit')}")
        extra_attrs += " data-hfont"
    if s.get("t_shadow") in TEXT_SHADOWS:
        style.append(f"text-shadow:{TEXT_SHADOWS[s['t_shadow']]}")
    if s.get("t_link_color"):
        classes.append("tss-links")
        style.append(f"--t-link:{s['t_link_color']}")
    if s.get("t_link_hover"):
        classes.append("tss-link-hover")
    b_classes, b_style = button_attrs(s, theme or {})
    classes += b_classes
    style += b_style

    anchor = s.get("anchor_id") or ""
    id_attr = f' id="{escape(anchor)}"' if anchor else ""
    return Markup(
        f'<div class="{escape(" ".join(classes))}" style="{escape(";".join(style))}"{id_attr}{extra_attrs}>'
    )


def _prepare(section_type, settings):
    """Settings as the section template sees them: rich text becomes (cleaned) HTML."""
    schema = SECTIONS.get(section_type, {}).get("settings", {})
    return {
        key: Markup(sanitize_html(value)) if schema.get(key, {}).get("type") == "richtext" else value
        for key, value in settings.items()
    }


ICON_PATHS = {
    "star": '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9Z"/>',
    "heart": '<path d="M20.8 5.6a5.5 5.5 0 0 0-7.8 0L12 6.6l-1-1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 22l7.8-7.6 1-1a5.5 5.5 0 0 0 0-7.8Z"/>',
    "truck": '<path d="M1 6h13v10H1zM14 10h4l3 3v3h-7"/><circle cx="5.5" cy="18.5" r="1.5"/><circle cx="17.5" cy="18.5" r="1.5"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/><path d="m9 12 2 2 4-4"/>',
    "gift": '<path d="M20 12v10H4V12M2 7h20v5H2zM12 22V7"/><path d="M12 7H7.5a2.5 2.5 0 0 1 0-5C11 2 12 7 12 7ZM12 7h4.5a2.5 2.5 0 0 0 0-5C13 2 12 7 12 7Z"/>',
    "leaf": '<path d="M11 20A7 7 0 0 1 4 13c0-6 7-10 16-10 0 9-4 16-10 16"/><path d="M4 21c4-6 8-9 13-11"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "phone": '<path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2Z"/>',
    "mail": '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 6-10 7L2 6"/>',
    "check": '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
    "return": '<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>',
    "sparkle": '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M5.6 5.6l2.8 2.8M15.6 15.6l2.8 2.8M5.6 18.4l2.8-2.8M15.6 8.4l2.8-2.8"/>',
}


SOCIAL_NAMES = {
    "instagram": "Instagram", "facebook": "Facebook", "x": "X", "tiktok": "TikTok",
    "youtube": "YouTube", "pinterest": "Pinterest", "linkedin": "LinkedIn",
}


_VIDEO_FILE = re.compile(r"^(?:https?://|/(?!/))\S+\.(?:mp4|webm|ogg)(?:\?\S*)?$", re.IGNORECASE)


def _block_html(block, store, env, base_url):
    """One block's own markup, or "" when it has nothing to show."""
    b = block["settings"]
    kind = block["type"]
    link = env.filters["link"]

    if kind == "heading" and b.get("text"):
        tag = {"large": "h2", "medium": "h3", "small": "h4"}.get(b.get("size"), "h3")
        return f'<{tag} class="tss-block-heading">{escape(b["text"])}</{tag}>'

    if kind == "text" and b.get("body"):
        return f'<div class="tss-text">{sanitize_html(b["body"])}</div>'

    if kind == "image" and b.get("image_url"):
        img = f'<img src="{escape(b["image_url"])}" alt="{escape(b.get("alt") or "")}" loading="lazy">'
        if b.get("link"):
            img = f'<a href="{escape(link(b["link"]))}">{img}</a>'
        return f'<div class="tss-image tss-media">{img}</div>'

    if kind == "button" and b.get("label"):
        target = ' target="_blank" rel="noopener"' if b.get("new_tab") else ""
        return f'<div><a class="button" href="{escape(link(b.get("link") or ""))}"{target}>{escape(b["label"])}</a></div>'

    if kind == "video":
        url = (b.get("url") or "").strip()
        if not _VIDEO_FILE.match(url):
            return '<div class="tss-empty">Add a link to an .mp4 or .webm video file.</div>' if url else ""
        flags = " autoplay muted loop playsinline" if b.get("autoplay") else ""
        flags += " controls" if b.get("controls", True) else ""
        poster = f' poster="{escape(b["poster"])}"' if b.get("poster") else ""
        return f'<div class="tss-video tss-media"><video src="{escape(url)}"{poster}{flags} preload="metadata"></video></div>'

    if kind == "products":
        products = _chosen_products(store, base_url, b.get("products") or [])
        if not products:
            return '<div class="tss-empty">Choose products to show here.</div>'
        try:
            cards = env.from_string(
                "{% for product in products %}{% render 'product-card', product: product, show_vendor: false %}{% endfor %}"
            ).render(products=products)
        except LiquidError:
            cards = "".join(f'<a href="{escape(p["url"])}">{escape(p["title"])}</a>' for p in products)
        return f'<div class="product-grid product-grid--{int(b.get("columns") or 4)}" style="text-align:left">{cards}</div>'

    if kind == "collections":
        ids = b.get("collections") or []
        # Drafts and collections off the Online Store are left out
        by_id = {str(c.id): c for c in published_collections(store).filter(id__in=ids)}
        tiles = "".join(
            f'<a class="tss-collection" href="{escape(collection_url(base_url, c))}">{escape(c.name)}</a>'
            for c in (by_id.get(i) for i in ids) if c
        )
        return f'<div class="tss-collections">{tiles}</div>' if tiles else '<div class="tss-empty">Choose collections to show here.</div>'

    if kind == "divider":
        style = f'--tss-line:{int(b.get("thickness") or 1)}px;--tss-line-style:{escape(b.get("line_style") or "solid")}'
        if b.get("color"):
            style += f';--tss-line-color:{escape(b["color"])}'
        return f'<hr class="tss-divider" style="{style}">'

    if kind == "spacer":
        return f'<div aria-hidden="true" style="height:{int(b.get("height") or 40)}px"></div>'

    if kind == "icon_text" and (b.get("title") or b.get("text")):
        icon = ICON_PATHS.get(b.get("icon"), ICON_PATHS["star"])
        svg = f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{icon}</svg>'
        title = f'<h3>{escape(b["title"])}</h3>' if b.get("title") else ""
        text = f'<p>{escape(b["text"])}</p>' if b.get("text") else ""
        position = "left" if b.get("icon_position") == "left" else "top"
        return f'<div class="tss-icon-text tss-icon-text--{position}">{svg}<div>{title}{text}</div></div>'

    if kind == "list":
        items = [line.strip() for line in (b.get("items") or "").splitlines() if line.strip()]
        if not items:
            return ""
        tag = "ol" if b.get("list_style") == "numbers" else "ul"
        lis = "".join(f"<li>{escape(item)}</li>" for item in items)
        return f'<{tag} class="tss-list tss-list--{escape(b.get("list_style") or "bullets")}">{lis}</{tag}>'

    if kind == "quote" and b.get("text"):
        author = f'<footer>&mdash; {escape(b["author"])}</footer>' if b.get("author") else ""
        return (
            f'<blockquote class="tss-quote tss-quote--{escape(b.get("quote_style") or "bordered")}">'
            f'<p style="margin:0">{escape(b["text"])}</p>{author}</blockquote>'
        )

    if kind == "social":
        links = "".join(
            f'<a href="{escape(b[key])}" target="_blank" rel="noopener">{name}</a>'
            for key, name in SOCIAL_NAMES.items() if b.get(key)
        )
        return f'<div class="tss-social">{links}</div>' if links else '<div class="tss-empty">Add your social profile links.</div>'

    if kind == "countdown":
        if not b.get("end"):
            return '<div class="tss-empty">Choose when the countdown ends.</div>'
        title = f'<p class="tss-countdown__title">{escape(b["title"])}</p>' if b.get("title") else ""
        return (
            f'<div class="tss-countdown" data-tss-countdown="{escape(b["end"])}" data-expired="{escape(b.get("expired_text") or "")}">'
            f'{title}<div class="tss-countdown__time" aria-live="polite"></div></div>'
        )

    if kind == "accordion":
        groups = [g.strip() for g in re.split(r"\n\s*\n", (b.get("items") or "").strip()) if g.strip()]
        items = []
        for i, group in enumerate(groups):
            question, _, answer = group.partition("\n")
            is_open = " open" if i == 0 and b.get("open_first") else ""
            items.append(
                f"<details{is_open}><summary>{escape(question.strip())}</summary>"
                f"<p>{escape(answer.strip())}</p></details>"
            )
        return f'<div class="tss-accordion">{"".join(items)}</div>' if items else ""

    if kind == "map":
        height = int(b.get("height") or 360)
        if b.get("embed"):
            return f'<div class="tss-map tss-embed" style="--tss-map-h:{height}px">{sanitize_embed(b["embed"])}</div>'
        if b.get("address"):
            src = f"https://www.google.com/maps?q={quote(b['address'])}&output=embed"
            return (
                f'<div class="tss-map" style="--tss-map-h:{height}px"><iframe src="{escape(src)}" title="Map" '
                'loading="lazy" referrerpolicy="no-referrer-when-downgrade"></iframe></div>'
            )
        return '<div class="tss-empty">Add an address or embed code.</div>'

    if kind == "group":
        parts = _render_blocks(block.get("children") or [], store, env, base_url, nested=True)
        if not parts:
            return ""
        direction = "row" if b.get("direction") == "horizontal" else "column"
        align = b.get("items_align") if b.get("items_align") in ("start", "center", "end", "stretch") else "start"
        justify = b.get("justify") if b.get("justify") in ("start", "center", "end", "space-between") else "start"
        style = (
            f"display:flex;flex-direction:{direction};flex-wrap:wrap;gap:{int(b.get('gap') or 0)}px;align-items:{align};"
            f"justify-content:{justify};padding:{int(b.get('padding') or 0)}px;border-radius:{int(b.get('radius') or 0)}px"
        )
        if b.get("background"):
            style += f";background:{escape(b['background'])}"
        return f'<div class="tss-group" style="{style}">{"".join(parts)}</div>'

    if kind == "icon":
        size = int(b.get("size") or 40)
        svg = (
            f'<svg viewBox="0 0 24 24" width="{size}" height="{size}" fill="none" stroke="currentColor" stroke-width="1.7" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{ICON_PATHS.get(b.get("icon"), ICON_PATHS["star"])}</svg>'
        )
        if b.get("link"):
            svg = f'<a href="{escape(link(b["link"]))}" style="color:inherit">{svg}</a>'
        return f'<div class="tss-icon" style="color:var(--accent)">{svg}</div>'

    if kind == "menu":
        rows = []
        for line in (b.get("links") or "").splitlines():
            label, _, url = line.partition("|")
            label, url = label.strip(), (url or label).strip()
            if label and url:
                rows.append(f'<li><a href="{escape(link(url))}">{escape(label)}</a></li>')
        if not rows:
            return '<div class="tss-empty">Add menu links.</div>'
        heading = f'<h3 class="tss-menu__heading">{escape(b["heading"])}</h3>' if b.get("heading") else ""
        direction = "horizontal" if b.get("direction") == "horizontal" else "vertical"
        return f'<nav class="tss-menu tss-menu--{direction}">{heading}<ul>{"".join(rows)}</ul></nav>'

    if kind == "marquee" and b.get("text"):
        item = f'<span>{escape(b["text"])}</span>'
        pause = " tss-marquee--pause" if b.get("pause_on_hover", True) else ""
        return (
            f'<div class="tss-marquee{pause}" style="--tss-marquee-s:{int(b.get("speed") or 20)}s">'
            f'<div class="tss-marquee__track">{item * 6}</div></div>'
        )

    if kind == "logo" and (b.get("image_url") or b.get("text")):
        inner = (
            f'<img src="{escape(b["image_url"])}" alt="{escape(b.get("text") or "")}" style="width:{int(b.get("width") or 120)}px;max-width:100%;height:auto">'
            if b.get("image_url") else f'<strong>{escape(b["text"])}</strong>'
        )
        return f'<a class="tss-logo" href="{escape(link(b.get("link") or "/"))}" style="color:inherit;text-decoration:none">{inner}</a>'

    if kind in ("collection_card", "collection_link"):
        ids = (b.get("collections") or [])[:1]
        found = published_collections(store).filter(id__in=ids).first() if store and ids else None
        if not found:
            return '<div class="tss-empty">Choose a collection.</div>'
        href, name = escape(collection_url(base_url, found)), escape(b.get("label") or found.name)
        if kind == "collection_link":
            return f'<a class="tss-collection-link" href="{href}">{name}</a>'
        bg = f' style="background:url({escape(b["image_url"])}) center/cover;color:#fff"' if b.get("image_url") else ""
        return f'<a class="tss-collection" href="{href}"{bg}>{name}</a>'

    if kind == "product_card":
        products = _chosen_products(store, base_url, (b.get("products") or [])[:1])
        if not products:
            return '<div class="tss-empty">Choose a product.</div>'
        try:
            return env.from_string("{% render 'product-card', product: product, show_vendor: false %}").render(product=products[0])
        except LiquidError:
            return f'<a href="{escape(products[0]["url"])}">{escape(products[0]["title"])}</a>'

    if kind == "jumbo_text" and b.get("text"):
        size = b.get("size") if b.get("size") in ("large", "xlarge", "huge") else "xlarge"
        return f'<p class="tss-jumbo tss-jumbo--{size}">{escape(b["text"])}</p>'

    if kind == "html" and b.get("html"):
        return f'<div class="tss-embed">{sanitize_embed(b["html"])}</div>'

    return ""


def _render_blocks(blocks, store, env, base_url, theme=None, nested=False):
    """Visible blocks in order, each in a wrapper with its own spacing, alignment and width."""
    parts = []
    for position, block in enumerate(blocks):
        if block.get("hidden"):
            continue
        # The block's index in its section, so the customizer preview can open it on click
        index = block.get("_index", position)
        inner = _block_html(block, store, env, base_url)
        if not inner:
            continue
        b = block["settings"]
        classes = ["tss-block", f"tss-bw-{b.get('width', 'auto')}"]
        if b.get("alignment", "default") != "default":
            classes.append(f"tss-balign-{b['alignment']}")
        style = [f"--tss-bpt:{int(b.get('spacing_top', 0))}px", f"--tss-bpb:{int(b.get('spacing_bottom', 0))}px"]
        if any(key.startswith("t_") for key in b):
            t_classes, t_style = text_attrs(b)
            classes += t_classes
            style += t_style
        if block["type"] == "button":
            b_classes, b_style = button_attrs(b, theme or {})
            classes += b_classes
            style += b_style
        marker = "" if nested else f' data-tss-block="{int(index)}"'
        parts.append(
            f'<div class="{escape(" ".join(classes))}" style="{escape(";".join(style))}"{marker}>{inner}</div>'
        )
    return parts


def _render_custom(section, store, env, base_url, theme=None):
    """A custom section: the owner's name as a heading, then their blocks in a grid."""
    s = section["settings"]
    parts = _render_blocks(section.get("blocks", []), store, env, base_url, theme)

    heading = (
        f'<h2 class="section-heading">{escape(s["heading"])}</h2>' if s.get("show_heading") and s.get("heading") else ""
    )
    valign = {"top": "start", "center": "center", "bottom": "end", "stretch": "stretch"}.get(s.get("vertical_align"), "start")
    body = (
        f'<div class="tss-blocks" style="--tss-cols:{int(s.get("columns") or 1)};'
        f'--tss-gap:{int(s.get("block_gap", 20))}px;--tss-valign:{valign}">{"".join(parts)}</div>'
        if parts else ""
    )
    if not heading and not body:
        return Markup("")

    align = s.get("content_alignment") or "left"
    align = escape("left" if align == "default" else align)
    return Markup(
        f'<section id="section-{escape(section["id"])}" class="section tss-custom tss-align-{align}">'
        f'<div class="page-width">{heading}{body}</div></section>'
    )


WHY_SIPNOW_ICON_PATHS = {
    "award": '<circle cx="12" cy="9" r="6.5"/><path d="M12 5.6l1.05 2.15 2.35.34-1.7 1.66.4 2.35L12 11l-2.1 1.1.4-2.35-1.7-1.66 2.35-.34z"/><path d="M8.2 14.3L7 21l5-2.6 5 2.6-1.2-6.7"/>',
    "bolt": '<path d="M13 2.5L4.5 13.5H11l-1 8 8.5-11H12z"/>',
    "tag": '<path d="M20.6 13.4l-7.2 7.2a2 2 0 0 1-2.83 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8z"/><circle cx="7.5" cy="7.5" r="1.5"/>',
    "bars": '<path d="M5 21V8M12 21V4M19 21V10M3 21h18"/><path d="M3 8h4M10 4h4M17 10h4"/>',
    "truck": '<path d="M2 6h11v10H2zM13 9h4l3 3v4h-7"/><circle cx="6" cy="17.5" r="1.8"/><circle cx="16.5" cy="17.5" r="1.8"/>',
    "heart": '<path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.3 4.3 4.3 0 0 1 19.5 10c0 5.4-7.5 10-7.5 10z"/>',
    "gift": '<path d="M3 8h18v4H3zM5 12v9h14v-9M12 8v13"/><path d="M12 8C10 4 6.5 4.5 7.5 7c.4 1 2.5 1 4.5 1zM12 8c2-4 5.5-3.5 4.5-1-.4 1-2.5 1-4.5 1z"/>',
    "shield": '<path d="M12 2.5l8 3v6c0 5-3.5 8.5-8 10-4.5-1.5-8-5-8-10v-6z"/><path d="M8.5 12l2.5 2.5 4.5-5"/>',
    "bottle": '<path d="M10 2h4v4.2c0 .9.5 1.6 1.2 2.2A4.5 4.5 0 0 1 17 12v8.5a1.5 1.5 0 0 1-1.5 1.5h-7A1.5 1.5 0 0 1 7 20.5V12a4.5 4.5 0 0 1 1.8-3.6c.7-.6 1.2-1.3 1.2-2.2z"/><path d="M7 14h10M7 18.5h10"/>',
    "glass": '<path d="M7 3h10l-.6 6a4.4 4.4 0 0 1-8.8 0zM12 13.5V21M8 21h8"/>',
}


WHY_SIPNOW_CSS = """<style>
.why-sipnow{background:var(--ws-section);text-align:center}
.why-sipnow .page-width{padding-top:80px;padding-bottom:80px}
.why-sipnow .why-sipnow__eyebrow{margin:0 0 12px;font-family:"Inter",system-ui,sans-serif;font-size:12px;font-weight:700;letter-spacing:.18em;text-transform:uppercase;color:var(--ws-eyebrow)}
.why-sipnow .why-sipnow__heading{margin:0;font-family:Georgia,serif;font-size:56px;font-weight:700;line-height:1.1;color:var(--ws-heading);text-wrap:balance}
.why-sipnow .why-sipnow__sub{margin:14px auto 0;max-width:560px;font-family:"Inter",system-ui,sans-serif;font-size:16px;line-height:1.6;color:var(--ws-body)}
.why-sipnow__panel{margin:44px auto 0;max-width:1180px;padding:42px 34px;background:var(--ws-panel);border-radius:20px;box-shadow:0 12px 35px rgba(62,35,42,.10);display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:28px;text-align:center}
.why-sipnow__item{display:flex;flex-direction:column;align-items:center;min-width:0}
.why-sipnow__icon{width:54px;height:54px;border-radius:10px;background:var(--ws-icon-bg);color:var(--ws-icon);display:grid;place-items:center}
.why-sipnow__icon svg{width:28px;height:28px}
.why-sipnow .why-sipnow__title{margin:18px 0 0;font-family:"Inter",system-ui,sans-serif;font-size:18px;font-weight:700;line-height:1.3;color:var(--ws-heading)}
.why-sipnow .why-sipnow__text{margin:8px 0 0;font-family:"Inter",system-ui,sans-serif;font-size:14px;line-height:1.6;color:var(--ws-body)}
@media (max-width:749px){
.why-sipnow .page-width{padding-top:56px;padding-bottom:56px}
.why-sipnow .why-sipnow__heading{font-size:40px}
.why-sipnow__panel{grid-template-columns:repeat(2,minmax(0,1fr));padding:32px 20px;gap:28px 16px;margin-top:32px}
}
</style>"""


def _render_why_sipnow(section):
    """The "Why SipNow" section: eyebrow, heading, sub-text, then four icon features in a panel."""
    s = section["settings"]
    colours = {
        "--ws-section": s["section_background"], "--ws-panel": s["panel_background"],
        "--ws-heading": s["heading_colour"], "--ws-body": s["body_colour"], "--ws-eyebrow": s["eyebrow_colour"],
        "--ws-icon-bg": s["icon_background"], "--ws-icon": s["icon_colour"],
    }
    style = ";".join(f"{name}:{value}" for name, value in colours.items())

    items = []
    for n in range(1, 5):
        title, text = s.get(f"feature_{n}_title") or "", s.get(f"feature_{n}_text") or ""
        if not title and not text:
            continue
        icon = WHY_SIPNOW_ICON_PATHS.get(s.get(f"feature_{n}_icon"), "")
        items.append(
            '<div class="why-sipnow__item">'
            '<div class="why-sipnow__icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{icon}</svg></div>'
            f'<h3 class="why-sipnow__title">{escape(title)}</h3>'
            f'<p class="why-sipnow__text">{escape(text)}</p></div>'
        )

    eyebrow = f'<p class="why-sipnow__eyebrow">{escape(s["eyebrow"])}</p>' if s.get("eyebrow") else ""
    heading = f'<h2 class="why-sipnow__heading">{escape(s["heading"])}</h2>' if s.get("heading") else ""
    sub = f'<p class="why-sipnow__sub">{escape(s["subheading"])}</p>' if s.get("subheading") else ""
    panel = f'<div class="why-sipnow__panel">{"".join(items)}</div>' if items else ""
    return Markup(
        f'{google_fonts_link({"inter"})}{WHY_SIPNOW_CSS}'
        f'<section id="section-{escape(section["id"])}" class="section why-sipnow" style="{escape(style)}">'
        f'<div class="page-width">{eyebrow}{heading}{sub}{panel}</div></section>'
    )


def _error_box(where, error):
    return Markup(
        '<div style="margin:16px;padding:12px 16px;border:1px solid #e5484d;border-radius:8px;'
        'background:#fff5f5;color:#b42318;font:14px/1.4 monospace">'
        f"Liquid error in {escape(where)}: {escape(str(error))}</div>"
    )


SECTION_PLACEHOLDER = "<!--tss-section:{}-->"


class _LazyList(Sequence):
    """A list loaded on first use: the fast preview path reads collections only if the Liquid uses them."""

    def __init__(self, load):
        self._load = load
        self._items = None

    def _all(self):
        if self._items is None:
            self._items = list(self._load())
        return self._items

    def __getitem__(self, index):
        return self._all()[index]

    def __len__(self):
        return len(self._all())

