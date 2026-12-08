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
from apps.platform_admin import flags as feature_flags

from ..schemas import ALL_PRODUCTS_SETTINGS, CARD_CHILD_BLOCKS, FONTS, TEXT_PRESETS, custom_css_problem, GENERIC_BLOCK_TYPES, SECTIONS, THEME_SETTINGS, base_page, default_template, resolve, sanitize_embed, sanitize_html
from .. import cart as cart_data
from .. import section_sync as sync
from ..customizer import _UNSAFE as _UNSAFE_TOKEN
from ..models import BlogPost, Menu, StorePage, ThemeFile, UrlRedirect
from ..services import _editing_theme, get_store_theme, starter_files, synced_section, theme_files

from .blocks import SECTION_PLACEHOLDER, _CARD_BLOCKS_PATH, _build_card, _error_box, _prepare, _render_blocks, _render_custom, _render_why_sipnow, _with_card_blocks, _wrap_attrs
from .catalog import DEFAULT_SORT, FEW_LEFT, LOAD_MORE_MAX, PAGE_SIZE, SORTS, SORT_OPTIONS, _clean_text, _few_left_at, _few_left_threshold, _filter_query, _find_collection, _match_quiz_links, _matches_filters, _product_info_html, _product_json_ld, _products, _section_products, _with_category_ids, collection_url, parse_collection_filters, product_details, product_drop
from .content import _article_drop, _blog_drop, blog_posts, page_content
from .css import ANIMATION_JS, BLOCKS_JS, CONTENT_MOBILE_CSS, CUSTOM_CSS, FALLBACK_INDEX, MOBILE_HEADER_FOOTER_FIX_CSS, PRODUCT_INFO_JS, SEARCH_JS, SECTION_CSS, TYPE_CSS, WISHLIST_PREVIEW_JS, WISHLIST_SAMPLE_CSS, _FAVICON_URL, _collect_fonts, _section_css, _stock_config_script, _theme_button, _without_card_element, google_fonts_link, store_custom_css, text_attrs, theme_css
from .customer import _STORE_COUNTRY_BY_CURRENCY, _customer_drop, _sample_customer_drop, _with_customer_link, _with_guest_cart_link
from .engine import _env_key, _environment, _fill_slots, _synced_html, _template_slots, customer_auth_content
from .nav import STOCK_JS, _menu_lines, _nav, currency_symbol, dead_menu_urls, layout_data, navbar_menu_links, shop_api_url, shop_url


def render_page(*args, **kwargs):
    """Render one storefront page (see _render_page). The "few left" number is per render and never leaks to the next."""
    token = _few_left_at.set(FEW_LEFT)
    try:
        return _render_page(*args, **kwargs)
    finally:
        _few_left_at.reset(token)


def _render_page(store, page, product=None, collection=None, custom_data=None, editor=False, only_section=None,
                 sort=DEFAULT_SORT, page_number=1, article=None, blog_filter=None, request=None,
                 wishlist_page_ids=None, wishlist_products=None, wishlist_samples=False, page_handle=None, cart_page=False, cart_id=None, preview_request=None,
                 filters=None, customer_page=None, customer=None, customer_user=None,
                 auth_error=None, auth_success=None, order_completed=False, order=None):
    """
    page: "index", "product", "collection", "blog", "article", "page" or an alternate page template ("page.contact").
    page_handle: the handle of the content page the "page" page shows (the first visible one when None, in the preview).
    product: a catalog Product (product page).
    collection: {"name", "obj"} where obj is a Collection, or None for "all".
    article: the handle of the post the article page shows (the newest when None or not found).
    blog_filter: {"kind": "category" | "tagged" | "author", "handle"} narrows the blog page.
    sort, page_number: the collection page's order (see SORTS) and page (the section's "Products per page", PAGE_SIZE by default).
    custom_data: unsaved section data to render instead of the saved one (customizer preview).
    editor: wrap each section in a marker the customizer preview uses for drag and drop.
    only_section: return just that section's HTML (customizer preview updates one section in place).
    """
    store_theme = get_store_theme(store)
    files = theme_files(store_theme)
    promotions_path = "sections/promotions.liquid"
    if promotions_path in files:
        promotions_markup, promotions_schema, _ = sync.split(files[promotions_path])
        if promotions_schema is not None:
            files[promotions_path] = promotions_markup
    files = _with_card_blocks(files)
    data = resolve(store_theme.custom_data if custom_data is None else custom_data)
    _few_left_at.set(_few_left_threshold(data))
    # A page template whose file is gone shows the base Page template
    if not customer_page and page != base_page(page) and f"templates/{page}.liquid" not in files:
        page = base_page(page)
    settings = data["settings"]
    settings["currency_symbol"] = currency_symbol(store, settings["currency_symbol"])
    base_url = shop_url(store)
    # The header and footer are synced sections (sections/<name>.liquid) when the theme has
    # them: the layout's {% render 'header' %} / {% render 'footer' %} then show them (see section_sync)
    synced = {}
    for name in sync.SYNCED_SECTIONS:
        section = synced_section(store_theme, name, files)
        if section:
            synced[name] = section
    overrides = {sync.SYNCED_SECTIONS[name]["snippet"]: SECTION_PLACEHOLDER.format(name) for name in synced}
    # A synced page template (templates/index.liquid) lists its sections as {% section %} lines:
    # each becomes a slot that a section's HTML goes into, in the page's order
    template_path = f"templates/{page}.liquid"
    slots = _template_slots(files.get(template_path), page)
    if slots is not None:
        overrides[template_path] = slots
    env = _environment(files, base_url, settings["currency_symbol"], overrides or None)

    shop = {"name": store.store_name, "url": base_url, "api_url": shop_api_url(store)}
    nav = _nav(store, base_url)
    product_drop_ = product_drop(product, base_url) if product else None
    if product_drop_:
        product_drop_["details"] = product_details(product, store.field_labels)
    collection_drop = None
    if customer is None and request is not None and not editor:
        from ..views import get_storefront_customer
        customer, customer_user = get_storefront_customer(store, request)
    # The shopper's cart id: customer's open cart if signed in, else cookie, link, or a new one (see cart.py)
    # (cart_id: given by the customizer's preview, which has no shopper request)
    cart_session, cart_new = (cart_id, False) if cart_id else cart_data.session_for_page(store, request, customer=customer)
    if request is not None:
        request._resolved_cart_session = cart_session
    if cart_new:
        request._cart_session = (cart_session, True)

    wishlist_ids = []
    # The customizer's preview has no shopper request but does have the preview cart id: its header count and
    # hearts then show that cart's real list, as the live store does (not an always-empty one)
    if request is not None or (editor and cart_id):
        # /wishlist/ identifies the shopper without the customer, so hearts saved as a guest can be under another
        # id than the cart's: move them to the customer first, so this page counts what /wishlist/ shows.
        # cart_session is still read below: it binds the customer to the id this page's hearts send.
        if customer is not None:
            wishlist_session = cart_data.session_for_page(store, request)[0]
            cart_data.migrate_guest_wishlist(store, request, wishlist_session, customer)
        # preview_request: the customizer's own request, so every preview page looks the list up as its Wishlist page does
        stored_ids = cart_data.get_wishlist(store, request or preview_request, cart_session)
        if isinstance(stored_ids, list):
            for value in stored_ids:
                try:
                    product_id = str(uuid.UUID(str(value)))
                except (ValueError, TypeError, AttributeError):
                    continue
                if product_id not in wishlist_ids:
                    wishlist_ids.append(product_id)
        # What was saved stays saved: only entries that are not ids at all, or repeated, are tidied away. A product
        # that is not for sale right now is left out of what is shown and counted, and is back when it is for sale.
        if wishlist_ids != stored_ids:
            cart_data.put_wishlist(store, request or preview_request, cart_session, wishlist_ids)
        available_ids = set(
            str(product_id)
            for product_id in published_products(store).filter(pk__in=wishlist_ids).values_list("pk", flat=True)
        )
        wishlist_ids = [product_id for product_id in wishlist_ids if product_id in available_ids]
    if wishlist_page_ids is not None:
        wishlist_ids = list(wishlist_page_ids)  # the wishlist page and its header count / hearts agree

    # The "wishlist" app (see apps/platform_admin/app_catalog.py): not installed, no hearts and no count.
    # Saved wishlist rows are untouched - they just stop showing until the store installs it again.
    wishlist_installed = feature_flags.is_enabled("wishlist", store)
    if not wishlist_installed:
        wishlist_ids = []
        # The theme-wide "Card elements" setting can also turn the heart on for every card
        # (snippets/product-card.liquid's `pc_el contains ',wishlist,'`); drop it here too.
        settings["product_card_elements"] = _without_card_element(settings.get("product_card_elements"), "wishlist")

    cart_count = cart_data.item_count(store, cart_session)

    if page == "collection":
        sort = sort if sort in SORTS else DEFAULT_SORT
        all_products = _products(store, base_url, collection=collection["obj"])
        filters = _with_category_ids(store, filters or parse_collection_filters({}))
        products = [p for p in all_products if _matches_filters(p, filters)]
        if sort == "title-desc":
            products.sort(key=SORTS["title-asc"], reverse=True)
        elif SORTS[sort]:
            products.sort(key=SORTS[sort])
        # Facets list every value in the collection; counts follow the other active filters
        vendors, tags = {}, {}
        for p in all_products:
            if _matches_filters(p, filters, skip="vendor") and p["vendor"]:
                vendors[p["vendor"]] = vendors.get(p["vendor"], 0) + 1
        for p in all_products:
            if _matches_filters(p, filters, skip="tag"):
                for tag in set(p["tags"]):
                    tags[tag] = tags.get(tag, 0) + 1

        # Categories facet: count available products matching other filters
        cat_counts = {}
        for p in all_products:
            if _matches_filters(p, filters, skip="category") and p.get("category_id"):
                cat_counts[p["category_id"]] = cat_counts.get(p["category_id"], 0) + 1

        from apps.catalog.models import Category
        store_cats = Category.objects.filter(store=store).order_by("name")
        categories_facet = []
        seen_cids = set()
        for cat in store_cats:
            cid = str(cat.id)
            seen_cids.add(cid)
            categories_facet.append({
                "id": cid,
                "name": cat.name,
                "count": cat_counts.get(cid, 0),
                "selected": cid in filters["category"] or cat.name in filters["category"],
            })
        for p in all_products:
            cid = p.get("category_id")
            cname = p.get("category_name")
            if cid and cid not in seen_cids:
                seen_cids.add(cid)
                categories_facet.append({
                    "id": cid,
                    "name": cname,
                    "count": cat_counts.get(cid, 0),
                    "selected": cid in filters["category"] or cname in filters["category"],
                })

        # Ratings facet: count products meeting each star threshold under other filters
        ratings_facet = []
        for thresh in (5, 4, 3, 2):
            rcount = sum(
                1 for p in all_products
                if _matches_filters(p, filters, skip="rating")
                and p.get("rating") is not None
                and p["rating"] >= thresh
            )
            ratings_facet.append({
                "min_rating": thresh,
                "stars": thresh,
                "label": f"{thresh} & Up" if thresh < 5 else "5 Stars",
                "count": rcount,
                "selected": filters.get("min_rating") == thresh,
            })

        # Stock status counts
        in_stock_count = sum(
            1 for p in all_products
            if _matches_filters(p, filters, skip="stock_status") and not p["is_sold_out"]
        )
        out_of_stock_count = sum(
            1 for p in all_products
            if _matches_filters(p, filters, skip="stock_status") and p["is_sold_out"]
        )

        priced = [p["price"] for p in all_products if p["price"] is not None]
        filter_query = _filter_query(filters, sort)
        # Products per page: the collection section's "Products per page" setting (PAGE_SIZE if it has none)
        collection_template = data["templates"].get(page) or default_template(page)
        per_page = next(
            (s["settings"].get("per_page") for s in collection_template["sections"].values() if s["type"] == "main-collection"),
            None,
        )
        per_page = per_page if isinstance(per_page, int) and not isinstance(per_page, bool) and per_page > 0 else PAGE_SIZE
        pages = max(1, -(-len(products) // per_page))
        page_number = min(max(1, page_number), pages)
        obj = collection["obj"]

        filters_active = bool(
            filters["in_stock"] or filters["out_of_stock"]
            or filters["category"]
            or filters["min_rating"] is not None
            or filters["min_price"] is not None or filters["max_price"] is not None
            or filters["vendor"] or filters["tag"] or filters["q"]
        )

        collection_drop = {
            "name": collection["name"],
            "url": collection_url(base_url, obj) if obj else f"{base_url}/collections/all",
            "handle": obj.handle if obj else "all",
            # Written in the admin's rich-text editor; cleaned like section rich text
            "description": Markup(sanitize_html(obj.description)) if obj and obj.description else "",
            "image": obj.image_url if obj else "",
            "products": products[(page_number - 1) * per_page:page_number * per_page],
            "products_count": len(products),
            "total_count": len(all_products),
            "filters": {
                "active": filters_active,
                "available": filters["in_stock"] and not filters["out_of_stock"],
                "in_stock": filters["in_stock"],
                "out_of_stock": filters["out_of_stock"],
                "in_stock_count": in_stock_count,
                "out_of_stock_count": out_of_stock_count,
                "category": filters["category"],
                "categories": categories_facet,
                "selected_category": filters["category"][0] if filters["category"] else "",
                "min_rating": filters["min_rating"] if filters["min_rating"] is not None else "",
                "ratings": ratings_facet,
                "min_price": filters["min_price"] if filters["min_price"] is not None else "",
                "max_price": filters["max_price"] if filters["max_price"] is not None else "",
                "price_floor": min(priced) if priced else None,
                "price_ceiling": max(priced) if priced else None,
                "vendors": [{"name": n, "count": c, "selected": n in filters["vendor"]} for n, c in sorted(vendors.items())],
                "tags": [{"name": n, "count": c, "selected": n in filters["tag"]} for n, c in sorted(tags.items())],
                "query": filter_query,
                "q": filters["q"],
            },
            "sort": sort,
            "sort_options": SORT_OPTIONS,
            "page": page_number,
            "pages": pages,
        }

    template_data = data["templates"].get(page) or ({"order": [], "sections": {}} if customer_page else default_template(page))

    # Posts are read only where they show: the blog pages and "Latest posts" sections
    shows_posts = page in ("blog", "article") or any(
        SECTIONS.get(s["type"], {}).get("uses_articles") for s in template_data["sections"].values()
    )
    posts = blog_posts(store, base_url, editor) if shows_posts else []
    blog_drop = article_drop = None
    if page == "blog":
        per_page = next(
            (s["settings"]["posts_per_page"] for s in template_data["sections"].values() if s["type"] == "main-blog"), 9
        )
        blog_drop = _blog_drop(posts, settings, base_url, per_page, page_number, blog_filter)
    elif page == "article" and posts:
        index = next((i for i, p in enumerate(posts) if p["handle"] == article), 0)
        article_drop = _article_drop(posts, index)
    page_drop = page_content(store, base_url, page_handle, editor, page) if base_page(page) == "page" else None

    canonical_url = ""
    if product:
        prod_path = f"{base_url}/products/{product.id}"
        canonical_url = request.build_absolute_uri(prod_path) if request else prod_path
    elif collection_drop and collection_drop.get("url"):
        col_url = collection_drop["url"]
        canonical_url = request.build_absolute_uri(col_url) if request else col_url
    elif page_drop and page_drop.get("url"):
        p_url = page_drop["url"]
        canonical_url = request.build_absolute_uri(p_url) if request else p_url
    elif page == "index":
        home_path = f"{base_url}/"
        canonical_url = request.build_absolute_uri(home_path) if request else home_path
    elif request and request.path:
        canonical_url = request.build_absolute_uri(request.path)

    product_json_ld = _product_json_ld(product, product_drop_, store, canonical_url, request) if product else Markup("")
    if product_drop_:
        product_drop_["json_ld"] = product_json_ld

    cart_lines_data = cart_data.view_data(cart_data.open_cart(store, cart_session), base_url)
    if editor and page == "checkout" and not cart_lines_data.get("lines"):
        sample_prod = published_products(store).first()
        sample_variant = sample_prod.variants.order_by("created_at").first() if sample_prod else None
        title = sample_prod.title if sample_prod else "Sample Product"
        price = str(sample_variant.price) if sample_variant and sample_variant.price is not None else "49.00"
        img = sample_prod.images.first().url if sample_prod and sample_prod.images.exists() else ""
        cart_lines_data = {
            "count": 1,
            "subtotal": price,
            "lines": [{
                "id": "sample-1",
                "title": title,
                "url": f"{base_url}/collections/all",
                "image": img,
                "unit_price": price,
                "quantity": 1,
                "total": price,
                "at_max": False,
                "warning": "",
            }],
        }

    menu_links = navbar_menu_links(store, base_url)
    common = {
        "shop": dict(
            shop, blog_url=f"{base_url}/blog", slug=store.store_slug,
            currency=(getattr(store, "currency", None) or "USD").upper(),
            **dict(zip(("country", "phone_code"), _STORE_COUNTRY_BY_CURRENCY.get((getattr(store, "currency", None) or "").upper(), ("", "")))),
        ),
        "settings": settings,
        "product": product_drop_,
        "product_json_ld": product_json_ld,
        "canonical_url": canonical_url,
        "collection": collection_drop,
        "collections": nav,
        "blog": blog_drop,
        "article": article_drop,
        "page": page_drop,
        "template": page,
        "return_url": request.get_full_path() if request else "",
        "wishlist_ids": wishlist_ids,
        "wishlist_count": len(wishlist_ids),
        "cart_count": cart_count or cart_lines_data.get("count", 0),
        # Liquid's `cart` (item_count + lines & subtotal for cart and checkout templates)
        "cart": {"item_count": cart_count or cart_lines_data.get("count", 0), **cart_lines_data},
        "cart_session": cart_session,
        # The layout's visit-tracking beacon: not in the customizer, nor for store members previewing the store
        "track_visits": bool(request) and not editor and not getattr(request, "_no_track", False),
        "store_details": {
            "tax_rate": str(store.tax_rate or 0),
            "prices_include_tax": bool(store.prices_include_tax),
            "shipping_flat_rate": str(store.shipping_flat_rate or "0.00"),
            "free_shipping_threshold": str(store.free_shipping_threshold or "") if store.free_shipping_threshold is not None else "",
        },
        "customer": _customer_drop(customer, customer_user, store, base_url) if customer else (_sample_customer_drop(base_url) if editor and customer_page == "account" else None),
        "customer_logged_in": customer is not None,
        # Settings > Customer accounts
        "show_sign_in_links": bool(getattr(store, "show_sign_in_links", True)),
        "store_credit_enabled": bool(getattr(store, "store_credit_enabled", True)),
        # Settings > Checkout
        "checkout_settings": {
            "require_login": bool(store.checkout_require_login),
            "full_name": store.checkout_full_name,
            "company": store.checkout_company,
            "address2": store.checkout_address2,
            "phone": store.checkout_phone,
        },
        "error": auth_error or "",
        "success": auth_success or "",
        "order_completed": order_completed,
        "order": order or {},
        "countries": tax_rules.country_choices() if page == "checkout" else (),
        "countries_json": Markup(tax_rules.country_choices_json()) if page == "checkout" else Markup("[]"),
        # True in the customizer preview: templates may show hints that shoppers never see
        "design_mode": editor,
        "menu_links": menu_links,
        **layout_data(
            settings, base_url, nav, menu_links,
            dead=dead_menu_urls(store, [u for _, u in _menu_lines(settings.get("header_menu"))]
                                + [u for _, u in _menu_lines(settings.get("footer_menu"))]),
        ),
    }

    # The synced sections, rendered from their saved (or, in the preview, unsaved) values
    synced_html = {}
    env_key = _env_key(files, base_url, settings["currency_symbol"]) if synced else None
    for name, section in synced.items():
        synced_html[name] = _synced_html(
            store, store_theme, name, section, data, env, env_key, common, editor,
            wishlist_installed=wishlist_installed,
        )
        if only_section == name:
            return synced_html[name]

    visible = [
        (section_id, template_data["sections"][section_id])
        for section_id in template_data["order"]
        if not template_data["sections"][section_id].get("hidden")
    ]
    if only_section is not None:
        visible = [(i, sec) for i, sec in visible if i == only_section]
    elif page == "index" and not visible:
        fallback = resolve({"templates": {"index": {
            "order": [i for i, _ in FALLBACK_INDEX], "sections": dict(FALLBACK_INDEX),
        }}})
        visible = list(fallback["templates"]["index"]["sections"].items())

    real_ids = set(template_data["sections"])
    theme_button = _theme_button(settings)
    tokens = (store_theme.theme.theme_data or {}).get("tokens")
    # The phone rules for page and blog content: only on pages that show it (always in the preview, where sections come and go)
    shows_content = editor or any(sec.get("type") in ("main-page", "main-article") for _, sec in visible)
    html = [google_fonts_link(_collect_fonts(data)), theme_css(settings, tokens), SECTION_CSS,
            *([CONTENT_MOBILE_CSS] if shows_content else []), TYPE_CSS]

    html.append(CUSTOM_CSS)
    if page != "checkout":
        html.append(store_custom_css(settings))
    # Last of the head styles, so its !important declarations beat a store's own header/footer CSS regardless
    # of where in the document that CSS sits (see MOBILE_HEADER_FOOTER_FIX_CSS)
    html.append(MOBILE_HEADER_FOOTER_FIX_CSS)
    page_styles = len(html)

    spans = {}  # section id -> its part of `html` (to put it in its slot)
    for section_id, raw_section in visible:
        # "Latest posts" with no posts to show is left out of the live store
        if SECTIONS.get(raw_section.get("type"), {}).get("uses_articles") and not posts and not editor:
            continue
        span_start = len(html)
        section = dict(raw_section, id=section_id)
        section["settings"] = _prepare(section["type"], section["settings"])
        path = f"sections/{section['type']}.liquid"
        wrap = editor and section_id in real_ids

        if wrap:
            # The customizer preview labels a section with the name the sections list shows
            label = section["settings"].get("heading") or SECTIONS.get(section["type"], {}).get("name", "")
            html.append(Markup(f'<div data-tss-section="{escape(section_id)}" data-tss-label="{escape(label)}">'))
        html.append(_wrap_attrs(section_id, raw_section["settings"], theme_button))
        if page != "checkout" and _section_css(section_id, raw_section["settings"]):
            # Section > Advanced > Custom CSS, nested inside the section's own wrapper so it stays there
            html.append(Markup(f'<style>[data-tss-css="{section_id}"]{{{_section_css(section_id, raw_section["settings"])}}}</style>'))

        if section["type"] == "custom":
            html.append(_render_custom(section, store, env, base_url, theme_button))

        elif section["type"] == "why-sipnow":
            html.append(_render_why_sipnow(section))

        elif path not in files:
            html.append(Markup(f"<!-- {escape(path)} is missing -->"))

        else:
            # The template sees only its own blocks (e.g. slides); visible ones only
            all_blocks = section.get("blocks", [])
            section["blocks"] = [b for b in all_blocks if b["type"] not in GENERIC_BLOCK_TYPES and not b.get("hidden")]
            # Slides carry the same text options as blocks; the template puts them on the slide's text
            for own in section["blocks"]:
                t_classes, t_style = text_attrs(own["settings"])
                own["settings"] = dict(own["settings"], _t_class=" ".join(t_classes), _t_style=";".join(t_style))
            extra_blocks = [dict(b, _index=i) for i, b in enumerate(all_blocks) if b["type"] in GENERIC_BLOCK_TYPES]

            if section["type"] == "match-quiz":
                _match_quiz_links(store, base_url, section["blocks"])

            if section["type"] == "promotions":
                # The cart icon and wishlist heart blocks are read below, they are not promotion cards
                section["blocks"] = [b for b in section["blocks"] if b["type"] == "promotion"]
                promotions_path = "/collections/promotions"
                for block in section["blocks"]:
                    if str(block["settings"].get("button_label") or "").strip().casefold() == "shop offers":
                        block["settings"]["button_link"] = promotions_path
                for block in extra_blocks:
                    if block["type"] == "button" and str(
                        block["settings"].get("label") or ""
                    ).strip().casefold() == "shop offers":
                        block["settings"]["link"] = promotions_path

                promotions_collection = _find_collection(
                    store, section["settings"].get("view_all_collection")
                )
                section["view_all_url"] = (
                    collection_url(base_url, promotions_collection) if promotions_collection else ""
                )
                # The chosen collection's products (published, newest first), read on every render;
                # no collection: the promotion cards only
                section["products"] = (
                    _products(store, base_url, collection=promotions_collection,
                              limit=section["settings"].get("product_limit"))
                    if promotions_collection else []
                )
                section["has_collection"] = promotions_collection is not None

            # The product page's "Product information" accordion; the template places it under the description
            product_info = ""
            if section["type"] == "main-product" and product_drop_:
                info = next(
                    ((i, b) for i, b in enumerate(all_blocks) if b["type"] == "product_info" and not b.get("hidden")),
                    None,
                )
                if info:
                    product_info = _product_info_html(info[1], info[0], product_drop_["details"], section_id, editor)
                section["product_info"] = Markup(product_info)
                # The "Wishlist heart" block: its settings, or None when the owner removed it (or hid it)
                heart = next((b for b in all_blocks if b["type"] == "wishlist_heart" and not b.get("hidden")), None)
                section["wishlist_heart"] = heart["settings"] if heart else None

            _sec_schema = SECTIONS.get(section.get("type"), {})
            _sec_blocks = _sec_schema.get("blocks", {})
            if "wishlist_heart" in _sec_blocks and section.get("type") != "main-product":
                # The "Wishlist heart" block of a section with product cards: its settings, or None when hidden or never added
                heart_block = next((b for b in all_blocks if b["type"] == "wishlist_heart" and not b.get("hidden")), None)
                section["wishlist_heart"] = heart_block["settings"] if heart_block else None

            if "cart_icon" in _sec_blocks:
                # The "Cart icon" block: its settings, or None when the owner hid it (or never added it)
                cart_block = next((b for b in all_blocks if b["type"] == "cart_icon" and not b.get("hidden")), None)
                section["cart_icon"] = cart_block["settings"] if cart_block else None

            if "card_layout" in _sec_blocks:
                # The built-in "Product card" block: every card of the section is drawn from it
                # (snippets/product-card-blocks.liquid), with the cart icon and heart inside it.
                card_at = next(((i, b) for i, b in enumerate(all_blocks) if b["type"] == "card_layout"), None)
                # Whether snippets/product-card.liquid was edited does not matter (_with_card_blocks).
                if card_at and "section.card" in (files.get(path) or "") and _CARD_BLOCKS_PATH in files:
                    section["card"] = _build_card(section_id, card_at[0], card_at[1], editor, section["settings"])
                    section["cart_icon"] = None
                    section["wishlist_heart"] = None
                else:
                    # The section's own code draws its cards some other way (no place to hook the card block into): it
                    # keeps drawing them, with the cart icon and heart the block's parts say
                    section["card"] = None
                    if card_at:
                        shown = {c["type"]: c["settings"] for c in card_at[1].get("children") or [] if not c.get("hidden")}
                        section["cart_icon"] = shown.get("card_cart_icon")
                        section["wishlist_heart"] = shown.get("card_wishlist")

            # The "wishlist" app: hide the heart wherever this section would show it, however it's drawn
            # (the plain "Wishlist heart" block, or the "Product card" block's own wishlist part).
            if not wishlist_installed:
                section["wishlist_heart"] = None
                if section.get("card") is not None:
                    section["card"] = dict(section["card"], wishlist=None, has_wishlist=False)

            if _sec_schema.get("uses_products"):
                ss = section["settings"]
                limit = ss.get("limit")
                # "Load more": render more cards than `limit`; the template shows `limit` first
                if ss.get("load_more") and ss.get("layout") == "grid" and ss.get("source") != "products":
                    limit = LOAD_MORE_MAX
                # Pages of products: every page's cards are drawn, the template shows one page at a time
                if ss.get("pagination") and ss.get("layout") in ("grid", "list"):
                    limit = int(ss.get("per_page") or 8) * int(ss.get("max_pages") or 3)
                section["products"] = _section_products(
                    store, base_url, ss, limit, exclude=product.pk if product else None, product=product,
                )

            if _sec_schema.get("uses_articles"):
                ss = section["settings"]
                wanted = slugify(ss.get("category") or "")
                shown = [p for p in posts if not wanted or (p["category"] and p["category"]["handle"] == wanted)]
                if article_drop:
                    shown = [p for p in shown if p["handle"] != article_drop["handle"]]
                section["articles"] = shown[:ss.get("limit") or 3]

            # The slideshow template has no heading of its own; show the section heading above it
            if section["type"] == "slideshow" and section["settings"].get("heading") and section["blocks"]:
                html.append(Markup(
                    '<div class="page-width" style="padding-top:32px">'
                    f'<h2 class="section-heading">{escape(section["settings"]["heading"])}</h2></div>'
                ))

            try:
                rendered = env.get_template(path).render(section=section, **common)
                if section["type"] == "main-product":
                    oos_flag = "true" if section["settings"].get("disable_out_of_stock", settings.get("disable_out_of_stock_add_to_cart", True)) else "false"
                    oos_label = escape(str(section["settings"].get("sold_out_label") or settings.get("sold_out_button_label") or "Sold out"))
                    rendered = f'<div data-stock-config data-disable-oos="{oos_flag}" data-sold-out-label="{oos_label}" style="display:none"></div>\n' + rendered
                html.append(Markup(rendered))
                # A product template edited before the accordion existed doesn't place it: show it after the section
                if product_info and "data-product-info" not in rendered:
                    html.append(Markup(f'<div class="page-width">{product_info}</div>'))
            except LiquidError as error:
                html.append(_error_box(path, error))

            # Blocks added to a ready-made section show after its own content
            extra = _render_blocks(extra_blocks, store, env, base_url, theme_button)
            if extra:
                html.append(Markup(
                    f'<div class="page-width tss-extra-blocks"><div class="tss-blocks">{"".join(extra)}</div></div>'
                ))

        html.append(Markup("</div>"))
        if wrap:
            html.append(Markup("</div>"))
        spans[section_id] = (span_start, len(html))

    if only_section is not None:
        return Markup("\n".join(html[page_styles:]))

    scripts_start = len(html)
    html.append(ANIMATION_JS)
    html.append(BLOCKS_JS)
    html.append(PRODUCT_INFO_JS)
    html.append(SEARCH_JS)
    html.append(_stock_config_script(settings))
    html.append(STOCK_JS)

    if slots is None:
        content = env.get_template(template_path).render(
            sections=Markup("\n".join(html)),
            **common,
        )
    else:
        content = _fill_slots(
            env.get_template(template_path).render(sections=Markup(""), **common),
            [section_id for section_id in template_data["order"]],
            {sid: "\n".join(html[a:b]) for sid, (a, b) in spans.items()},
            [sid for sid, _ in visible],
            "\n".join(html[:page_styles]),
            "\n".join(html[scripts_start:]),
        )

    if cart_page:
        # The cart page is the cart snippet in 'page' mode (see snippets/cart.liquid): no template file
        cart_opts = cart_data.options(store_theme, files)
        cart_lines = cart_data.view_data(cart_data.open_cart(store, cart_session), base_url)
        cart_content = env.from_string(
            "{% render 'cart', mode: 'page', cart: cart, settings: cart_opts, session: cart_session %}"
        ).render(**{**common, "cart": cart_lines, "cart_opts": cart_opts})
        content = Markup("".join((
            "\n".join(html[:page_styles]),
            (f'<div data-tss-section="page-snippet" data-tss-fixed data-tss-label="Cart">{cart_content}</div>'
             if editor else str(cart_content)),
        )))

    if wishlist_page_ids is not None:
        # The wishlist page is the wishlist snippet in 'page' mode (see snippets/wishlist.liquid): no template file
        products = wishlist_products or {}
        saved = [product_drop(products[pid], base_url) for pid in wishlist_page_ids if pid in products]
        # Sample products: only in the customizer, only when the owner switched them on, and only while the real
        # list is empty (a real list is always shown as it is)
        sample = bool(editor and wishlist_samples and not saved)
        if sample:
            saved = [product_drop(p, base_url) for p in published_products(store).order_by("-created_at")[:4]]
            sample = bool(saved)
        wishlist_content = env.from_string(
            "{%- assign back_to = shop.url | append: '/wishlist/' -%}"
            "{% render 'wishlist', mode: 'page', items: wishlist_items, wishlist_ids: wishlist_ids, return_url: back_to %}"
        ).render(**{**common, "wishlist_items": saved, "wishlist_ids": [] if sample else wishlist_page_ids})
        if editor:
            # Done here, not in the theme's snippet, so every store's own copy of it behaves the same
            if saved and not sample:
                # The empty state the script puts in when the last card is removed: the snippet's own markup,
                # kept in an inert <template> (never visible text), so it always matches what the store shows
                empty_page = env.from_string(
                    "{% render 'wishlist', mode: 'page', items: wishlist_items, wishlist_ids: wishlist_ids %}"
                ).render(**{**common, "wishlist_items": [], "wishlist_ids": []})
                found = re.search(r'<div class="wishlist-page__empty">.*?</div>', str(empty_page), re.S)
                if found:
                    wishlist_content = Markup(
                        str(wishlist_content) + f'<template id="tss-wishlist-empty">{found.group(0)}</template>'
                        + WISHLIST_PREVIEW_JS)
            if sample:
                wishlist_content = Markup(
                    WISHLIST_SAMPLE_CSS + str(wishlist_content).replace(
                        '<div class="wishlist-page__grid">',
                        '<p class="wishlist-page__sample-note" style="margin:0 0 12px;color:var(--muted)">'
                        'Sample products (preview only)</p><div class="wishlist-page__grid wishlist-page__grid--sample">', 1))
        content = Markup("".join((
            "\n".join(html[:page_styles]),
            (f'<div data-tss-section="page-snippet" data-tss-fixed data-tss-label="Wishlist">{wishlist_content}</div>'
             if editor else str(wishlist_content)),
        )))

    if customer_page:
        tpl_name = f"templates/{customer_page}.liquid"
        alt_tpl_name = f"templates/customers-{customer_page}.liquid"
        target_tpl = tpl_name if tpl_name in files else (alt_tpl_name if alt_tpl_name in files else None)

        if target_tpl:
            cust_content = env.get_template(target_tpl).render(**common)
        else:
            if customer_page in ("login", "register"):
                cust_content = env.from_string(
                    "{% render 'customer-auth', mode: mode, customer: customer, return_url: return_url, error: error, success: success %}"
                ).render(**{**common, "mode": customer_page})
            else:
                cust_content = env.from_string(
                    "{% render 'customer-account', customer: customer, orders: customer.orders, addresses: customer.addresses, error: error, success: success, wishlist_count: wishlist_count %}"
                ).render(**common)

        if customer_page in ("login", "register"):
            cust_content = customer_auth_content(cust_content, customer_page, cart_session=cart_session)

        content = Markup("".join((
            "\n".join(html[:page_styles]),
            cust_content,
        )))

    description = ""
    if product:
        title = (product.seo_title or "").strip() or product.title
        raw_desc = (product.seo_description or "").strip() or (product.description or "")
        description = _clean_text(raw_desc, 160)
    elif cart_page:
        title = "Cart"
    elif page == "checkout":
        title = "Checkout"
    elif wishlist_page_ids is not None:
        title = "Wishlist"
    elif customer_page == "login":
        title = "Sign in or create account"
    elif customer_page == "register":
        title = "Create Account"
    elif customer_page == "account":
        title = "My Account"
    elif collection_drop:
        title = (collection["obj"].seo_title if collection["obj"] else "") or collection_drop["name"]
        raw_desc = (collection["obj"].seo_description if collection["obj"] else "") or (collection["obj"].description if collection["obj"] else "")
        description = _clean_text(raw_desc, 160)
    elif page_drop:
        title = page_drop["seo_title"] or page_drop["title"]
        description = _clean_text(page_drop.get("seo_description"), 160)
    elif article_drop:
        title = article_drop["title"]
        raw_desc = article_drop.get("excerpt") or article_drop.get("body") or ""
        description = _clean_text(raw_desc, 160)
    elif blog_drop:
        title = blog_drop["title"]
        description = _clean_text(blog_drop.get("description"), 160)
    else:
        title = store.store_name

    page_html = env.get_template("layout/theme.liquid").render(
        content_for_layout=Markup(content),
        page_title=title,
        page_description=description,
        **common,
    )
    for name, html in synced_html.items():
        page_html = page_html.replace(SECTION_PLACEHOLDER.format(name), str(html))
    # Theme settings > Logo and favicon: the layout file (Edit code) has no favicon tag, so it is added here
    favicon = str(settings.get("favicon_url") or "")
    if _FAVICON_URL.fullmatch(favicon):
        page_html = page_html.replace("</head>", f'<link rel="icon" href="{escape(favicon)}">\n</head>', 1)
    if customer is not None and customer_user is not None and request is not None and not editor:
        from ..views import customer_link_token
        page_html = _with_customer_link(page_html, customer_link_token(store, customer_user), base_url)
    elif cart_session and request is not None and not editor:
        page_html = _with_guest_cart_link(page_html, cart_session, base_url)
    return page_html

