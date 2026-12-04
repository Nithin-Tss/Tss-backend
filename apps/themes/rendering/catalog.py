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

from .css import SHOWN_REVIEWS


def _catalog(store):
    """Published products with what the product cards can show (tags, rating, category).

    Rating and review count are correlated subqueries, not joins on reviews: a join multiplies every
    product row by its reviews and makes the database aggregate over the whole catalog, which is slow
    on pages that list every product (collection pages and their preview)."""
    from apps.catalog.models import ProductReview

    shown = ProductReview.objects.filter(product=OuterRef("pk"), status__in=SHOWN_REVIEWS).order_by().values("product")
    return published_products(store).select_related("category").prefetch_related("product_tags__tag").annotate(
        avg_rating=Subquery(shown.annotate(a=Avg("rating")).values("a"), output_field=FloatField()),
        review_count=Coalesce(
            Subquery(shown.annotate(c=Count("pk")).values("c"), output_field=IntegerField()), Value(0)
        ),
    )


def _sold_count():
    """How many of the product were ordered (cancelled orders do not count)."""
    sold = (
        OrderItem.objects.filter(product=OuterRef("pk"))
        .exclude(order__status="cancelled")
        .values("product")
        .annotate(total=Sum("quantity"))
        .values("total")
    )
    return Coalesce(Subquery(sold, output_field=IntegerField()), Value(0))


def _best_sellers(store, base_url, limit):
    qs = _catalog(store).annotate(sold=_sold_count()).order_by("-sold", "-created_at")
    return [product_drop(p, base_url) for p in qs[:limit]]


LISTING_SCAN = 400


def _section_products(store, base_url, ss, limit, exclude=None, product=None):
    """
    The products of a product grid / carousel from its settings: source, filters (on sale, stock, price) and sort.
    A section that only uses what it had before (a source from the first four, the manual order, no filter) is
    read exactly as it always was, so existing stores show the same products.
    """
    source = ss.get("source") or "collection"
    chosen = ss.get("products") or []
    sort = ss.get("sort") or "manual"
    only_sale = bool(ss.get("only_on_sale")) or source == "on_sale"
    stock = ss.get("stock_filter") or "all"
    low, high = _number(ss.get("price_min")), _number(ss.get("price_max"))
    low, high = (low or None), (high or None)  # 0 = no limit
    legacy_source = source in ("collection", "products", "newest", "best_sellers")
    plain = sort == "manual" and not only_sale and stock == "all" and low is None and high is None

    if legacy_source and plain:
        if source == "products" or (source == "collection" and chosen and not ss.get("collection")):
            return _chosen_products(store, base_url, chosen, limit)
        if source == "best_sellers":
            return _best_sellers(store, base_url, limit)
        collection_obj = _find_collection(store, ss.get("collection")) if source == "collection" else None
        return _products(store, base_url, collection=collection_obj, limit=limit, exclude=exclude)

    qs = _catalog(store).annotate(sold=_sold_count())
    if exclude is not None:
        qs = qs.exclude(pk=exclude)
    picked = None
    if source == "products" or (source == "collection" and chosen and not ss.get("collection")):
        picked = [str(i) for i in chosen]
        qs = qs.filter(pk__in=picked)
    elif source == "collection":
        collection_obj = _find_collection(store, ss.get("collection"))
        if collection_obj is not None:
            qs = qs.filter(pk__in=collection_product_ids(collection_obj))
    elif source == "featured":
        qs = qs.filter(product_tags__tag__name__iexact="featured").distinct()
    elif source == "new_arrivals":
        days = ss.get("new_days") or 14
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=int(days)))
    elif source == "related":
        if product is None:
            return []
        tag_ids = list(product.product_tags.values_list("tag_id", flat=True))
        related = Q(pk__in=[])
        if product.category_id:
            related |= Q(category_id=product.category_id)
        if tag_ids:
            related |= Q(product_tags__tag_id__in=tag_ids)
        qs = qs.filter(related).distinct()
    if source == "best_sellers":
        qs = qs.order_by("-sold", "-created_at")

    rows = list(qs[:LISTING_SCAN])
    if picked is not None:
        order = {pid: i for i, pid in enumerate(picked)}
        rows.sort(key=lambda p: order.get(str(p.pk), len(order)))
    drops = [(p, product_drop(p, base_url)) for p in rows]

    if only_sale:
        drops = [(p, d) for p, d in drops if d["on_sale"]]
    if stock == "in_stock":
        drops = [(p, d) for p, d in drops if not d["is_sold_out"]]
    elif stock == "out_of_stock":
        drops = [(p, d) for p, d in drops if d["is_sold_out"]]
    if low is not None:
        drops = [(p, d) for p, d in drops if d["price"] is not None and d["price"] >= low]
    if high is not None:
        drops = [(p, d) for p, d in drops if d["price"] is not None and d["price"] <= high]

    if sort == "newest":
        drops.sort(key=lambda x: x[0].created_at, reverse=True)
    elif sort == "oldest":
        drops.sort(key=lambda x: x[0].created_at)
    elif sort == "price-asc":
        drops.sort(key=lambda x: (x[1]["price"] is None, x[1]["price"] or 0))
    elif sort == "price-desc":
        drops.sort(key=lambda x: (x[1]["price"] is None, -(x[1]["price"] or 0)))
    elif sort in ("name-asc", "name-desc"):
        drops.sort(key=lambda x: (x[1]["title"] or "").casefold(), reverse=sort == "name-desc")
    elif sort == "best_selling":
        drops.sort(key=lambda x: (-(x[0].sold or 0), -x[0].created_at.timestamp()))
    return [d for _, d in drops[:limit]]


LOAD_MORE_MAX = 96


PAGE_SIZE = 20


SORTS = {
    "newest": None,  # the catalog's own order
    "title-asc": lambda d: (d["title"] or "").casefold(),
    "title-desc": None,  # A-Z reversed, see the sort in render_page
    "price-asc": lambda d: (d["price"] is None, d["price"] or 0),
    "price-desc": lambda d: (d["price"] is None, -(d["price"] or 0)),
}


DEFAULT_SORT = "title-asc"


SORT_OPTIONS = [
    {"value": "title-asc", "label": "Alphabetically, A–Z"},
    {"value": "title-desc", "label": "Alphabetically, Z–A"},
    {"value": "price-asc", "label": "Price, low to high"},
    {"value": "price-desc", "label": "Price, high to low"},
    {"value": "newest", "label": "Featured"},
]


def _number(value):
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


def _with_category_ids(store, filters):
    """Category filters given by name (older links) are turned into ids: the links built from them then keep working."""
    wanted = filters.get("category") or []
    if not wanted:
        return filters
    from apps.catalog.models import Category

    by_name = {}
    for pk, name in Category.objects.filter(store=store).values_list("pk", "name"):
        by_name.setdefault(name.strip().lower(), []).append(str(pk))
    ids = []
    for value in wanted:
        for found in by_name.get(value.strip().lower(), [value]):
            if found not in ids:
                ids.append(found)
    return {**filters, "category": ids}


def parse_collection_filters(params):
    """?available=1&stock_status=in_stock|out_of_stock&category=&min_rating=&min_price=&max_price=&vendor=&tag= -> filter dict."""
    many = params.getlist if hasattr(params, "getlist") else lambda k: [params[k]] if params.get(k) else []

    stock_status = set(many("stock_status"))
    if params.get("in_stock") == "1" or params.get("available") == "1":
        stock_status.add("in_stock")
    if params.get("out_of_stock") == "1":
        stock_status.add("out_of_stock")

    rating_vals = [_number(r) for r in many("rating") + many("min_rating") if _number(r) is not None]
    min_rating = min(rating_vals) if rating_vals else None

    return {
        "stock_status": sorted(stock_status),
        "in_stock": "in_stock" in stock_status,
        "out_of_stock": "out_of_stock" in stock_status,
        "available": "in_stock" in stock_status and "out_of_stock" not in stock_status,
        "category": [c for c in many("category") if c],
        "min_rating": min_rating,
        "min_price": _number(params.get("min_price", "")),
        "max_price": _number(params.get("max_price", "")),
        "vendor": [v for v in many("vendor") if v],
        "tag": [t for t in many("tag") if t],
        # ?q= : the words typed in the header's search box
        "q": " ".join(str(params.get("q") or "").split())[:100],
    }


def _matches_filters(product, f, skip=None):
    """Whether a product passes the filters, ignoring the group named in `skip` (for facet counts)."""
    # 1. Stock Status: In stock / Out of stock
    # If both selected or neither selected: do not restrict products by stock status
    if skip not in ("available", "stock_status"):
        in_stock = f.get("in_stock")
        out_of_stock = f.get("out_of_stock")
        if in_stock and not out_of_stock:
            if product["is_sold_out"]:
                return False
        elif out_of_stock and not in_stock:
            if not product["is_sold_out"]:
                return False

    # 2. Category filtering
    if skip != "category" and f.get("category"):
        cat_id = product.get("category_id")
        cat_name = product.get("category_name")
        if not (cat_id in f["category"] or (cat_name and cat_name in f["category"])):
            return False

    # 3. Customer Rating filtering
    if skip != "rating" and f.get("min_rating") is not None:
        rating = product.get("rating")
        if rating is None or rating < f["min_rating"]:
            return False

    # 4. Price range filtering
    if skip != "price":
        price = product["price"]
        if f["min_price"] is not None and (price is None or price < f["min_price"]):
            return False
        if f["max_price"] is not None and (price is None or price > f["max_price"]):
            return False

    # 5. Vendor
    if skip != "vendor" and f["vendor"] and product["vendor"] not in f["vendor"]:
        return False

    # 6. Tag
    if skip != "tag" and f["tag"] and not set(f["tag"]) & set(product["tags"]):
        return False

    # 7. Search: matches product title, vendor, product type, or tags
    if f.get("q"):
        query = str(f["q"]).strip().lower()
        if query:
            words = query.split()
            title_lower = (product.get("title") or "").lower()
            haystack = " ".join([
                title_lower,
                (product.get("vendor") or "").lower(),
                (product.get("product_type") or "").lower(),
                *(str(t).lower() for t in product.get("tags") or []),
            ])
            # Partial match on title substring or all search words present in product data
            if not (query in title_lower or all(w in haystack for w in words)):
                return False

    return True


def _filter_query(f, sort):
    """The query string (no page) that keeps the current filters and sort in links."""
    pairs = [("sort", sort)]
    for s in f.get("stock_status", []):
        pairs.append(("stock_status", s))
    for c in f.get("category", []):
        pairs.append(("category", c))
    if f.get("min_rating") is not None:
        pairs.append(("min_rating", f["min_rating"]))
    if f["min_price"] is not None:
        pairs.append(("min_price", f["min_price"]))
    if f["max_price"] is not None:
        pairs.append(("max_price", f["max_price"]))
    pairs += [("vendor", v) for v in f["vendor"]] + [("tag", t) for t in f["tag"]]
    if f.get("q"):
        pairs.append(("q", f["q"]))
    return urlencode(pairs)


FEW_LEFT = 5


_few_left_at = ContextVar("few_left_at", default=FEW_LEFT)


def _few_left_threshold(data):
    """The product page's "Only a few left" setting (low_stock_threshold, default 5): cards use the same number."""
    template = (data.get("templates") or {}).get("product") or default_template("product")
    for section in (template.get("sections") or {}).values():
        if section.get("type") == "main-product":
            try:
                return max(int((section.get("settings") or {}).get("low_stock_threshold")), 1)
            except (TypeError, ValueError):
                break
    return FEW_LEFT


NEW_PRODUCT_DAYS = 14


MAX_BADGES = 2


def product_badges(tags, sold_out, few_left, is_new):
    """
    The labels a product card shows over its image, most important first: "Sold out", "Few left",
    the merchant's own (a tag written "badge:Best seller" shows "Best seller") and "New" for
    products added in the last NEW_PRODUCT_DAYS days. A product with a "badge:..." tag of its own
    does not get the automatic "New".
    """
    badges = []
    if sold_out:
        badges.append("Sold out")
    elif few_left:
        badges.append("Few left")
    custom = False
    for tag in tags:
        label = tag[6:].strip() if tag.lower().startswith("badge:") else ""
        if label:
            custom = True
        if label and label not in badges:
            badges.append(label[:24])
    if is_new and not custom and "New" not in badges:
        badges.append("New")
    return badges[:MAX_BADGES]


def _available(variant):
    """What shoppers can buy of one variant: max(sum of available over all locations, 0), as inventory.sellable."""
    return max(sum(item.available for item in variant.inventory_items.all()), 0)


def product_drop(product, base_url):
    images = [i.url for i in sorted(product.images.all(), key=lambda i: i.position)]
    variants = sorted(product.variants.all(), key=lambda v: v.created_at)
    prices = [v.price for v in variants]
    # On sale when the cheapest variant has a compare-at price above its price
    cheapest = min(variants, key=lambda v: v.price) if variants else None
    compare_at = cheapest.compare_at_price if cheapest else None
    on_sale = compare_at is not None and compare_at > cheapest.price
    if not on_sale:
        compare_at = None
    stock = {v.id: _available(v) for v in variants}
    available_total = sum(stock.values())
    # No inventory rows = not tracked: stock never limits it, so it is never "sold out" (like Shopify)
    tracked = {v.id: bool(v.inventory_items.all()) for v in variants}
    # A variant that keeps selling when out of stock, or isn't tracked, is never "sold out"
    selling_on = any(v.continue_selling or not tracked[v.id] for v in variants)
    sold_out = available_total <= 0 and not selling_on

    tags = [pt.tag.name for pt in product.product_tags.all()]
    few_left = 0 < available_total <= _few_left_at.get()
    created = getattr(product, "created_at", None)
    is_new = bool(created) and (timezone.now() - created).days < NEW_PRODUCT_DAYS

    category_id = str(product.category_id) if getattr(product, "category_id", None) else ""
    category_name = product.category.name if getattr(product, "category", None) else ""

    return {
        "id": str(product.id),
        "title": product.title,
        "url": f"{base_url}/products/{product.id}",
        "vendor": product.vendor or "",
        "product_type": product.product_type or "",
        # Written in the admin rich-text editor; cleaned on the way out so a stored script never reaches the page.
        "description": Markup(sanitize_embed(product.description)) if product.description else "",
        "price": min(prices) if prices else None,
        "price_varies": len(set(prices)) > 1,
        "compare_at_price": compare_at,
        "on_sale": on_sale,
        "images": images,
        "featured_image": images[0] if images else None,
        "tags": tags,
        "badges": product_badges(tags, sold_out, few_left, is_new),
        "is_new": is_new,
        "created_at": created,
        "category_id": category_id,
        "category_name": category_name,
        "options": product.options or [],
        # Stock for the templates: a number and a true/false. Quantity 0 (or no stock record) is sold out.
        "available_total": available_total,
        "is_sold_out": sold_out,
        "few_left": few_left,
        "sold_out": sold_out,  # older name, kept for theme copies that still use it
        "rating": round(float(product.avg_rating), 1) if getattr(product, "avg_rating", None) else None,
        "review_count": getattr(product, "review_count", 0) or 0,
        "variants": [
            {
                "id": str(v.id), "sku": v.sku or "", "price": v.price, "available_total": stock[v.id],
                # The "was" price, only while it is above the price
                "compare_at_price": v.compare_at_price if v.compare_at_price is not None and v.compare_at_price > v.price else None,
                "on_sale": v.compare_at_price is not None and v.compare_at_price > v.price,
                "continue_selling": v.continue_selling,
                "tracked": tracked[v.id],
                "is_sold_out": tracked[v.id] and stock[v.id] <= 0 and not v.continue_selling,
                # Option values chosen for this variant, e.g. {"Size": "Pack of 6"}
                "options": variant_options(v),
            }
            for v in variants
        ],
    }


DETAIL_LABELS = {
    "allergens": "Allergens",
    "food_recommendations": "Food recommendations",
    "storage_suggestions": "Storage suggestions",
}


def product_details(product, field_labels):
    """The product's filled Additional details, in admin order: [{"key", "label", "text"}]."""
    labels = field_labels if isinstance(field_labels, dict) else {}
    details = []
    for key in EXTRA_FIELDS:
        text = (getattr(product, key, None) or "").strip()
        label = str(labels.get(key) or DETAIL_LABELS.get(key) or "").strip()
        if text and label:
            details.append({"key": key, "label": label, "text": text})
    return details


def _clean_text(html_text, max_len=None):
    """Strip HTML tags safely, unescape HTML entities, and collapse whitespace."""
    if not html_text:
        return ""
    text = re.sub(r"<(br|p|div|li)[^>]*>", " ", str(html_text), flags=re.IGNORECASE)
    cleaned = " ".join(html.unescape(strip_tags(text)).split())
    if max_len and len(cleaned) > max_len:
        return cleaned[:max_len]
    return cleaned


def _product_json_ld(product, product_drop_, store, canonical_url, request=None):
    """Schema.org Product JSON-LD structured data."""
    if not product or not product_drop_:
        return Markup("")

    data = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": product.title,
    }

    desc = (product.seo_description or "").strip()
    if not desc and product.description:
        desc = _clean_text(product.description, 5000)
    else:
        desc = _clean_text(desc, 5000)
    if desc:
        data["description"] = desc

    images = []
    for img_url in product_drop_.get("images", []):
        if img_url:
            if img_url.startswith(("http://", "https://")):
                images.append(img_url)
            elif request:
                images.append(request.build_absolute_uri(img_url))
            else:
                images.append(img_url)
    if images:
        data["image"] = images

    if product.vendor:
        data["brand"] = {
            "@type": "Brand",
            "name": product.vendor,
        }

    first_variant = product.variants.order_by("created_at").first()
    if first_variant and first_variant.sku:
        data["sku"] = first_variant.sku

    if product_drop_.get("price") is not None:
        data["offers"] = {
            "@type": "Offer",
            "price": str(product_drop_["price"]),
            "priceCurrency": (getattr(store, "currency", None) or "USD").upper(),
            "availability": (
                "https://schema.org/OutOfStock"
                if product_drop_.get("is_sold_out")
                else "https://schema.org/InStock"
            ),
            "url": canonical_url,
        }

    avg_rating = getattr(product, "avg_rating", None)
    review_count = getattr(product, "review_count", 0)
    if avg_rating and review_count:
        data["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": str(round(float(avg_rating), 1)),
            "reviewCount": str(review_count),
        }

    json_str = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return Markup(f'<script type="application/ld+json">{json_str}</script>')


_CHEVRON = (
    '<svg class="tss-pinfo__icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="m6 9 6 6 6-6"/></svg>'
)


def _product_info_html(block, index, details, section_id, editor=False):
    """The "Product information" block: one accordion row per filled detail, or "" when there are none."""
    b = block["settings"]
    if not details:
        # The customizer still needs something to click to open the block's settings
        if editor:
            return (
                f'<div class="tss-pinfo" data-product-info data-tss-block="{int(index)}">'
                '<p class="tss-empty">Product information: this product has no Additional details filled in.</p></div>'
            )
        return ""

    style = [f"--pi-fs:{int(b.get('font_size') or 16)}px"]
    if b.get("divider_color"):
        style.append(f"--pi-line:{b['divider_color']}")
    heading = f'<h2 class="tss-pinfo__heading">{escape(b["heading"])}</h2>' if b.get("heading") else ""

    rows = []
    for i, detail in enumerate(details):
        is_open = i == 0 and bool(b.get("open_first"))
        row_id = f"pinfo-{section_id}-{detail['key']}"
        rows.append(
            f'<div class="tss-pinfo__item{" is-open" if is_open else ""}">'
            f'<h3 class="tss-pinfo__title"><button type="button" class="tss-pinfo__toggle" id="{escape(row_id)}-button" '
            f'aria-expanded="{"true" if is_open else "false"}" aria-controls="{escape(row_id)}">'
            f'<span>{escape(detail["label"])}</span>{_CHEVRON}</button></h3>'
            f'<div class="tss-pinfo__panel" id="{escape(row_id)}" role="region" aria-labelledby="{escape(row_id)}-button">'
            f'<div class="tss-pinfo__inner"><div class="tss-pinfo__text">{escape(detail["text"])}</div></div></div></div>'
        )

    return (
        f'<div class="tss-pinfo" data-product-info data-multiple="{"true" if b.get("allow_multiple") else "false"}" '
        f'data-tss-block="{int(index)}" style="{escape(";".join(style))}">{heading}{"".join(rows)}</div>'
    )


def collection_url(base_url, collection):
    return f"{base_url}/collections/{collection.handle or collection.id}"


def _find_collection(store, value):
    """A shown collection by id, handle or name (sections pick one); drafts are never found."""
    value = (value or "").strip()
    if not value:
        return None

    shown = published_collections(store)
    try:
        return shown.filter(id=uuid.UUID(value)).first()
    except ValueError:
        return shown.filter(handle=value).first() or shown.filter(name__iexact=value).first()


def _products(store, base_url, collection=None, limit=None, exclude=None):
    qs = _catalog(store)

    if collection is not None:
        # Its own products and those of the collections it includes, each product once
        qs = qs.filter(pk__in=collection_product_ids(collection))
    if exclude is not None:
        qs = qs.exclude(pk=exclude)
    if limit:
        qs = qs[:limit]

    return [product_drop(p, base_url) for p in qs]


def _chosen_products(store, base_url, ids, limit=None):
    """The products the owner picked, in the order they picked them (published ones only)."""
    by_id = {str(p.id): p for p in _catalog(store).filter(pk__in=ids)}
    picked = [by_id[i] for i in ids if i in by_id]
    return [product_drop(p, base_url) for p in picked[:limit]]


class _CollectionFinder:
    """
    Finds one of the store's collections from what a setting saved: its id, its handle, its name, or an address
    like /collections/<handle>. Every collection counts, published or not, so the link always goes to the chosen one
    (a draft or off-the-Online-Store collection shows once it is published). Also works after a rename: the id
    never changes, and a handle or name written from an older title is matched through the title's slug
    ("Beer & Cider" -> beer-cider). A real id, handle or name always wins over a slug.
    """

    def __init__(self, store):
        on_online_store = CollectionSalesChannel.objects.filter(collection=OuterRef("pk"), sales_channel__type=ONLINE)
        collections = list(Collection.objects.filter(store=store).annotate(on_online_store=Exists(on_online_store)))
        # Published ones first, so two collections with the same name resolve to the one shoppers can see
        collections.sort(key=lambda c: (not (c.status == Collection.ACTIVE and c.on_online_store), (c.name or "").casefold(), str(c.pk)))
        self._exact, self._slugs = {}, {}
        for c in collections:
            for key in (str(c.id), c.handle, (c.name or "").casefold()):
                if key:
                    self._exact.setdefault(key, c)
            slug = slugify(c.name or "")
            if slug:
                self._slugs.setdefault(slug, c)

    def find(self, value):
        value = str(value or "").strip()
        path = _COLLECTION_PATH.match(value)
        if path:
            value = path.group(1)
        return self._exact.get(value) or self._exact.get(value.casefold()) or self._slugs.get(slugify(value))


_COLLECTION_PATH = re.compile(r"^/collections/([^/?#]+)/?$")


def _match_quiz_links(store, base_url, blocks):
    """
    "Find your match quiz": each answer's collection setting becomes answer_N_link_url and answer_N_link_title for
    the template, and a Result block's link is pointed at its collection too. The setting is a collection's id,
    handle or name (see _CollectionFinder); a path (/collections/x) or a web address that is not one of the store's
    collections is kept as it is, and anything else links to its slug.
    """
    finder = None
    for block in blocks:
        settings = block["settings"]
        if block["type"] == "result":
            value = str(settings.get("link") or "").strip()
            if value:
                finder = finder or _CollectionFinder(store)
                found = finder.find(value)
                if found:
                    settings["link"] = collection_url("", found)  # store-relative: the `link` filter adds the store path
            continue
        if block["type"] != "question":
            continue
        for n in range(1, 5):
            value = str(settings.get(f"answer_{n}_link") or "").strip()
            url = title = ""
            if value:
                finder = finder or _CollectionFinder(store)
                found = finder.find(value)
                if found:
                    url, title = collection_url(base_url, found), found.name
                elif value.startswith(("http://", "https://")):
                    url = value
                elif value.startswith("/") and not value.startswith("//"):
                    url = base_url + value
                else:
                    url = f"{base_url}/collections/{slugify(value)}"
            settings[f"answer_{n}_link_url"] = url
            settings[f"answer_{n}_link_title"] = title

