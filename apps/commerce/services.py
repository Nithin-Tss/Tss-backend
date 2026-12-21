"""
Carts and checkouts. A shopper fills a cart, then starts a checkout, which
freezes the cart's lines and prices. Turning a checkout into an order is the
orders app's job (orders.services.create_order).
"""
import re
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction
from django.dispatch import Signal
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.catalog.services import published_products
from apps.discounts import services as discounts
from apps.discounts.models import Discount, DiscountCode, OrderDiscount
from apps.customers.models import Customer
from apps.inventory.services import (
    convert_reservations,
    release_reservations,
    sellable,
    sellable_for,
    sells_without_stock,
)
from apps.currency import services as fx
from apps.orders import services as orders
from apps.orders.models import Order
from apps.payments import services as payments

from . import tax as tax_rules
from .models import Cart, CartItem, Checkout, CheckoutItem

CART_OPEN, CART_CHECKED_OUT, CART_MERGED, CART_EXPIRED = "open", "checked_out", "merged", "expired"
checkout_abandoned = Signal()  # sender=Checkout, checkout=...

CHECKOUT_OPEN, CHECKOUT_COMPLETED, CHECKOUT_ABANDONED = "open", "completed", "abandoned"

ZERO = Decimal("0.00")
PAYMENT_METHODS = ("cod", "gift_card")  # what a shopper may pick at /complete/
ONLINE_METHODS = ("stripe",)  # placed only by the payment provider once money is confirmed
MAX_LINE_QUANTITY = 999  # per cart line: stops absurd orders, even where the store sells past stock


def _money(value):
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def active_items(cart):
    return cart.items.filter(is_deleted=False).select_related("product", "variant")


@transaction.atomic
def refresh_prices(cart):
    """
    Bring open-cart lines up to the catalogue's current prices, so a shopper
    never starts a checkout on a stale price. Returns the lines that changed.
    """
    if cart.status != CART_OPEN:
        return []
    changed = []
    for item in active_items(cart):
        if item.variant is None:
            continue
        current = _money(item.variant.price)
        if current != item.unit_price:
            item.unit_price = current
            item.save(update_fields=["unit_price", "updated_at"])
            changed.append(item)
    return changed


def get_or_create_cart(store, session_id=None, customer=None, currency=None):
    """The shopper's open cart: by customer if signed in, otherwise by session. In the store's currency."""
    if customer is None and not session_id:
        raise ValidationError({"session_id": "A session id or customer is required."})

    carts = Cart.objects.filter(store=store, status=CART_OPEN, is_deleted=False)
    cart = carts.filter(customer=customer).first() if customer else carts.filter(session_id=session_id).first()

    if cart is None:
        cart = Cart.objects.create(
            store=store,
            customer=customer,
            session_id=session_id,
            currency=currency or store.currency,
            status=CART_OPEN,
            is_deleted=False,
        )
    return cart


@transaction.atomic
def merge_carts(source, target):
    """
    Fold `source` (usually a guest cart) into `target` (a customer's cart).
    Same product + variant adds up, capped at available stock; lines that are
    sold out are dropped rather than failing the merge. `source` is closed.
    Returns the target cart.
    """
    if source.pk == target.pk:
        return target
    # Lock in a fixed order so two concurrent merges can't deadlock
    locked = {c.pk: c for c in Cart.objects.select_for_update().filter(pk__in=[source.pk, target.pk]).order_by("pk")}
    source, target = locked[source.pk], locked[target.pk]

    if source.store_id != target.store_id:
        raise ValidationError("Carts belong to different stores.")
    if source.status != CART_OPEN or target.status != CART_OPEN:
        raise ValidationError("Only open carts can be merged.")

    now = timezone.now()
    lines = list(active_items(source))
    # What is still for sale on the store (Active and on the Online Store): the rest is not carried over
    for_sale = set(
        published_products(target.store).prefetch_related(None)
        .filter(pk__in={i.product_id for i in lines}).values_list("pk", flat=True)
    )
    for item in lines:
        # A variant that keeps selling past its stock is not capped by it (only by the per-line limit)
        sells_on = item.variant is not None and sells_without_stock(item.variant)
        in_stock = sellable(item.variant) if item.variant is not None else 0
        existing = CartItem.objects.filter(
            cart=target, product=item.product, variant=item.variant, is_deleted=False
        ).first()

        if item.product_id not in for_sale:
            pass
        elif existing:
            cap = MAX_LINE_QUANTITY if sells_on else max(in_stock, existing.quantity)
            existing.quantity = min(existing.quantity + item.quantity, cap)
            existing.save(update_fields=["quantity", "updated_at"])
        elif sells_on or in_stock > 0:
            item.cart = target
            item.quantity = min(item.quantity, MAX_LINE_QUANTITY if sells_on else in_stock)
            item.save(update_fields=["cart", "quantity", "updated_at"])
            continue
        item.is_deleted, item.deleted_at = True, now
        item.save(update_fields=["is_deleted", "deleted_at", "updated_at"])

    source.status = CART_MERGED
    source.save(update_fields=["status", "updated_at"])
    return target


def claim_session_cart(store, session_id, customer):
    """A shopper signed in: their customer cart absorbs the guest cart from this session."""
    target = get_or_create_cart(store, customer=customer)
    guest = (
        Cart.objects.filter(
            store=store, status=CART_OPEN, is_deleted=False, session_id=session_id, customer__isnull=True
        ).first()
        if session_id
        else None
    )
    if guest:
        target = merge_carts(guest, target)
    if not target.session_id:
        # Ensure the account cart has a storefront session id (reuse guest session_id if free).
        import uuid

        candidate = (
            session_id
            if session_id
            and not Cart.objects.filter(store=store, session_id=session_id, status=CART_OPEN, is_deleted=False)
            .exclude(pk=target.pk)
            .exists()
            else None
        )
        target.session_id = candidate or uuid.uuid4().hex
        target.save(update_fields=["session_id", "updated_at"])
    return target


def _open_cart(cart):
    cart = Cart.objects.select_for_update().get(pk=cart.pk, is_deleted=False)
    if cart.status != CART_OPEN:
        raise ValidationError("This cart is no longer open.")
    return cart


def _open_checkout_id(cart):
    return (
        Checkout.objects.filter(cart=cart, status=CHECKOUT_OPEN, is_deleted=False)
        .values_list("pk", flat=True)
        .first()
    )


def _check_stock(product, variant, quantity, checkout_id=None):
    """
    Tracked stock at 0 is sold out; never sell more than is available. With a checkout id,
    stock held for OTHER checkouts doesn't count as available (this checkout's own hold does).
    A variant that isn't tracked (no inventory rows) or keeps selling is never limited by stock.
    """
    if variant is not None and sells_without_stock(variant):
        return
    in_stock = sellable_for(variant, checkout_id) if variant is not None else 0
    if in_stock <= 0:
        raise ValidationError({"product": f"{product.title} is sold out."})
    if quantity > in_stock:
        raise ValidationError({"quantity": f"Only {in_stock} of {product.title} left."})


def _check_line_limit(product, quantity):
    if quantity > MAX_LINE_QUANTITY:
        raise ValidationError({"quantity": f"You can buy at most {MAX_LINE_QUANTITY} of {product.title} at a time."})


def _check_available(store, product):
    """Same rule as the storefront: Active and on the Online Store."""
    if product.store_id != store.pk or not published_products(store).filter(pk=product.pk).exists():
        raise ValidationError({"product": f"{product.title} isn't available."})


@transaction.atomic
def add_item(cart, product, quantity, variant=None, metadata=None):
    """Add a product to the cart; adding it again raises the quantity."""
    cart = _open_cart(cart)

    if quantity < 1:
        raise ValidationError({"quantity": "Must be at least 1."})
    _check_available(cart.store, product)
    if variant is not None and variant.product_id != product.pk:
        raise ValidationError({"variant": f"Doesn't belong to {product.title}."})
    if variant is None:
        variant = product.variants.order_by("created_at").first()
    if variant is None:
        raise ValidationError({"product": "This product isn't available."})

    # A gift card is bought one at a time: each has its own recipient, so adding it again is a
    # second, separate card rather than raising a shared line's quantity.
    is_gift_card = product.product_type == "gift_card"
    if is_gift_card:
        quantity = 1
        item = None
    else:
        item = CartItem.objects.filter(cart=cart, product=product, variant=variant, is_deleted=False).first()
    wanted = quantity + (item.quantity if item else 0)
    _check_line_limit(product, wanted)
    _check_stock(product, variant, wanted, _open_checkout_id(cart))

    if item:
        item.quantity += quantity
        item.save(update_fields=["quantity", "updated_at"])
    else:
        item = CartItem.objects.create(
            cart=cart,
            product=product,
            variant=variant,
            quantity=quantity,
            unit_price=_money(variant.price if variant else 0),
            metadata=metadata or None,
            is_deleted=False,
        )
    return item


@transaction.atomic
def set_quantity(cart, item_id, quantity):
    """Set a line's quantity; 0 removes it."""
    cart = _open_cart(cart)
    item = cart.items.filter(pk=item_id, is_deleted=False).first()

    if item is None:
        raise ValidationError({"item": "Not in this cart."})
    if quantity < 0:
        raise ValidationError({"quantity": "Must be 0 or more."})

    if quantity == 0:
        item.is_deleted = True
        item.deleted_at = timezone.now()
        item.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
    else:
        # Only asking for more needs stock: a shopper can always lower a line, even if stock fell below it since
        if quantity > item.quantity:
            _check_line_limit(item.product, quantity)
            _check_stock(item.product, item.variant, quantity, _open_checkout_id(cart))
        item.quantity = quantity
        item.save(update_fields=["quantity", "updated_at"])
    return item


@transaction.atomic
def clear_cart(cart):
    cart = _open_cart(cart)
    cart.items.filter(is_deleted=False).update(is_deleted=True, deleted_at=timezone.now())
    return cart


EMAIL_MAX_LENGTH = 254
_EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,}$"
)


def clean_email(value):
    """The shopper's email trimmed and lower-cased; ValidationError({"email": ...}) when missing or not name@domain.tld."""
    value = (value or "").strip().lower() if isinstance(value, str) or value is None else ""
    if not value:
        raise ValidationError({"email": "Enter an email address"})
    if len(value) > EMAIL_MAX_LENGTH or not _EMAIL_PATTERN.match(value):
        raise ValidationError({"email": "Enter a valid email address"})
    return value


def cart_subtotal(cart):
    return sum((i.unit_price * i.quantity for i in active_items(cart)), ZERO)


@transaction.atomic
def start_checkout(cart, email=None, shipping_address=None, billing_address=None, discount_code=None, gift_card_code=None,
                   remove_gift_card=None, shipping_rate_id=None):
    """Freeze the cart's lines into a checkout. Reuses the cart's open checkout."""
    cart = _open_cart(cart)
    refresh_prices(cart)
    items = list(active_items(cart))

    if not items:
        raise ValidationError("The cart is empty.")
    checkout = Checkout.objects.filter(cart=cart, status=CHECKOUT_OPEN, is_deleted=False).first()
    checkout_id = checkout.pk if checkout else None
    # Stock may have run out since the items were added
    for item in items:
        _check_available(cart.store, item.product)
        _check_stock(item.product, item.variant, item.quantity, checkout_id)

    if cart.currency != cart.store.currency:
        cart.currency = cart.store.currency
        cart.save(update_fields=["currency", "updated_at"])

    if checkout is None:
        checkout = Checkout.objects.create(
            store=cart.store,
            cart=cart,
            customer=cart.customer,
            currency=cart.store.currency,
            subtotal=ZERO,
            discount_amount=ZERO,
            tax_amount=ZERO,
            shipping_amount=ZERO,
            total_amount=ZERO,
            status=CHECKOUT_OPEN,
            is_deleted=False,
        )
    else:
        checkout.items.all().delete()
        release_reservations(checkout.pk, keep_variant_ids=[i.variant_id for i in items if i.variant_id])

    subtotal = ZERO
    for item in items:
        line_total = item.unit_price * item.quantity
        CheckoutItem.objects.create(
            checkout=checkout,
            product=item.product,
            variant=item.variant,
            product_name=item.product.title,
            sku=item.variant.sku if item.variant else None,
            quantity=item.quantity,
            unit_price=item.unit_price,
            total_price=line_total,
            metadata=item.metadata,
            is_deleted=False,
        )
        subtotal += line_total

    checkout.subtotal = subtotal
    checkout.total_amount = subtotal
    checkout.abandoned_at = None
    return update_checkout(
        checkout, email=email, shipping_address=shipping_address,
        billing_address=billing_address, discount_code=discount_code, gift_card_code=gift_card_code,
        remove_gift_card=remove_gift_card, shipping_rate_id=shipping_rate_id,
    )


def _discount_line_items(checkout):
    """Cart lines in the shape discounts.amount_for needs (BUY_X_GET_Y only; other types ignore it)."""
    return [
        {"product_id": item.product_id, "quantity": item.quantity, "unit_price": item.unit_price}
        for item in checkout.items.filter(is_deleted=False)
    ]


def _apply_automatic_discount(checkout, metadata):
    """Price the best qualifying automatic (code-less) discount, if any, and remember it in `metadata`.

    Only used when no code is applied, so a code always takes precedence. Returns the Discount or None.
    """
    discount, amount = discounts.automatic_discount_for(
        checkout.store, checkout.subtotal, _discount_line_items(checkout), checkout.customer
    )
    if discount is None:
        return None
    checkout.discount_amount = amount
    metadata["automatic_discount_id"] = str(discount.pk)
    return discount


def _price_discount(checkout, new_code):
    """Keep checkout.discount_amount in step with the subtotal and the applied code.

    Returns the applied Discount (or None), so the caller can act on its type
    (e.g. free shipping) without looking the code up again.
    """
    metadata = dict(checkout.metadata or {})
    code = metadata.get("discount_code") if new_code is None else new_code.strip()
    discount = None

    metadata.pop("automatic_discount_id", None)

    if not code:
        metadata.pop("discount_code", None)
        checkout.discount_amount = ZERO
        discount = _apply_automatic_discount(checkout, metadata)
    elif new_code is None:
        # Subtotal may have changed: re-price, drop the code if it no longer qualifies
        try:
            match = discounts.find_code(checkout.store, code)
            discounts.check_customer_eligibility(match.discount, checkout.customer)
            checkout.discount_amount = discounts.amount_for(
                match.discount, checkout.subtotal, items=_discount_line_items(checkout)
            )
            discount = match.discount
        except ValidationError:
            metadata.pop("discount_code", None)
            checkout.discount_amount = ZERO
            discount = _apply_automatic_discount(checkout, metadata)
    else:
        match = discounts.find_code(checkout.store, code)
        discounts.check_customer_eligibility(match.discount, checkout.customer)
        checkout.discount_amount = discounts.amount_for(
            match.discount, checkout.subtotal, items=_discount_line_items(checkout)
        )
        metadata["discount_code"] = match.code
        discount = match.discount

    checkout.metadata = metadata
    return discount


def _applied_card_ids(checkout):
    """Ids of the gift cards applied to this checkout, in the order the shopper added them."""
    metadata = checkout.metadata or {}
    ids = [str(i) for i in (metadata.get("gift_cards") or [])]
    legacy = metadata.get("gift_card_id")  # checkouts from before several cards were allowed
    if legacy and str(legacy) not in ids:
        ids.append(str(legacy))
    return ids


def _sells_gift_card(checkout):
    return checkout.items.filter(is_deleted=False, product__product_type="gift_card").exists()


def _price_gift_card(checkout, new_code, remove=None):
    """
    Keep checkout.gift_card_amount in step with the applied cards' live balances and the order
    total (set just before this runs). Cards pay in the order they were added, each taking
    min(its balance, what is still due), so several can be applied and a discount code, which is
    already in the total, always comes first. Called on every change to the checkout, so a total
    that moves (shipping, tax, a new discount) re-spreads the cards automatically.

    new_code: a code to add; "" removes every card; None leaves the set alone (just re-prices).
    remove: the id of one applied card to take off.
    """
    from apps.gift_cards import services as gift_cards
    from apps.gift_cards.models import GiftCard

    metadata = dict(checkout.metadata or {})
    ids = _applied_card_ids(checkout)
    for key in ("gift_card_code", "gift_card_id"):  # single-card keys of the old format
        metadata.pop(key, None)

    if new_code is not None and not new_code.strip():
        ids = []
    if remove:
        ids = [i for i in ids if i != str(remove)]

    sells_gift_card = _sells_gift_card(checkout)
    added_id = None
    if new_code and new_code.strip():
        if sells_gift_card:
            raise ValidationError({"gift_card_code": "A gift card can't be used to buy a gift card."})
        card = gift_cards.get_by_code(checkout.store, new_code)
        if card is None:
            raise ValidationError({"gift_card_code": "We couldn't find a gift card with that code."})
        problem = gift_cards.problem_with_card(card, checkout.currency)
        if problem:
            raise ValidationError({"gift_card_code": problem})
        if str(card.pk) in ids:
            raise ValidationError({"gift_card_code": "This gift card is already applied."})
        ids.append(str(card.pk))
        added_id = str(card.pk)

    cards = {str(c.pk): c for c in GiftCard.objects.filter(store=checkout.store, pk__in=ids, is_deleted=False)}
    remaining, lines = checkout.total_amount, []
    for card_id in ids:
        card = cards.get(card_id)
        # A card that no longer qualifies (expired meanwhile, spent elsewhere, a gift card now in the cart)
        # is dropped when re-pricing; it was only refused outright above, when the shopper just typed it.
        if card is None or sells_gift_card or gift_cards.problem_with_card(card, checkout.currency):
            continue
        use = min(_money(gift_cards.balance_in(card, checkout.currency)), remaining)
        if use <= ZERO:
            if card_id == added_id:
                raise ValidationError({"gift_card_code": "Your order is already fully covered."})
            continue
        # "amount" is in the order's currency; "card_amount" is what the card itself gives up, in its own
        card_amount = gift_cards.card_amount_for(card, checkout.currency, use)
        lines.append({"id": card_id, "amount": str(use), "card_amount": str(card_amount),
                      "card_currency": card.currency_code})
        remaining -= use

    checkout.gift_card_amount = sum((Decimal(l["amount"]) for l in lines), ZERO)
    if lines:
        metadata["gift_cards"] = [l["id"] for l in lines]
        metadata["gift_card_lines"] = lines
    else:
        metadata.pop("gift_cards", None)
        metadata.pop("gift_card_lines", None)
    checkout.metadata = metadata


def amount_due(checkout):
    """What is actually charged online or taken cash-on-delivery, after redeemed gift cards."""
    return max(checkout.total_amount - (checkout.gift_card_amount or ZERO), ZERO)


def gift_card_lines(checkout):
    """
    The applied cards for display: [{"id", "last4", "amount", "remaining"}], "amount" being what
    this order takes from the card and "remaining" what the card will have left afterwards.
    """
    from apps.gift_cards.models import GiftCard

    lines = (checkout.metadata or {}).get("gift_card_lines") or []
    cards = {str(c.pk): c for c in GiftCard.objects.filter(pk__in=[l["id"] for l in lines], store=checkout.store)}
    result = []
    for line in lines:
        card = cards.get(line["id"])
        if card is None:
            continue
        amount = Decimal(line["amount"])
        card_amount = Decimal(line.get("card_amount", line["amount"]))
        result.append({
            "id": line["id"], "last4": card.code_last4, "amount": str(amount),
            "card_amount": str(card_amount), "card_currency": card.currency_code,
            "remaining": str(max(_money(card.current_balance) - card_amount, ZERO)),
        })
    return result


def gift_card_last4(checkout):
    """The last 4 characters of the (first) applied gift card, or None; see gift_card_lines for all of them."""
    lines = gift_card_lines(checkout)
    return lines[0]["last4"] if lines else None


def resolve_checkout_code(store, code):
    """
    The checkout's single "Discount code or gift card" field: which kind is this, so the caller
    applies it the right way (discount_code= or gift_card_code= on start_checkout/update_checkout).
    Returns "discount", "gift_card", or None for a blank code. A code matching neither raises one
    generic error -- never says which kind was expected, same as Shopify.
    """
    from apps.gift_cards import services as gift_cards

    code = (code or "").strip()
    if not code:
        return None
    if DiscountCode.objects.filter(discount__store=store, code__iexact=code, is_deleted=False).exists():
        return "discount"
    if gift_cards.get_by_code(store, code) is not None:
        return "gift_card"
    raise ValidationError({"code": "This code isn't valid."})


def _matching_shipping_rates(store, country, weight, region=None):
    """
    Matching ShippingRate rows at the highest destination specificity tier for
    `(country, region)` and `weight` (`min_weight <= weight < max_weight`).

    Specificity tiers: 2 = zone matching region, 1 = zone matching whole country
    or direct country rate, 0 = anywhere rate.
    """
    norm_country = tax_rules.normalize_country(country)
    norm_region = tax_rules._norm(region)
    weight = Decimal(str(weight or 0))
    # zone id -> how closely it covers the destination: 2 its region, 1 the whole country
    covers = {}
    for loc in store.shipping_zone_locations.select_related("zone").all():
        loc_country = tax_rules.normalize_country(loc.country)
        loc_region = tax_rules._norm(loc.region)
        if not norm_country or loc_country != norm_country or (loc_region and loc_region != norm_region):
            continue
        covers[loc.zone_id] = max(covers.get(loc.zone_id, 0), 2 if loc_region else 1)

    matches = []
    for rate in store.shipping_rates.select_related("zone").all():
        if rate.zone_id is not None:
            if rate.zone_id not in covers:
                continue
            fit = covers[rate.zone_id]
        else:
            rate_country = tax_rules.normalize_country(rate.country)
            if rate_country and (not norm_country or rate_country != norm_country):
                continue
            fit = 1 if rate_country else 0
        if weight < rate.min_weight or (rate.max_weight is not None and weight >= rate.max_weight):
            continue
        matches.append((fit, rate))

    if not matches:
        return []
    best_fit = max(fit for fit, _ in matches)
    tier = [rate for fit, rate in matches if fit == best_fit]
    tier.sort(key=lambda r: (-r.min_weight, r.price, str(r.rate_id)))
    return tier


def _select_shipping_rate(rates, selected_rate_id=None):
    if not rates:
        return None
    if selected_rate_id:
        target = str(selected_rate_id)
        for rate in rates:
            if str(rate.rate_id) == target:
                return rate
    return rates[0]


def available_shipping_rates(store, country, weight, region=None):
    """Return serialized shipping rates matching the destination and cart weight."""
    return [
        {
            "id": str(rate.rate_id),
            "name": rate.name or (rate.zone.name if rate.zone_id and rate.zone else rate.country or "Standard shipping"),
            "zone": str(rate.zone_id) if rate.zone_id else None,
            "zone_name": rate.zone.name if rate.zone_id and rate.zone else "",
            "country": rate.country or "",
            "min_weight": str(rate.min_weight),
            "max_weight": str(rate.max_weight) if rate.max_weight is not None else None,
            "price": str(_money(rate.price)),
        }
        for rate in _matching_shipping_rates(store, country, weight, region)
    ]


def shipping_availability(store, country, weight, region=None, selected_rate_id=None, digital_only=False):
    """
    Determine available shipping rates and whether checkout can ship to the destination.

    If a store has configured shipping zones or country/weight rates and leaves its fallback
    `shipping_flat_rate` at 0, destinations/weights with no matching rate have no shipping
    rate available. Stores without zones/rates, or with a positive flat fallback rate, fall
    back to `shipping_flat_rate`.

    digital_only (a gift-card-only cart): nothing ships, so no rates and a price of 0.
    """
    if digital_only:
        return {"available": True, "rates": [], "selected_rate_id": None, "price": ZERO, "message": ""}
    matched_rows = _matching_shipping_rates(store, country, weight, region)
    rates = available_shipping_rates(store, country, weight, region)
    selected = _select_shipping_rate(matched_rows, selected_rate_id=selected_rate_id)
    if selected is not None:
        return {
            "available": True,
            "rates": rates,
            "selected_rate_id": str(selected.rate_id),
            "price": _money(selected.price),
            "message": "",
        }
    has_rules = store.shipping_rates.exists() or store.shipping_zones.exists()
    flat = _money(store.shipping_flat_rate)
    if has_rules and flat <= ZERO:
        norm_country = tax_rules.normalize_country(country)
        msg = (
            "Enter a shipping country to view available shipping rates."
            if not norm_country
            else "No shipping rates are available for the selected country and cart weight."
        )
        return {
            "available": False,
            "rates": [],
            "selected_rate_id": None,
            "price": ZERO,
            "message": msg,
        }
    return {
        "available": True,
        "rates": [],
        "selected_rate_id": None,
        "price": flat,
        "message": "",
    }


def _shipping_rate(store, country, weight, region=None, selected_rate_id=None):
    """
    Fee of the best ShippingRate for this destination and cart weight, or None
    if the store has none that fit. A zone rate covering the shopper's region
    beats a country rate (its own country, or a zone covering the whole
    country), which beats an anywhere rate; then the band with the highest
    minimum weight wins.
    """
    rates = _matching_shipping_rates(store, country, weight, region)
    chosen = _select_shipping_rate(rates, selected_rate_id=selected_rate_id)
    return None if chosen is None else _money(chosen.price)


def _tax_and_shipping(
    store, subtotal, discount_amount, country=None, weight=ZERO, region=None, lines=None, exempt=False,
    free_shipping=False, selected_rate_id=None, digital_only=False,
):
    """
    Tax by the store's tax rules (see tax.py), on the discounted lines. Shipping
    is the matching weight/country rate, else the flat fee; free once the
    discounted subtotal meets the threshold, or when a free-shipping discount
    is applied (free_shipping=True) regardless of the threshold. No shipping is
    charged when the cart holds only gift cards (digital_only=True).

    lines: [{"amount", "taxable"}]; without them the subtotal is one taxable line.
    """
    taxable = max(subtotal - discount_amount, ZERO)

    shipping = _shipping_rate(store, country, weight, region, selected_rate_id=selected_rate_id)
    if shipping is None:
        shipping = _money(store.shipping_flat_rate)
    threshold = store.free_shipping_threshold
    if subtotal <= ZERO or free_shipping or digital_only or (threshold is not None and taxable >= threshold):
        shipping = ZERO

    result = tax_rules.calculate(
        store, lines if lines is not None else [{"amount": subtotal, "taxable": True}],
        discount=discount_amount, shipping=shipping, country=country, region=region, exempt=exempt,
    )
    return result.total, shipping


def _cart_weight(items):
    return sum(((i.variant.weight or 0) * i.quantity for i in items if i.variant is not None), ZERO)


def checkout_shipping_summary(checkout):
    """Available shipping options, cart weight, and availability status for a checkout."""
    lines = list(checkout.items.filter(is_deleted=False).select_related("variant", "product"))
    weight = _cart_weight(lines)
    address = checkout.shipping_address if isinstance(checkout.shipping_address, dict) else {}
    country = address.get("country") or ""
    region = address.get("state") or address.get("region") or address.get("province") or ""
    selected_id = (checkout.metadata or {}).get("shipping_rate_id")
    avail = shipping_availability(
        checkout.store, country=country, weight=weight, region=region, selected_rate_id=selected_id,
        digital_only=bool(lines) and all(i.product.product_type == "gift_card" for i in lines),
    )
    return {
        "cart_weight": str(weight),
        "weight_unit": getattr(checkout.store, "weight_unit", "kg") or "kg",
        "shipping_available": avail["available"],
        "shipping_message": avail["message"],
        "shipping_rates": avail["rates"],
        "selected_shipping_rate_id": avail["selected_rate_id"],
    }


@transaction.atomic
def update_checkout(
    checkout, email=None, shipping_address=None, billing_address=None, discount_code=None, gift_card_code=None,
    remove_gift_card=None, shipping_rate_id=None,
):
    """Contact, addresses, discount code and gift card code; totals are recomputed from the lines.

    discount_code: a code to apply, or "" to remove the applied one.
    gift_card_code: a card's code to add (several may be applied), or "" to remove them all;
    remove_gift_card: the id of one applied card to remove.
    """
    checkout = Checkout.objects.select_for_update().get(pk=checkout.pk)

    if checkout.status != CHECKOUT_OPEN:
        raise ValidationError("This checkout is no longer open.")

    if email is not None:
        checkout.email = clean_email(email) if str(email).strip() else ""
    if shipping_address is not None:
        checkout.shipping_address = shipping_address
    if billing_address is not None:
        checkout.billing_address = billing_address
    if shipping_rate_id is not None:
        metadata = dict(checkout.metadata or {})
        if str(shipping_rate_id).strip():
            metadata["shipping_rate_id"] = str(shipping_rate_id).strip()
        else:
            metadata.pop("shipping_rate_id", None)
        checkout.metadata = metadata

    checkout.currency = checkout.store.currency  # what the order and the card payment are made in
    fx.snapshot_checkout(checkout)  # the currency the shopper browsed in, and the rate they were shown
    checkout.subtotal = sum((i.total_price for i in checkout.items.filter(is_deleted=False)), ZERO)
    applied_discount = _price_discount(checkout, discount_code)
    lines = list(checkout.items.filter(is_deleted=False).select_related("variant", "product"))
    address = checkout.shipping_address if isinstance(checkout.shipping_address, dict) else {}
    country = address.get("country")
    region = address.get("state") or address.get("region") or address.get("province")
    weight = _cart_weight(lines)
    chosen_rate_id = (checkout.metadata or {}).get("shipping_rate_id")
    matched = _matching_shipping_rates(checkout.store, country, weight, region)
    chosen_rate = _select_shipping_rate(matched, selected_rate_id=chosen_rate_id)
    metadata = dict(checkout.metadata or {})
    if chosen_rate is not None:
        metadata["shipping_rate_id"] = str(chosen_rate.rate_id)
    else:
        metadata.pop("shipping_rate_id", None)
    checkout.metadata = metadata
    checkout.tax_amount, checkout.shipping_amount = _tax_and_shipping(
        checkout.store, checkout.subtotal, checkout.discount_amount,
        country=country, weight=weight, region=region,
        lines=[{"amount": i.total_price, "taxable": i.product.is_taxable} for i in lines],
        exempt=bool(checkout.customer and checkout.customer.tax_exempt),
        free_shipping=bool(applied_discount and discounts.is_free_shipping(applied_discount)),
        selected_rate_id=chosen_rate.rate_id if chosen_rate is not None else None,
        digital_only=bool(lines) and all(i.product.product_type == "gift_card" for i in lines),
    )
    checkout.total_amount = tax_rules.grand_total(
        checkout.store, checkout.subtotal, checkout.discount_amount, checkout.tax_amount, checkout.shipping_amount
    )
    _price_gift_card(checkout, gift_card_code, remove=remove_gift_card)
    checkout.save()
    return checkout


@transaction.atomic
def complete_checkout(checkout):
    """The shopper paid and an order exists: close the checkout and its cart."""
    checkout = Checkout.objects.select_for_update().get(pk=checkout.pk)

    if checkout.status == CHECKOUT_COMPLETED:
        raise ValidationError("This checkout is already completed.")

    now = timezone.now()
    checkout.status = CHECKOUT_COMPLETED
    if checkout.abandoned_at:
        checkout.recovery_status, checkout.recovered_at = "recovered", now
    checkout.save()

    Cart.objects.filter(pk=checkout.cart_id).update(status=CART_CHECKED_OUT, updated_at=now)
    return checkout


def _guest_customer(checkout):
    """
    Guest checkout still leaves the store a customer record, matched by email.
    This only attributes the order; it never exposes the customer's existing
    cart or data to the session (email isn't verified).
    """
    customer = Customer.objects.filter(store=checkout.store, email__iexact=checkout.email).first()
    if customer is None:
        try:
            with transaction.atomic():
                customer = Customer.objects.create(
                    store=checkout.store, email=checkout.email, email_subscription_status="not_subscribed"
                )
        except IntegrityError:  # a concurrent checkout created it first
            customer = Customer.objects.get(store=checkout.store, email__iexact=checkout.email)
    return customer


@transaction.atomic
def reprice_checkout(checkout):
    """
    Bring an open checkout's lines, discount, tax and shipping up to date with
    the catalogue and store settings. Returns True if the total changed, so the
    shopper can confirm the new amount instead of being charged a different one.
    """
    checkout = Checkout.objects.select_for_update().get(pk=checkout.pk)
    if checkout.status != CHECKOUT_OPEN:
        return False

    before = (checkout.total_amount, checkout.gift_card_amount)
    for item in checkout.items.filter(is_deleted=False).select_related("variant"):
        if item.variant is None:
            continue
        current = _money(item.variant.price)
        if current != item.unit_price:
            item.unit_price = current
            item.total_price = current * item.quantity
            item.save(update_fields=["unit_price", "total_price", "updated_at"])
    updated = update_checkout(checkout)
    return (updated.total_amount, updated.gift_card_amount) != before


def place_order(checkout, payment_method="cod"):
    """
    Turn an open checkout into an order. If prices, discount, tax or shipping
    moved since the shopper last saw the total, the checkout is refreshed and
    the order is refused so they can review the new total and confirm again.
    """
    if reprice_checkout(checkout):
        raise ValidationError({"total": "Prices or charges changed. Please review your order and confirm again."})
    return _place_order(checkout, payment_method)


def _redeem_gift_cards(checkout, order):
    """
    Take each applied card's share of the order. The cards are locked in a fixed (id) order, so two
    checkouts using the same cards can't deadlock, and each balance is re-checked under its lock:
    a card spent by another checkout since this one was priced makes this order fail whole (the
    surrounding transaction rolls the order back) instead of letting the balance go negative.
    """
    from apps.gift_cards import services as gift_cards
    from apps.gift_cards.models import GiftCard

    lines = (checkout.metadata or {}).get("gift_card_lines") or []
    locked = {
        str(c.pk): c
        for c in GiftCard.objects.select_for_update().filter(
            pk__in=[l["id"] for l in lines], store=checkout.store
        ).order_by("pk")
    }
    for line in lines:
        card, amount = locked.get(line["id"]), Decimal(line["amount"])
        card_amount = Decimal(line.get("card_amount", line["amount"]))
        if card is None:
            raise ValidationError({"gift_card_code": "A gift card on this order no longer exists."})
        problem = gift_cards.problem_with_card(card, checkout.currency)
        if problem:
            raise ValidationError({"gift_card_code": f"Gift card ••••{card.code_last4}: {problem}"})
        # The Payment comes first so the debit can point back at it: a refund of this Payment
        # looks up its gift card debit by this link (see apps.payments.services.refund).
        payment = payments.record_payment(checkout.store, order, amount, provider="gift_card")
        try:
            gift_cards.change_balance(
                card, -card_amount, kind="debit", order=order, payment=payment, reason="Redeemed at checkout"
            )
        except ValidationError as exc:
            raise ValidationError({
                "gift_card_code": f"Gift card ••••{card.code_last4} changed while you were checking out "
                                  f"({_first_text(exc.detail)}). Please review your order."
            })


def _first_text(detail):
    while isinstance(detail, (list, tuple)) and detail:
        detail = detail[0]
    if isinstance(detail, dict):
        detail = next(iter(detail.values()), "")
        return _first_text(detail)
    return str(detail)


@transaction.atomic
def _place_order(checkout, payment_method, payment_reference=None):
    """
    Commits stock, records the discount, closes the checkout and its cart.
    Safe to repeat: a completed checkout returns the order it already produced.

    payment_method: "cod" (cash on delivery) leaves a pending payment for the order
    total, to be captured when the money arrives. An online method ("stripe") is
    only passed once the provider confirmed the money, with its reference, and
    records the payment as captured.
    """
    if payment_method not in PAYMENT_METHODS + ONLINE_METHODS:
        raise ValidationError({"payment_method": f"Choose one of: {', '.join(PAYMENT_METHODS)}."})
    online = payment_method in ONLINE_METHODS
    checkout = Checkout.objects.select_for_update().get(pk=checkout.pk)

    if checkout.status == CHECKOUT_COMPLETED:
        order = Order.objects.filter(pk=(checkout.metadata or {}).get("order_id")).first()
        if order is None:
            raise ValidationError("This checkout is already completed.")
        return order
    if checkout.status != CHECKOUT_OPEN:
        raise ValidationError("This checkout is no longer open.")

    # Every path that makes an order (cash, card, Stripe) ends here, so an email saved before the rules existed can't slip through
    checkout.email = clean_email(checkout.email)
    if not checkout.shipping_address:
        raise ValidationError({"shipping_address": "A shipping address is required to place the order."})

    items = list(checkout.items.filter(is_deleted=False).select_related("product", "variant"))
    if not items:
        raise ValidationError("The checkout has no items.")

    address = checkout.shipping_address if isinstance(checkout.shipping_address, dict) else {}
    avail = shipping_availability(
        checkout.store,
        country=address.get("country"),
        weight=_cart_weight(items),
        region=address.get("state") or address.get("region") or address.get("province"),
        selected_rate_id=(checkout.metadata or {}).get("shipping_rate_id"),
    )
    if not avail["available"]:
        raise ValidationError({"shipping_address": avail["message"]})

    # Catalogue prices may have moved since the cart was frozen
    for item in items:
        _check_available(checkout.store, item.product)
        _check_stock(item.product, item.variant, item.quantity, checkout.pk)

    sells_gift_card = any(i.product.product_type == "gift_card" for i in items)
    if checkout.gift_card_amount and sells_gift_card:
        raise ValidationError({"gift_card_code": "A gift card can't be used to buy a gift card. Remove it to continue."})
    if sells_gift_card and payment_method == "cod":
        raise ValidationError({"payment_method": "A gift card can only be paid for online, not cash on delivery."})

    customer = checkout.customer or _guest_customer(checkout)
    # Lock the discount so concurrent orders can't both take its last use. A free-shipping
    # code legitimately prices at discount_amount == 0, so it still needs recording below.
    code = (checkout.metadata or {}).get("discount_code")
    match = None
    if code:
        candidate = discounts.find_code(checkout.store, code)
        if checkout.discount_amount > ZERO or discounts.is_free_shipping(candidate.discount):
            Discount.objects.select_for_update().get(pk=candidate.discount_id)
            match = discounts.find_code(checkout.store, code)
            discounts.check_customer_eligibility(match.discount, customer)
            discounts.check_customer_limit(match.discount, customer)

    # An automatic discount has no code: record it by id so its usage limits still count
    auto_discount = None
    auto_id = (checkout.metadata or {}).get("automatic_discount_id")
    if not code and auto_id:
        auto_discount = Discount.objects.select_for_update().filter(pk=auto_id, is_deleted=False, is_active=True).first()
        if auto_discount is not None:
            if auto_discount.usage_limit is not None and discounts.times_used(auto_discount) >= auto_discount.usage_limit:
                raise ValidationError({"code": "This discount has been fully used."})
            discounts.check_customer_eligibility(auto_discount, customer)
            discounts.check_customer_limit(auto_discount, customer)

    order = orders.create_order(
        checkout.store,
        [
            {
                "product": i.product, "variant": i.variant, "quantity": i.quantity,
                "unit_price": i.unit_price, "metadata": i.metadata,
            }
            for i in items
        ],
        customer=customer,
        currency=checkout.currency,
        discount_amount=checkout.discount_amount,
        tax_amount=checkout.tax_amount,
        shipping_amount=checkout.shipping_amount,
        checkout=checkout,
    )
    fx.record_order(order, checkout)
    if order.total != checkout.total_amount:
        # What was shown, and what a card was charged, is the checkout's total: never place an order for another one
        raise ValidationError({"total": "Prices or charges changed. Please review your order and confirm again."})

    if match is not None:
        OrderDiscount.objects.create(
            order=order,
            discount=match.discount,
            discount_code=match,
            discount_amount=checkout.discount_amount,
            is_deleted=False,
        )
    elif auto_discount is not None:
        OrderDiscount.objects.create(
            order=order,
            discount=auto_discount,
            discount_code=None,
            discount_amount=checkout.discount_amount,
            is_deleted=False,
        )

    # Redeemed gift cards are debited here, once the order has committed to its final total, and
    # pay their share before anything else does. Each card gets its own Payment so a later refund
    # can go back to exactly that card.
    gift_card_amount = checkout.gift_card_amount or ZERO
    due = max(order.total - gift_card_amount, ZERO)
    if payment_method == "gift_card" and due > ZERO:
        raise ValidationError({"payment_method": f"The gift cards don't cover the full total; {due} is still due."})

    if gift_card_amount > ZERO:
        _redeem_gift_cards(checkout, order)

    if online:
        if due > ZERO:
            payments.record_payment(checkout.store, order, due, provider=payment_method, reference=payment_reference)
    elif due > ZERO:
        payments.record_pending_payment(
            checkout.store, order, checkout, due, provider=payment_method, customer=customer
        )

    if sells_gift_card:
        from apps.gift_cards import purchases as gift_card_purchases

        for order_item in order.items.filter(product__product_type="gift_card"):
            gift_card_purchases.issue_from_order_item(order_item)

    checkout.customer = customer
    checkout.metadata = {**(checkout.metadata or {}), "order_id": str(order.pk), "payment_method": payment_method}
    checkout.save(update_fields=["customer", "metadata", "updated_at"])
    complete_checkout(checkout)
    convert_reservations(checkout.pk)
    orders.mark_cart_event(checkout.store, checkout.cart.session_id, order=order)  # the visit that ordered
    return order


def mark_abandoned(store, idle_for):
    """Flag open checkouts untouched for `idle_for` (a timedelta). Returns how many."""
    now = timezone.now()
    stale = Checkout.objects.filter(
        store=store,
        status=CHECKOUT_OPEN,
        is_deleted=False,
        abandoned_at__isnull=True,
        updated_at__lt=now - idle_for,
    )
    with transaction.atomic():
        flagged = list(stale.select_for_update())
        Checkout.objects.filter(pk__in=[c.pk for c in flagged]).update(abandoned_at=now, recovery_status="pending")
        for checkout in flagged:
            release_reservations(checkout.pk)
            transaction.on_commit(lambda checkout=checkout: checkout_abandoned.send(sender=Checkout, checkout=checkout))
    return len(flagged)


def expire_carts(store, idle_for):
    """
    Close open carts untouched for `idle_for` (a timedelta) that have no open
    checkout in progress. Their lines stay for reporting. Returns how many.
    """
    cutoff = timezone.now() - idle_for
    in_checkout = Checkout.objects.filter(status=CHECKOUT_OPEN, is_deleted=False).values("cart_id")
    return (
        Cart.objects.filter(store=store, status=CART_OPEN, is_deleted=False, updated_at__lt=cutoff)
        .exclude(pk__in=in_checkout)
        .update(status=CART_EXPIRED, updated_at=timezone.now())
    )
