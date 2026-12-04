import json
import logging
import uuid

from decimal import Decimal

from django.http import Http404, HttpResponse, HttpResponsePermanentRedirect, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_GET

from liquid.exceptions import LiquidError
from markupsafe import escape

from rest_framework import status

from apps.catalog.models import Collection, Product
from apps.catalog.services import published_collections, published_products
from apps.currency import storefront as fx_storefront
from apps.customers.models import Customer
from apps.platform_admin import flags as feature_flags
from apps.tenancy.models import Store

from .. import cart as cart_data, privacy
from ..rendering import (
    DEFAULT_CURRENCY_SYMBOL as _DEFAULT_SYMBOL, DEFAULT_SORT, _catalog, _matches_filters, _products,
    _with_category_ids, currency_symbol as _currency_symbol, parse_collection_filters, published_pages,
    published_posts, render_page, shop_url,
)
from ..services import canonical_policy_handle, reset_editing_theme, set_editing_theme
from .admin_bar import _admin_bar_redirect, _admin_visit, _preview_theme_id, _store_redirect, _with_admin_bar
from .storefront_auth import _give_cart_cookie, _restore_customer_cookie, _storefront_response, _with_visit_beacon


def _storefront(render):
    """
    Wraps a public storefront view.

    Theme code is written by store owners, so the page is served
    with a CSP sandbox. It runs as an isolated origin and cannot
    use this site's cookies or API.

    It may be framed for the editor's live preview.
    """

    @xframe_options_exempt
    @require_GET
    def view(request, store_slug, **kwargs):
        store = get_object_or_404(
            Store,
            store_slug=store_slug,
        )

        if "admin_bar" in request.GET or "admin_bar_hide" in request.GET:
            return _admin_bar_redirect(request, store)

        # A visit started from "Open theme" on a draft shows that draft on every page of the visit
        visit = _admin_visit(request, store)
        request._no_track = visit is not None  # staff looking at their own store are not visitors
        draft = _preview_theme_id(store, visit["t"]) if visit and visit.get("t") else None
        editing = set_editing_theme(draft) if draft else None

        try:
            with fx_storefront.for_request(store, request):
                html = render(store, request, request.GET, **kwargs)

            status_code = 200

        except Http404:
            moved = _store_redirect(store, request.path, request.META.get("QUERY_STRING", ""))
            if moved:
                return HttpResponsePermanentRedirect(moved)
            # Drafts and unknown pages: a readable page that the preview frame is allowed to show
            html = (
                "<!doctype html><meta charset='utf-8'><title>Page not found</title>"
                "<div style='font:16px/1.5 system-ui,sans-serif;padding:64px 24px;text-align:center;color:#161C2C'>"
                "<h1 style='font-size:24px'>This page isn't available</h1>"
                "<p>The product or collection is not published, or it no longer exists.</p></div>"
            )

            status_code = 404

        except LiquidError as error:
            html = (
                "<!doctype html>"
                "<meta charset='utf-8'>"
                "<title>Theme error</title>"
                "<pre style='font:14px/1.5 monospace;"
                "padding:24px;color:#b42318'>"
                f"Liquid error: {escape(str(error))}"
                "</pre>"
            )

            status_code = 500

        finally:
            if editing is not None:
                reset_editing_theme(editing)

        if isinstance(html, (HttpResponse, JsonResponse)):
            return html

        # Store members who came from "View store" get the "Back to admin" bar.
        # Never inside a frame (the customizer's live preview).
        if visit is not None and not visit.get("h") and request.headers.get("Sec-Fetch-Dest") != "iframe":
            html = _with_admin_bar(html, store, visit)
        if status_code == 200 and not getattr(request, "_no_track", False):
            html = _with_visit_beacon(html, store, request)
        html = privacy.inject(html, store, request)
        html = fx_storefront.inject(html, store, request)

        response = HttpResponse(
            html,
            status=status_code,
        )

        response["Content-Security-Policy"] = (
            "sandbox allow-scripts allow-forms "
            "allow-popups allow-popups-to-escape-sandbox"
        )

        response["Cache-Control"] = "no-store"
        _restore_customer_cookie(response, request, store)
        fx_storefront.remember(response, request, store)

        # A page with the cart on it gives the shopper's browser their cart id (see cart.py)
        _give_cart_cookie(response, request, store, html)

        return response

    return view


@_storefront
def storefront_home(store, request, params):
    return render_page(
        store,
        "index",
        request=request,
    )


@_storefront
def storefront_not_found(store, request, params, rest=""):
    """Any other address under the store: a redirect for it if the store has one, else the not-found page."""
    raise Http404("Page not found.")


@_storefront
def storefront_gift_card(store, request, params):
    """/gift-card: always resolves to the store's Gift Card product (creating it if needed)."""
    from apps.gift_cards.services import sync_storefront_product

    product = sync_storefront_product(store)
    if product is None:
        raise Http404("This store doesn't sell gift cards yet.")
    return HttpResponseRedirect(f"{shop_url(store)}/products/{product.pk}")


@_storefront
def storefront_gift_card_balance(store, request, params):
    """
    /gift-card/balance?token=...: the secure link a gift card email sends. Rendered directly
    (not through the Liquid theme) since this is a transactional, security-sensitive page, not
    merchandising -- the only way in is a signed token, never a typed-in code.
    """
    from django.utils.html import escape

    from apps.gift_cards.currencies import format_amount
    from apps.gift_cards.storefront_views import _card_from_token

    card = _card_from_token(store, params.get("token", ""))
    store_name = escape(store.store_name)
    if card is None:
        body = "<p>This balance link is invalid or has expired. Check your gift card email for the correct link.</p>"
    else:
        expiry = "Never expires" if not card.expires_at else f"Valid until {card.expires_at.date().isoformat()}"
        if card.status != "active":
            status_line = "<p><strong>This gift card has been deactivated.</strong></p>"
        elif card.expires_at and card.expires_at <= timezone.now():
            status_line = "<p><strong>This gift card has expired.</strong> Contact the store if you need help.</p>"
        else:
            status_line = ""
        body = f"""
          <p class="gc-balance__amount">{escape(format_amount(card.currency_code, card.current_balance))}</p>
          <dl class="gc-balance__details">
            <dt>Gift card</dt><dd>&bull;&bull;&bull;&bull; {escape(card.code_last4 or '')}</dd>
            <dt>Currency</dt><dd>{escape(card.currency_code)}</dd>
            <dt>Expiry</dt><dd>{escape(expiry)}</dd>
          </dl>
          {status_line}
          <p>To use this gift card, enter its code in the "Discount code or gift card" field at checkout.</p>
        """
    html = f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Gift card balance -- {store_name}</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: #F3F1EC; color: #14130F; margin: 0; padding: 32px 16px; }}
  .gc-balance {{ max-width: 420px; margin: 0 auto; background: #fff; border-radius: 16px; padding: 28px 24px; box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
  .gc-balance h1 {{ font-size: 16px; font-weight: 600; color: #78746A; margin: 0 0 4px; }}
  .gc-balance__amount {{ font-size: 36px; font-weight: 700; margin: 0 0 16px; }}
  .gc-balance__details {{ display: grid; grid-template-columns: auto 1fr; gap: 6px 12px; font-size: 14px; margin: 0 0 16px; }}
  .gc-balance__details dt {{ color: #78746A; }}
  .gc-balance__details dd {{ margin: 0; font-weight: 600; }}
</style></head>
<body><div class="gc-balance"><h1>{store_name} gift card</h1>{body}</div></body></html>"""
    return _storefront_response(html, status=200 if card else 404, request=request, store=store)


@_storefront
def storefront_product(
    store,
    request,
    params,
    product_id,
):
    # Same rule as the product lists: Active and on the Online Store
    product = published_products(store).filter(pk=product_id).first()

    if product is None:
        raise Http404(
            "Product not found."
        )

    return render_page(
        store,
        "product",
        product=product,
        request=request,
    )


def _listing(params):
    """?sort=title-asc|title-desc|price-asc|price-desc|newest&page=N, plus the filters (see parse_collection_filters)"""
    try:
        page_number = int(params.get("page", 1))
    except ValueError:
        page_number = 1
    return {
        "sort": params.get("sort", DEFAULT_SORT),
        "page_number": page_number,
        "filters": parse_collection_filters(params),
    }


@_storefront
def storefront_collection(
    store,
    request,
    params,
    collection_id=None,
    handle=None,
):
    if collection_id is None and handle is None:
        return render_page(
            store,
            "collection",
            collection={
                "name": "All products",
                "obj": None,
            },
            request=request,
            **_listing(params),
        )


    # Draft collections, and ones off the Online Store, are not found
    lookup = {"pk": collection_id} if collection_id is not None else {"handle": handle}
    collection = published_collections(store).filter(**lookup).first()
    if collection is None and handle == "promotions":
        collection = Collection(
            store=store,
            name="Promotions",
            handle="promotions",
            description="Welcome! Promotional products and special offers will appear here soon.",
        )
    elif collection is None:
        raise Http404("Collection not found.")

    return render_page(
        store,
        "collection",
        collection={
            "name": collection.name,
            "obj": collection,
        },
        request=request,
        **_listing(params),
    )


@_storefront
def storefront_search(store, request, params):
    """Storefront search: renders the collection template with products matching ?q=... (or JSON if requested)."""
    if request.headers.get("Accept") == "application/json" or params.get("format") == "json":
        all_products = _products(store, shop_url(store))
        filters = _with_category_ids(store, parse_collection_filters(params))
        matched = [p for p in all_products if _matches_filters(p, filters)]
        symbol = _currency_symbol(store, _DEFAULT_SYMBOL)
        display = fx_storefront.current()
        results_list = [
            {
                "id": str(p["id"]),
                "title": p["title"],
                "url": p["url"],
                "price": p["price"],
                "price_display": (display.format_major(p["price"]) if display is not None else f"{symbol}{Decimal(str(p['price'])):,.2f}") if p["price"] is not None else "",
                "featured_image": p["featured_image"],
                "vendor": p["vendor"],
                "available": not p["is_sold_out"],
            }
            for p in matched[:20]
        ]
        response = JsonResponse({
            "query": filters.get("q", ""),
            "q": filters.get("q", ""),
            "total": len(matched),
            "results": results_list,
            "products": results_list,
        })
        # The storefront runs in a sandbox with no origin, so the suggestion box's fetch is cross-origin
        response["Access-Control-Allow-Origin"] = "*"
        response["Cache-Control"] = "no-store"
        return response
    return render_page(
        store,
        "collection",
        collection={
            "name": f"Search results for \u201c{params.get('q')}\u201d" if params.get("q") else "All products",
            "obj": None,
        },
        request=request,
        **_listing(params),
    )


BLOG_FILTERS = ("category", "tagged", "author")


@_storefront
def storefront_blog(store, request, params, kind=None, handle=None):
    """/blog, and /blog/category|tagged|author/<handle>: the published posts, newest first."""
    try:
        page_number = int(params.get("page", 1))
    except ValueError:
        page_number = 1
    blog_filter = None
    if kind is not None:
        if kind not in BLOG_FILTERS:
            raise Http404("Page not found.")
        blog_filter = {"kind": kind, "handle": handle}
    return render_page(store, "blog", blog_filter=blog_filter, page_number=page_number, request=request)


@_storefront
def storefront_article(store, request, params, handle):
    """/blog/<handle>: one published post; drafts and unknown handles are not found."""
    if not published_posts(store).filter(handle=handle).exists():
        raise Http404("Post not found.")
    return render_page(store, "article", article=handle, request=request)


@_storefront
def storefront_wishlist(store, request, params):
    del params
    if not feature_flags.is_enabled("wishlist", store):
        raise Http404("Wishlist is not installed for this store.")
    # The shopper's cart id (cookie, or the link's ?cart=): the sandboxed page cannot send its session cookie
    cart_session, cart_new = cart_data.session_for_page(store, request)
    if cart_new:
        request._cart_session = (cart_session, True)
    ids = cart_data.get_wishlist(store, request, cart_session)
    valid_ids = []
    for value in ids:
        try:
            normalized = str(uuid.UUID(str(value)))
        except (ValueError, TypeError, AttributeError):
            continue
        if normalized not in valid_ids:
            valid_ids.append(normalized)
    if valid_ids != ids:
        cart_data.put_wishlist(store, request, cart_session, valid_ids)

    products = _catalog(store).filter(pk__in=valid_ids)
    ordered_products = {str(product.pk): product for product in products}
    visible_ids = [product_id for product_id in valid_ids if product_id in ordered_products]  # saved ones stay saved
    return render_page(
        store,
        "index",
        request=request,
        cart_id=cart_session,
        wishlist_page_ids=visible_ids,
        wishlist_products=ordered_products,
    )


@_storefront
def storefront_page(store, request, params, handle):
    """/pages/<handle>: one visible page; hidden ones and unknown handles are not found."""
    # Settings > Policies owns its addresses: another spelling of one (terms-of-services, terms, ...) goes to
    # the policy's stable address, and an old Page with such a handle never hides the policy text.
    policy_handle = canonical_policy_handle(handle)
    if policy_handle:
        policy_page = published_pages(store).filter(handle=policy_handle).first()
        if policy_page is not None:
            if handle != policy_handle:
                destination = f"{shop_url(store)}/pages/{policy_handle}"
                if request.META.get("QUERY_STRING"):
                    destination += "?" + request.META["QUERY_STRING"]
                return HttpResponsePermanentRedirect(destination)
            handle = policy_handle
    page = published_pages(store).filter(handle=handle).first()
    if page is None:
        raise Http404("Page not found.")
    # The page template the page uses (page.contact); render_page falls back to Page if its file is gone
    return render_page(store, page.template or "page", page_handle=handle, request=request)


# ---------------- Customer Storefront Authentication & Account ----------------


