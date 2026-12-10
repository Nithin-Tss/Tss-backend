import json
import logging

from decimal import Decimal

from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from rest_framework import status
from rest_framework.exceptions import ValidationError

from urllib.parse import quote

from apps.commerce import services as commerce_services, tax as tax_rules
from apps.customers.models import Customer
from apps.gift_cards import services as gift_card_services
from apps.orders import services as orders_services
from apps.orders.models import Order
from apps.payments import services as payment_services
from apps.tenancy.models import Store

from .. import cart as cart_data, privacy
from ..rendering import render_page, shop_url
from .storefront_auth import _storefront_response, get_storefront_customer
from .storefront_cart import _CodeApplyThrottle, _first_message, _json_body, _new_gift_card_code, _with_cart_cors

logger = logging.getLogger(__name__)


def _record_checkout_consent(store, request, email, data):
    """Marketing boxes ticked at checkout. Only channels the store asks about count; failures never block the order."""
    def ticked(key, mode):
        value = data.get(key)
        return mode != "hidden" and value in (True, "true", "on", "1", 1)
    wants_email = ticked("email_marketing", store.checkout_email_marketing)
    wants_sms = ticked("sms_marketing", store.checkout_sms_marketing)
    if not (wants_email or wants_sms):
        return
    try:
        customer = Customer.objects.filter(store=store, email__iexact=email).first()
        privacy.record_consent(store, customer, request, email=wants_email, sms=wants_sms)
    except Exception:
        logger.exception("Could not record marketing consent for store %s", store.pk)


def _checkout_pricing_payload(checkout):
    shipping_info = commerce_services.checkout_shipping_summary(checkout)
    return {
        "success": True,
        "discount_amount": str(checkout.discount_amount),
        "shipping_amount": str(checkout.shipping_amount),
        "tax_amount": str(checkout.tax_amount),
        "subtotal": str(checkout.subtotal),
        "total_amount": str(checkout.total_amount),
        "gift_card_amount": str(checkout.gift_card_amount),
        "amount_due": str(commerce_services.amount_due(checkout)),
        "gift_cards": commerce_services.gift_card_lines(checkout),
        "gift_card_last4": commerce_services.gift_card_last4(checkout),
        "discount_code": (checkout.metadata or {}).get("discount_code", ""),
        **shipping_info,
    }


def _checkout_shipping_address_from_data(data, cart):
    if not any(key in data for key in ("country", "state", "province", "postal_code", "city", "address1", "address_line_1")):
        return None
    open_checkout = cart.checkouts.filter(status=commerce_services.CHECKOUT_OPEN, is_deleted=False).first()
    existing = dict(open_checkout.shipping_address or {}) if open_checkout and isinstance(open_checkout.shipping_address, dict) else {}
    if "country" in data:
        existing["country"] = tax_rules.canonical_country_name(data.get("country") or "")
    if "state" in data or "province" in data:
        state_val = (data.get("state") if "state" in data else data.get("province") or "").strip()
        existing["state"] = state_val
        existing["province"] = state_val
    if "postal_code" in data:
        existing["postal_code"] = (data.get("postal_code") or "").strip()
    if "city" in data:
        existing["city"] = (data.get("city") or "").strip()
    return existing


@xframe_options_exempt
@csrf_exempt
@_with_cart_cors
def storefront_checkout(request, store_slug):
    store = get_object_or_404(Store, store_slug=store_slug)
    customer, _ = get_storefront_customer(store, request)
    cart_session, cart_new = cart_data.session_for_page(store, request, customer=customer)
    if cart_new:
        request._cart_session = (cart_session, True)

    # Settings > Checkout: shoppers must sign in first
    if store.checkout_require_login and request.method in ("GET", "POST") and customer is None:
        if request.method == "GET":
            return HttpResponseRedirect(f"{shop_url(store)}/account/login?return_to={quote('/checkout')}")
        return JsonResponse({"error": "Sign in to your account to check out."}, status=403)

    if request.method == "POST":
        is_json = "application/json" in request.headers.get("Accept", "") or request.content_type == "application/json"
        data = _json_body(request) if request.content_type == "application/json" else request.POST
        post_session = cart_data.clean_id(data.get("cart_session") or data.get("cart") or request.headers.get("X-Cart-Session") or "")
        if post_session:
            cart_session = post_session
        action = data.get("action", "place_order")
        cart = cart_data.open_cart(store, cart_session)

        if action == "calculate_shipping":
            if cart is None or not cart.items.filter(is_deleted=False).exists():
                return JsonResponse({"error": "Your cart is empty."}, status=400)
            try:
                shipping_addr = _checkout_shipping_address_from_data(data, cart)
                rate_id = data.get("shipping_rate_id")
                kwargs = {}
                if shipping_addr is not None:
                    kwargs["shipping_address"] = shipping_addr
                if rate_id is not None:
                    kwargs["shipping_rate_id"] = rate_id
                checkout = commerce_services.start_checkout(cart, **kwargs)
                return JsonResponse(_checkout_pricing_payload(checkout))
            except Exception as e:
                msg = _first_message(getattr(e, "detail", str(e)))
                return JsonResponse({"error": msg}, status=400)

        if action == "apply_discount":
            if not _CodeApplyThrottle().allow_request(request, None):
                return JsonResponse({"error": "Too many attempts. Please wait a moment and try again."}, status=429)
            if cart is None or not cart.items.filter(is_deleted=False).exists():
                return JsonResponse({"error": "Your cart is empty."}, status=400)
            # "code" is the single "Discount code or gift card" field: the server works out which
            # kind it is. discount_code/gift_card_code (each optional) are also accepted directly,
            # so a Remove button can clear just one of the two without touching the other.
            combined_code = data.get("code")
            discount_code = data.get("discount_code")
            gift_card_code = data.get("gift_card_code")
            remove_gift_card = (data.get("remove_gift_card") or "").strip()
            if combined_code is not None and not combined_code.strip() and discount_code is None \
                    and gift_card_code is None and not remove_gift_card:
                return JsonResponse({"error": "Enter a gift card or discount code."}, status=400)
            try:
                with gift_card_services.code_attempts(store, _CodeApplyThrottle().get_ident(request)):
                    kwargs = {}
                    if combined_code is not None and combined_code.strip():
                        kind = commerce_services.resolve_checkout_code(store, combined_code.strip())
                        kwargs["discount_code" if kind == "discount" else "gift_card_code"] = combined_code.strip()
                    if discount_code is not None:
                        kwargs["discount_code"] = discount_code.strip()
                    if gift_card_code is not None:
                        kwargs["gift_card_code"] = gift_card_code.strip()
                    if remove_gift_card:
                        kwargs["remove_gift_card"] = remove_gift_card
                    shipping_addr = _checkout_shipping_address_from_data(data, cart)
                    if shipping_addr is not None:
                        kwargs["shipping_address"] = shipping_addr
                    if data.get("shipping_rate_id") is not None:
                        kwargs["shipping_rate_id"] = data.get("shipping_rate_id")
                    checkout = commerce_services.start_checkout(cart, **kwargs)
                return JsonResponse(_checkout_pricing_payload(checkout))
            except Exception as e:
                msg = _first_message(getattr(e, "detail", str(e)))
                return JsonResponse({"error": msg}, status=400)

        if action == "save_contact":
            # Background autosave as the shopper types their email (BUG-047): saves it on the
            # checkout right away, so an abandoned-checkout record has it even when the shopper
            # never reaches "Place order". Reuses start_checkout/email exactly as placing an order
            # does - no new field, no new endpoint.
            if cart is None or not cart.items.filter(is_deleted=False).exists():
                return JsonResponse({"error": "Your cart is empty."}, status=400)
            try:
                commerce_services.start_checkout(cart, email=(data.get("email") or "").strip().lower())
            except Exception as e:
                msg = _first_message(getattr(e, "detail", str(e)))
                return JsonResponse({"error": msg}, status=400)
            return JsonResponse({"success": True})

        # Place order
        if cart is None or not cart.items.filter(is_deleted=False).exists():
            if is_json:
                return JsonResponse({"error": "Your cart is empty."}, status=400)
            html = render_page(store, "checkout", request=request, cart_id=cart_session, auth_error="Your cart is empty.")
            return _storefront_response(html, status=400, request=request, store=store)

        email = (data.get("email") or "").strip().lower()
        first_name = (data.get("first_name") or "").strip()
        last_name = (data.get("last_name") or "").strip()
        address1 = (data.get("address1") or data.get("address_line_1") or "").strip()
        address2 = (data.get("address2") or data.get("address_line_2") or "").strip()
        city = (data.get("city") or "").strip()
        state = (data.get("state") or "").strip()
        postal_code = (data.get("postal_code") or "").strip()
        has_country = "country" in data
        raw_country = (data.get("country") or "").strip()
        country = tax_rules.canonical_country_name(raw_country) if has_country else "India"
        phone = (data.get("phone") or "").strip()
        payment_method = (data.get("payment_method") or "cod").strip().lower()
        if payment_method in ("cash_on_delivery", "cash-on-delivery", "cash on delivery"):
            payment_method = "cod"
        discount_code = (data.get("discount_code") or "").strip()
        gift_card_code = (data.get("gift_card_code") or "").strip()
        notes = (data.get("notes") or data.get("order_notes") or "").strip()

        error_field = ""
        try:
            email = commerce_services.clean_email(email)
            error = None
        except ValidationError as e:
            error, error_field = _first_message(e.detail), "email"
        if error:
            pass
        elif not last_name or (store.checkout_full_name != "last_only" and not first_name):
            error = "Last name is required." if store.checkout_full_name == "last_only" else "First and last name are required."
        elif not address1 or not city or not postal_code:
            error = "Delivery address, city and postal code are required."
        elif has_country and not country:
            error, error_field = "Select a country / region.", "country"
        elif store.checkout_company == "required" and not (data.get("company") or "").strip():
            error = "Company name is required."
        elif store.checkout_address2 == "required" and not address2:
            error = "Apartment, suite or unit is required."
        elif store.checkout_phone == "required" and not phone:
            error = "Phone number is required."
        else:
            error = None

        if error:
            if is_json:
                return JsonResponse({"error": error, "field": error_field}, status=400)
            html = render_page(store, "checkout", request=request, cart_id=cart_session, auth_error=error)
            return _storefront_response(html, status=400, request=request, store=store)

        try:
            shipping_address = {
                "first_name": first_name,
                "last_name": last_name,
                "company": (data.get("company") or "").strip() if store.checkout_company != "hidden" else "",
                "address1": address1,
                "address2": address2 if store.checkout_address2 != "hidden" else "",
                "city": city,
                "province": state,
                "state": state,
                "postal_code": postal_code,
                "country": country,
                "phone": phone if store.checkout_phone != "hidden" else "",
            }
            new_gift_card_code = _new_gift_card_code(store, cart, gift_card_code)
            # The wrong-code rate limit only applies when a code is actually being tried
            from contextlib import nullcontext
            attempts = (
                gift_card_services.code_attempts(store, _CodeApplyThrottle().get_ident(request))
                if (discount_code or new_gift_card_code) else nullcontext()
            )
            with attempts:
                checkout = commerce_services.start_checkout(
                    cart,
                    email=email,
                    shipping_address=shipping_address,
                    billing_address=shipping_address,
                    discount_code=discount_code,
                    # Cards already applied stay applied; a code older theme copies resend is not added twice
                    gift_card_code=new_gift_card_code,
                    shipping_rate_id=data.get("shipping_rate_id"),
                )
            shipping_info = commerce_services.checkout_shipping_summary(checkout)
            if not shipping_info["shipping_available"]:
                msg = shipping_info["shipping_message"]
                if is_json:
                    return JsonResponse({"error": msg, "field": "country"}, status=400)
                html = render_page(store, "checkout", request=request, cart_id=cart_session, auth_error=msg)
                return _storefront_response(html, status=400, request=request, store=store)
            if notes:
                metadata = dict(checkout.metadata or {})
                metadata["notes"] = notes
                checkout.metadata = metadata
                checkout.save(update_fields=["metadata"])

            # A gift card that covers the whole total needs no other payment method
            if checkout.gift_card_amount > 0 and commerce_services.amount_due(checkout) <= 0:
                payment_method = "gift_card"

            order = commerce_services.place_order(checkout, payment_method=payment_method)
            _record_checkout_consent(store, request, email, data)
            if is_json:
                return JsonResponse({
                    "success": True,
                    "order_id": str(order.pk),
                    "order_number": getattr(order, "order_number", str(order.pk)[:8]),
                    "total": str(order.total),
                    "email": email,
                })
            return HttpResponseRedirect(f"{shop_url(store)}/checkout/order/{order.pk}/")
        except Exception as e:
            msg = _first_message(getattr(e, "detail", str(e)))
            err_field = "email" if "email address" in msg else ("country" if "shipping rates" in msg.lower() else "")
            if is_json:
                return JsonResponse({"error": msg, "field": err_field}, status=400)
            html = render_page(store, "checkout", request=request, cart_id=cart_session, auth_error=msg)
            return _storefront_response(html, status=400, request=request, store=store)

    if request.method == "GET" and cart_data.item_count(store, cart_session):
        orders_services.mark_cart_event(store, cart_session, reached_checkout=True)
    html = render_page(store, "checkout", request=request, cart_id=cart_session)
    return _storefront_response(html, status=200, request=request, store=store)


@xframe_options_exempt
def storefront_checkout_order(request, store_slug, order_id):
    store = get_object_or_404(Store, store_slug=store_slug)
    order = get_object_or_404(Order.objects.prefetch_related("payments__transactions"), store=store, pk=order_id)
    from apps.commerce.models import Checkout
    checkout = Checkout.objects.filter(store=store, metadata__order_id=str(order.pk)).first()
    shipping_addr = dict(checkout.shipping_address or {}) if checkout and checkout.shipping_address else {}
    cust = order.customer
    if cust:
        shipping_addr.setdefault("first_name", cust.first_name or "")
        shipping_addr.setdefault("last_name", cust.last_name or "")
        shipping_addr.setdefault("phone", getattr(cust, "phone_number", ""))
    order_items = [
        {"title": item.product.title, "quantity": item.quantity, "unit_price": str(item.unit_price), "total": str(item.total)}
        for item in order.items.select_related("product").all()
    ]
    active_payments = [p for p in order.payments.all() if not p.is_deleted]
    gift_card_payments = sorted(
        (p for p in active_payments if p.provider == "gift_card"),
        key=lambda p: p.created_at,
    )
    payment_method = (checkout.metadata or {}).get("payment_method") if checkout and checkout.metadata else None
    if not payment_method:
        non_gc_payments = [p for p in active_payments if p.provider != "gift_card"]
        if non_gc_payments:
            payment_method = non_gc_payments[-1].provider
        elif gift_card_payments:
            payment_method = "gift_card"
        else:
            payment_method = "cod"
    payment_status = payment_services.order_payment_status(order)
    total_paid = max(payment_services.paid_total(order), Decimal("0.00")).quantize(Decimal("0.01"))
    amount_due = max(order.total - total_paid, Decimal("0.00")).quantize(Decimal("0.01"))
    gift_card_total = sum((p.amount for p in gift_card_payments), Decimal("0.00"))
    paid_excl_gift_cards = max(total_paid - gift_card_total, Decimal("0.00")).quantize(Decimal("0.01"))
    order_data = {
        "id": str(order.pk),
        "order_number": getattr(order, "order_number", str(order.pk)[:8]),
        "email": cust.email if cust else getattr(order, "customer_email", ""),
        "total": str(order.total),
        "shipping_address": shipping_addr,
        "payment_method": payment_method,
        "payment_status": payment_status,
        "payment_status_label": payment_status.replace("_", " ").capitalize(),
        "is_paid": payment_status == "paid",
        "total_paid": str(total_paid),
        "amount_due": str(amount_due),
        "paid_amount": str(paid_excl_gift_cards),
        "items": order_items,
        "gift_card_amount": str(gift_card_total),
        "gift_card_last4": commerce_services.gift_card_last4(checkout) if checkout else None,
        "gift_cards": [
            {"last4": card.code_last4, "amount": str(p.amount)}
            for p in gift_card_payments
            for card in [gift_card_services.card_for_payment(p)] if card is not None
        ],
    }
    html = render_page(
        store,
        "checkout",
        request=request,
        order_completed=True,
        order=order_data,
    )
    return _storefront_response(html, status=200, request=request, store=store)


