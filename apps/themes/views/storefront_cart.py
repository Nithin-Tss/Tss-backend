import json
import re
import time
import uuid
from functools import wraps
from urllib.parse import urlsplit

from django.core.exceptions import DisallowedHost, ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import IntegrityError
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from liquid.exceptions import LiquidError

from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.throttling import SimpleRateThrottle

from apps.catalog.models import Product, ProductVariant
from apps.catalog.services import published_products
from apps.commerce import services as commerce_services
from apps.core.origin import _origin_allowed
from apps.currency import storefront as fx_storefront
from apps.customers.models import Customer
from apps.gift_cards import services as gift_card_services
from apps.orders import services as orders_services
from apps.platform_admin import flags as feature_flags
from apps.tenancy.models import Store

from .. import cart as cart_data, privacy
from ..rendering import render_cart_html, render_page, shop_url
from ..services import get_store_theme
from .storefront_pages import _storefront

# The storefront page runs in a sandbox (no cookies, no same-origin), so its script reaches these endpoints
# as a foreign origin: they answer CORS themselves. Nothing here trusts the caller beyond the cart id it was
# given, which is random: a request for another shopper's cart cannot be made without knowing that id.
CART_API_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "X-Cart-Session, Content-Type, Accept",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Max-Age": "600",
    "Cache-Control": "no-store",
}
CART_MAX_AT_ONCE = 99


def _first_message(detail):
    if isinstance(detail, dict):
        return _first_message(next(iter(detail.values()), "Something went wrong."))
    if isinstance(detail, (list, tuple)):
        return _first_message(detail[0]) if detail else "Something went wrong."
    return str(detail)


def _cart_api(view):
    """JSON endpoints of one store's cart: view(request, store, cart_id) -> JsonResponse; ValidationError -> 400."""

    @csrf_exempt
    @wraps(view)
    def wrapper(request, store_slug):
        if request.method == "OPTIONS":
            response = HttpResponse(status=204)
        elif request.method not in ("GET", "POST"):
            response = JsonResponse({"error": "Method not allowed."}, status=405)
        else:
            store = Store.objects.filter(store_slug=store_slug, status="active").first()
            if store is None:
                response = JsonResponse({"error": "Store not found."}, status=404)
            else:
                cart_id = cart_data.clean_id(request.headers.get("X-Cart-Session", ""))
                try:
                    response = view(request, store, cart_id)
                except ValidationError as error:
                    response = JsonResponse({"error": _first_message(error.detail)}, status=400)
                except LiquidError as error:
                    response = JsonResponse({"error": f"Theme error: {error}"}, status=500)
        for name, value in CART_API_HEADERS.items():
            response[name] = value
        return response

    return wrapper


def _json_body(request):
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        raise ValidationError("That request could not be read.")
    if not isinstance(body, dict):
        raise ValidationError("That request could not be read.")
    return body


class _TrackThrottle(SimpleRateThrottle):
    """The storefront's rate ("storefront" in REST_FRAMEWORK), counted per client address apart from the cart API's."""
    scope = "storefront"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": "track-" + self.get_ident(request)}


def _new_gift_card_code(store, cart, code):
    """The gift card code to apply at place-order time, or None when it (or no code) is already on the checkout."""
    from apps.commerce.models import Checkout

    if not code:
        return None
    card = gift_card_services.get_by_code(store, code)
    checkout = Checkout.objects.filter(cart=cart, status=commerce_services.CHECKOUT_OPEN, is_deleted=False).first()
    if card is not None and checkout is not None and str(card.pk) in commerce_services._applied_card_ids(checkout):
        return None
    return code


class _CodeApplyThrottle(SimpleRateThrottle):
    """Guards against brute-forcing discount/gift card codes: the stricter "storefront_checkout" rate, per client."""
    scope = "storefront_checkout"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": "apply-code-" + self.get_ident(request)}


TRACK_MAX_BODY = 4096


def _track_origin_ok(request):
    """The beacon comes from the sandboxed storefront page (Origin: null), or the store's own site; nobody else."""
    origin = request.headers.get("Origin")
    return not origin or origin == "null" or _origin_allowed(request)


@csrf_exempt
def storefront_track(request, store_slug):
    """
    POST /api/v1/storefront/<store_slug>/track/: one page load of the storefront (or, with {"type": "social_click", "url": ...},
    one click on a social link), sent by the layout's script with navigator.sendBeacon. Always answers 204 and nothing else, whatever the body: bots, editor previews
    and bad payloads are dropped quietly. See apps.orders.orders_services.
    """
    if request.method == "OPTIONS":
        response = HttpResponse(status=204)
    elif request.method != "POST":
        response = HttpResponse(status=405)
    elif not _track_origin_ok(request):
        response = HttpResponse(status=403)
    elif not _TrackThrottle().allow_request(request, None):
        response = HttpResponse(status=429)
    else:
        response = HttpResponse(status=204)
        response["X-Visit-Tracking"] = "ignored"  # visible in the browser's network tab: counted or not
        user_agent = request.headers.get("User-Agent", "")
        too_big = int(request.META.get("CONTENT_LENGTH") or 0) > TRACK_MAX_BODY
        if not orders_services.is_bot(user_agent) and not too_big:
            store = Store.objects.filter(store_slug=store_slug, status="active").first()
            try:
                body = json.loads(request.body.decode("utf-8")) if store else None
            except (ValueError, UnicodeDecodeError):
                body = None
            if store is not None and isinstance(body, dict):
                try:
                    host = request.get_host()
                except DisallowedHost:
                    host = ""
                if body.get("type") == "social_click":
                    counted = orders_services.record_social_click(
                        store, url=body.get("url"), user_agent=user_agent, own_host=host) or None
                else:
                    counted = orders_services.record_pageview(
                        store,
                        visitor_id=body.get("visitor_id"), path=body.get("path"), referrer=body.get("referrer"),
                        utm_source=body.get("utm_source"), utm_medium=body.get("utm_medium"),
                        utm_campaign=body.get("utm_campaign"),
                        cart_session=cart_data.clean_id(str(body.get("cart_session") or "")),
                        user_agent=user_agent, country=request.META.get("HTTP_CF_IPCOUNTRY", ""), own_host=host,
                    )
                if counted is not None:
                    response["X-Visit-Tracking"] = "counted"
    for name, value in CART_API_HEADERS.items():
        response[name] = value
    return response


def _uuid_of(value, message):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError(message)


def _whole(value, message, minimum):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValidationError(message)
    return value


def _cart_reply(store, cart):
    """The count, the total and the cart's lines as HTML: what the page's script puts back on the page."""
    data = cart_data.view_data(cart, shop_url(store))
    opts = cart_data.options(get_store_theme(store))
    with fx_storefront.for_cart(store, cart):  # the drawer shows the currency this cart's shopper picked
        return JsonResponse({"count": data["count"], "subtotal": data["subtotal"], "html": render_cart_html(store, data, opts)})


@_cart_api
def storefront_cart_fragment(request, store, cart_id):
    if request.method != "GET":
        raise ValidationError("Use GET.")
    return _cart_reply(store, cart_data.open_cart(store, cart_id))


@_cart_api
def storefront_cart_add(request, store, cart_id):
    if request.method != "POST":
        raise ValidationError("Use POST.")
    if not cart_id:
        raise ValidationError("Your cart is not available. Reload the page and try again.")
    body = _json_body(request)
    quantity = _whole(body.get("quantity", 1), "Choose a quantity of 1 or more.", 1)
    if quantity > CART_MAX_AT_ONCE:
        raise ValidationError(f"You can add up to {CART_MAX_AT_ONCE} at a time.")
    product = Product.objects.filter(pk=_uuid_of(body.get("product"), "This product isn't available."), store=store).first()
    if product is None:
        raise ValidationError("This product isn't available.")
    variant = None
    if body.get("variant"):
        variant = ProductVariant.objects.filter(pk=_uuid_of(body["variant"], "Choose an option."), product=product).first()
        if variant is None:
            raise ValidationError("Choose an option.")
    metadata = body.get("metadata")
    metadata = metadata if isinstance(metadata, dict) and metadata else None
    if metadata and metadata.get("recipient_email"):
        metadata["recipient_email"] = commerce_services.clean_email(metadata["recipient_email"])
    cart = commerce_services.get_or_create_cart(store, session_id=cart_id)
    commerce_services.add_item(cart, product, quantity, variant, metadata=metadata)  # published, in stock, price from the variant
    orders_services.mark_cart_event(store, cart_id, added_to_cart=True)
    return _cart_reply(store, cart)


@_cart_api
def storefront_newsletter(request, store, cart_id):
    """The "Newsletter" section's form: subscribes an email address to the store's marketing emails."""
    if request.method != "POST":
        raise ValidationError("Use POST.")
    body = _json_body(request)
    email = str(body.get("email") or "").strip().lower()
    if not email or len(email) > 320 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValidationError("Enter a valid email address.")
    try:
        validate_email(email)
    except DjangoValidationError:
        raise ValidationError("Enter a valid email address.")
    customer = Customer.objects.filter(store=store, email__iexact=email).first()
    if customer is None:
        try:
            customer = Customer.objects.create(store=store, email=email, email_subscription_status="not_subscribed")
        except IntegrityError:
            customer = Customer.objects.filter(store=store, email__iexact=email).first()
    if customer is not None and customer.email_subscription_status != "subscribed":
        privacy.record_consent(store, customer, request, email=True)
    return JsonResponse({"ok": True, "confirm": bool(store.double_opt_in_email)})


@_cart_api
def storefront_cart_change(request, store, cart_id):
    if request.method != "POST":
        raise ValidationError("Use POST.")
    body = _json_body(request)
    quantity = _whole(body.get("quantity"), "Choose a quantity of 0 or more.", 0)
    if quantity > CART_MAX_AT_ONCE:
        raise ValidationError(f"You can have up to {CART_MAX_AT_ONCE} of one product.")
    cart = cart_data.open_cart(store, cart_id)
    line = _uuid_of(body.get("line"), "That item isn't in your cart.")
    if cart is None or not cart.items.filter(pk=line, is_deleted=False).exists():
        # Already gone (removed in another tab, or the cart was emptied): removing it again is not an error, and
        # the reply refreshes the page's stale lines
        if quantity == 0:
            return _cart_reply(store, cart)
        raise ValidationError("That item isn't in your cart. It may have been removed.")
    commerce_services.set_quantity(cart, line, quantity)
    orders_services.mark_cart_event(
        store,
        cart_id,
        added_to_cart=cart.items.filter(is_deleted=False).exists(),
        touch=True,
    )
    return _cart_reply(store, cart)


@_cart_api
def storefront_cart_clear(request, store, cart_id):
    if request.method != "POST":
        raise ValidationError("Use POST.")
    cart = cart_data.open_cart(store, cart_id)
    if cart is not None:
        commerce_services.clear_cart(cart)
    orders_services.mark_cart_event(store, cart_id, touch=True)
    return _cart_reply(store, cart)


@_storefront
def storefront_cart(store, request, params):
    return render_page(store, "index", request=request, cart_page=True)


def _with_cart_cors(view):
    """The checkout page's script runs sandboxed too: answer its preflight and tag every reply, as the cart API does."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        response = HttpResponse(status=204) if request.method == "OPTIONS" else view(request, *args, **kwargs)
        for name, value in CART_API_HEADERS.items():
            if name != "Cache-Control":
                response[name] = value
        return response

    return wrapper


@csrf_exempt
@require_POST
def storefront_wishlist_item(request, store_slug):
    """Update the guest wishlist (kept under the shopper's cart id); these changes do not modify protected customer data."""
    store = get_object_or_404(Store, store_slug=store_slug)
    if not feature_flags.is_enabled("wishlist", store):
        raise Http404("Wishlist is not installed for this store.")
    # The storefront page runs in a sandbox: it sends the cart id its heart was given instead of a cookie
    cart_id = cart_data.clean_id(request.POST.get("cart") or request.headers.get("X-Cart-Session", ""))
    ids = cart_data.get_wishlist(store, request, cart_id)

    action = request.POST.get("action")
    try:
        product_id = str(uuid.UUID(request.POST.get("product_id", "")))
    except (ValueError, TypeError, AttributeError):
        return HttpResponse("Invalid product.", status=400)

    if action == "add":
        if not published_products(store).filter(pk=product_id).exists():
            raise Http404("Product not found.")
        if product_id not in ids:
            ids.append(product_id)
    elif action == "remove":
        ids = [value for value in ids if value != product_id]
    else:
        return HttpResponse("Invalid wishlist action.", status=400)

    cart_data.put_wishlist(store, request, cart_id, ids)
    if "application/json" in request.headers.get("Accept", ""):
        # The wishlist script updates the hearts and the header count without reloading the page
        count = published_products(store).filter(pk__in=ids).count()
        reply = JsonResponse({"saved": action == "add", "count": count, "product_id": product_id})
        reply["Access-Control-Allow-Origin"] = "*"  # the sandboxed page is a foreign origin (no cookies are sent)
        reply["Cache-Control"] = "no-store"
        return reply
    destination = request.POST.get("return_to", "")
    parsed = urlsplit(destination)
    store_path = f"{shop_url(store)}/"
    if parsed.scheme or parsed.netloc or not parsed.path.startswith(store_path):
        destination = f"{shop_url(store)}/wishlist/"
    if cart_id and "cart=" not in destination:
        # a page that reloads in the sandbox keeps the shopper's id (no cookie comes back with it)
        destination += ("&" if "?" in destination else "?") + f"cart={cart_id}"
    return HttpResponseRedirect(destination)


