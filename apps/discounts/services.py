"""Discount rules: is a code usable right now, and how much does it take off?"""
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import Discount, DiscountCode, OrderDiscount

PERCENTAGE, FIXED, BUY_X_GET_Y = "percentage", "fixed_amount", "buy_x_get_y"
TYPES = (PERCENTAGE, FIXED, BUY_X_GET_Y)


def is_free_shipping(discount):
    """True for a fixed_amount discount saved with value 0 — how the admin UI
    represents "Free shipping" today, since the DB has no dedicated type for it yet.
    A real fixed-amount discount always has value > 0."""
    return discount.discount_type == FIXED and discount.value == 0


def find_code(store, code):
    """The active DiscountCode for `code`, or a ValidationError explaining why not."""
    match = (
        DiscountCode.objects.select_related("discount")
        .filter(
            discount__store=store,
            code__iexact=(code or "").strip(),
            is_deleted=False,
            discount__is_deleted=False,
        )
        .first()
    )
    if match is None or not match.is_active or not match.discount.is_active:
        raise ValidationError({"code": "This discount code isn't valid."})

    discount = match.discount
    now = timezone.now()

    if discount.starts_at and discount.starts_at > now:
        raise ValidationError({"code": "This discount hasn't started yet."})
    if discount.ends_at and discount.ends_at < now:
        raise ValidationError({"code": "This discount has expired."})
    if discount.usage_limit is not None and times_used(discount) >= discount.usage_limit:
        raise ValidationError({"code": "This discount has been fully used."})

    return match


def check_customer_limit(discount, customer):
    """Refuse when `customer` has already used `discount` as often as it allows."""
    if discount.per_customer_limit is None or customer is None:
        return
    used = OrderDiscount.objects.filter(discount=discount, order__customer=customer, is_deleted=False).count()
    if used >= discount.per_customer_limit:
        raise ValidationError({"code": "You have already used this discount the maximum number of times."})


def check_customer_eligibility(discount, customer):
    """Refuse when `discount` is limited to specific customers and `customer` isn't one of them.

    A discount with no customer rows is open to everyone. Pass customer=None when the
    shopper isn't known yet to skip the check (it must be re-run once they are)."""
    if customer is None:
        return
    allowed = discount.customers.filter(is_deleted=False)
    if allowed.exists() and not allowed.filter(customer=customer).exists():
        raise ValidationError({"code": "This discount isn't available for your account."})


def times_used(discount):
    return OrderDiscount.objects.filter(discount=discount, is_deleted=False).count()


def _buy_get_product_ids(discount):
    """(buy_ids, get_ids): the product ids linked to `discount` under each role."""
    buy_ids = set(
        discount.products.filter(is_deleted=False, role="buy").values_list("product_id", flat=True)
    )
    get_ids = set(
        discount.products.filter(is_deleted=False, role="get").values_list("product_id", flat=True)
    )
    return buy_ids, get_ids


def _eligible_quantity(items, product_ids):
    """Total quantity across `items` whose product is in `product_ids`."""
    return sum(item["quantity"] for item in items if item["product_id"] in product_ids)


def amount_for(discount, subtotal, items=None, eligible_subtotal=None):
    """How much `discount` takes off an order with this subtotal.

    `items` (cart/checkout lines as dicts with product_id, quantity, unit_price)
    is only required for BUY_X_GET_Y; the other types ignore it.
    `eligible_subtotal`, when given, is the part of the subtotal the discount applies to
    (automatic discounts limited to certain products); the minimum order still checks `subtotal`.
    """
    subtotal = Decimal(str(subtotal))
    base = subtotal if eligible_subtotal is None else Decimal(str(eligible_subtotal))

    if discount.minimum_order_amount and subtotal < discount.minimum_order_amount:
        raise ValidationError(
            {"code": f"This discount needs an order of at least {discount.minimum_order_amount}."}
        )

    if discount.discount_type == PERCENTAGE:
        amount = base * discount.value / Decimal("100")
    elif discount.discount_type == BUY_X_GET_Y:
        if items is None:
            raise ValidationError({"code": "This discount needs your cart contents to calculate."})

        buy_ids, get_ids = _buy_get_product_ids(discount)
        if _eligible_quantity(items, buy_ids) < discount.buy_quantity:
            raise ValidationError(
                {"code": f"This discount needs at least {discount.buy_quantity} of the qualifying products in your cart."}
            )

        get_unit_prices = []
        for item in items:
            if item["product_id"] in get_ids:
                get_unit_prices.extend([Decimal(str(item["unit_price"]))] * item["quantity"])

        if not get_unit_prices:
            raise ValidationError({"code": "Add the free item to your cart to use this discount."})

        free_units = sorted(get_unit_prices)[: discount.get_quantity]  # cheapest first, capped at get_quantity
        amount = sum(free_units, Decimal("0"))
    else:
        amount = discount.value

    if discount.maximum_discount_amount:
        amount = min(amount, discount.maximum_discount_amount)

    return min(amount, base).quantize(Decimal("0.01"), ROUND_HALF_UP)  # half-up, like tax


def automatic_discount_for(store, subtotal, items, customer=None):
    """The best Active automatic discount (no codes) this cart qualifies for, as (discount, amount).

    Returns (None, ZERO) when none applies. Dates, usage limits, customer eligibility,
    minimum order and product scope are checked like for a code; one that fails is skipped.
    A free-shipping discount (amount 0) only wins when nothing takes money off.
    """
    now = timezone.now()
    candidates = (
        Discount.objects.filter(store=store, is_active=True, is_deleted=False, starts_at__lte=now)
        .filter(Q(ends_at__isnull=True) | Q(ends_at__gte=now))
        .exclude(Exists(DiscountCode.objects.filter(discount=OuterRef("pk"), is_deleted=False)))
    )
    best, best_amount = None, Decimal("0")
    for discount in candidates:
        try:
            if discount.usage_limit is not None and times_used(discount) >= discount.usage_limit:
                continue
            check_customer_eligibility(discount, customer)
            check_customer_limit(discount, customer)

            eligible = None
            if discount.discount_type != BUY_X_GET_Y:
                scope = set(
                    discount.products.filter(is_deleted=False, role="buy").values_list("product_id", flat=True)
                )
                if scope:
                    eligible = sum(
                        (Decimal(str(i["unit_price"])) * i["quantity"] for i in items if i["product_id"] in scope),
                        Decimal("0"),
                    )
                    if eligible <= 0:
                        continue
            amount = amount_for(discount, subtotal, items=items, eligible_subtotal=eligible)
        except ValidationError:
            continue
        if amount > best_amount or (best is None and is_free_shipping(discount)):
            best, best_amount = discount, amount
    return best, best_amount
