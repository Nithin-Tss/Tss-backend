"""
Fulfilling (packing) order items. Each fulfillment takes the items out of
stock (inventory app) and updates the order's fulfillment status (orders app),
all in one transaction.
"""
from django.db import transaction
from django.dispatch import Signal
from rest_framework.exceptions import ValidationError

from apps.inventory import services as inventory
from apps.orders.models import Order
from apps.orders.services import CANCELLED, FULFILLED, PARTIAL

from .models import Fulfillment, FulfillmentItem

DONE = "fulfilled"

order_fulfilled = Signal()  # sender=Fulfillment, fulfillment=...


def fulfilled_quantities(order):
    """{order_item_id: quantity already fulfilled}"""
    totals = {}
    rows = FulfillmentItem.objects.filter(fulfillment__order=order).exclude(fulfillment__status="cancelled")
    for row in rows:
        totals[row.order_item_id] = totals.get(row.order_item_id, 0) + row.quantity
    return totals


def remaining(order):
    """{order_item: quantity still to fulfill}"""
    done = fulfilled_quantities(order)
    return {
        item: item.quantity - done.get(item.pk, 0)
        for item in order.items.filter(is_deleted=False)
        if item.quantity - done.get(item.pk, 0) > 0
    }


@transaction.atomic
def fulfill(order, lines=None, delivery_method=None, user=None, carrier=None, tracking_number=None, tracking_url=None):
    """lines: [{"order_item", "quantity"}], or None for everything left."""
    order = Order.objects.select_for_update().get(pk=order.pk)

    if order.status == CANCELLED:
        raise ValidationError("This order is cancelled.")
    if (order.metadata or {}).get("stock_released"):
        raise ValidationError("This order was refunded and its stock was put back, so it can't be fulfilled.")

    left = remaining(order)
    if not left:
        raise ValidationError("Everything in this order is already fulfilled.")

    if lines is None:
        lines = [{"order_item": item, "quantity": qty} for item, qty in left.items()]

    by_id = {item.pk: qty for item, qty in left.items()}
    for line in lines:
        item = line["order_item"]
        if item.order_id != order.pk:
            raise ValidationError({"items": f"{item.product_name} is not in this order."})
        if line["quantity"] > by_id.get(item.pk, 0):
            raise ValidationError(
                {"items": f"Only {by_id.get(item.pk, 0)} of {item.product_name} still need fulfilling."}
            )

    inventory.lock_stock(order.store_id, [line["order_item"].variant_id for line in lines])
    fulfillment = Fulfillment.objects.create(
        order=order, status=DONE, delivery_method=delivery_method or order.delivery_method
    )
    for line in lines:
        FulfillmentItem.objects.create(
            fulfillment=fulfillment, order_item=line["order_item"], quantity=line["quantity"]
        )
        inventory.ship(
            line["order_item"].variant, line["quantity"],
            user_id=getattr(user, "pk", None), reference_id=order.pk,  # the order, so its committed units net out
        )

    order.fulfillment_status = FULFILLED if not remaining(order) else PARTIAL

    tracking = {k: v for k, v in {
        "carrier": (carrier or "").strip(),
        "tracking_number": (tracking_number or "").strip(),
        "tracking_url": (tracking_url or "").strip(),
    }.items() if v}
    update_fields = ["fulfillment_status", "updated_at"]
    if tracking:
        order.metadata = {
            **(order.metadata or {}),
            "fulfillment_tracking": {
                **((order.metadata or {}).get("fulfillment_tracking") or {}),
                str(fulfillment.id): tracking,
            },
        }
        update_fields.append("metadata")
    order.save(update_fields=update_fields)

    transaction.on_commit(lambda: order_fulfilled.send(sender=Fulfillment, fulfillment=fulfillment))
    return fulfillment
