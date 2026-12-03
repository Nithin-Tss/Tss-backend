"""
Stock levels. EVERY change to stock goes through adjust_inventory(), so the numbers
stay consistent and every change leaves a history row.

    on_hand = available + committed + unavailable      (calculated, kept in step on every change)

- available:    can be sold
- committed:    sold (in an open order) but not shipped yet
- unavailable:  set aside (damaged, quality control, safety stock, other)
- incoming:     ordered from a supplier, not arrived yet
A variant with no inventory rows is "not tracked": it never blocks a sale.
"""
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.db.models.signals import post_save
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.catalog.models import ProductVariant

from .models import InventoryHistory, InventoryItem, Location, StockReservation

# Where stock goes when none is chosen (imports) and the store has no location yet
DEFAULT_LOCATION = "Main warehouse"
DEFAULT_RESERVATION_MINUTES = 15

# What each reason does to (available, committed, unavailable, incoming), per unit moved.
# "manual" reasons change available only (on hand follows); the amount may be + or -.
MANUAL_REASONS = {
    "correction": "Correction",
    "cycle_count": "Cycle count",
    "received": "Received",
    "return_restock": "Customer return",
    "shrinkage": "Shrinkage",
    "product_edit": "Product page edit",
    "import": "Import",
    "other": "Other",
}

# Movement reasons: the amount is a positive number of units
EFFECTS = {
    "order_placed": (-1, +1, 0, 0),
    "order_cancelled": (+1, -1, 0, 0),
    # A cancel where staff chose not to restock: the units leave committed but are parked as
    # unavailable rather than going back on sale, so on_hand (and the committed count) stay correct.
    "order_cancelled_no_restock": (0, -1, +1, 0),
    "order_fulfilled": (0, -1, 0, 0),
    "refund_restock": (+1, 0, 0, 0),
    "incoming_received": (+1, 0, 0, -1),
    # A transfer was marked in transit: stock leaves the source's available count and is tracked as
    # incoming at the destination until it's actually received (incoming_received, above, handles that).
    "transfer_shipped": (-1, 0, 0, 0),
    "transfer_incoming": (0, 0, 0, +1),
    # An in-transit transfer was cancelled before (full) receipt: reverse the two effects above for
    # whatever quantity never arrived.
    "transfer_shipped_cancelled": (+1, 0, 0, 0),
    "transfer_incoming_cancelled": (0, 0, 0, -1),
}

UNAVAILABLE_REASONS = ("damaged", "quality_control", "safety_stock", "other")

# Marking stock unavailable (available -> unavailable) and putting it back, per reason
for _why in UNAVAILABLE_REASONS:
    EFFECTS[f"unavailable_{_why}"] = (-1, 0, +1, 0)
    EFFECTS[f"unavailable_released_{_why}"] = (+1, 0, -1, 0)

REASONS = {**{r: (1, 0, 0, 0) for r in MANUAL_REASONS}, **EFFECTS}


def _whole(value, name):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError({name: "Must be a whole number."})
    return value


def _label(variant):
    return variant.sku or variant.product.title


def _locked_item(variant, location):
    """The stock row for this variant at this location, locked until the transaction ends."""
    qs = InventoryItem.objects.select_for_update().filter(variant=variant, location=location)
    item = qs.first()
    if item is not None:
        return item
    try:
        with transaction.atomic():
            InventoryItem.objects.create(
                variant=variant, location=location,
                available=0, committed=0, unavailable=0, on_hand=0, incoming=0,
            )
    except IntegrityError:  # two first writes at the same moment: the other one won, use its row
        pass
    return qs.get()


# The queries that lock stock rows. Each locks the stock rows ONLY: no join, no FOR UPDATE OF (the tables
# have schema-qualified names, which PostgreSQL does not accept in OF), so a join would lock other tables too.

def stock_lock_query(variant_ids):
    """Every stock row of these variants, locked, in the one fixed order: variant id, then location id."""
    return (
        InventoryItem.objects.select_for_update()
        .filter(variant_id__in=variant_ids)
        .order_by("variant_id", "location_id")
    )


def variant_stock_lock_query(variant, order_by):
    """One variant's stock rows, locked, best-stocked first. The locations are fetched apart, without a lock."""
    return (
        InventoryItem.objects.select_for_update()
        .filter(variant=variant)
        .order_by(order_by)
        .prefetch_related("location")
    )


def lock_stock(store_id, variant_ids):
    """
    Lock the stock rows of these variants (this store's only) until the transaction ends, in ONE fixed
    order: by variant id, then location id. Every code path that changes stock for several variants in
    one transaction calls this first (orders, cancels, fulfilments, purchase receipts, transfers), so two
    of them can never wait on each other's rows (a deadlock). Only the stock rows are locked, not the
    locations they point to. Must be called inside a transaction. Nothing is changed; returns the locked row ids.
    """
    ids = {pk for pk in variant_ids if pk is not None}
    if not ids:
        return []
    # This store's variants only (a plain read; it locks nothing), then lock their stock rows with no join
    mine = list(
        ProductVariant.objects.filter(pk__in=ids, product__store_id=store_id).values_list("pk", flat=True)
    )
    if not mine:
        return []
    return list(stock_lock_query(mine).values_list("pk", flat=True))


def adjust_inventory(
    store_id,
    variant_id,
    location_id,
    reason,
    user_id=None,
    delta=None,
    new_quantity=None,
    source="admin",
    reference_id=None,
    note="",
):
    """
    The one way to change stock. Returns the updated InventoryItem.

    reason:       a key of REASONS (see above). It decides which numbers move.
    delta:        how much to change by. A signed change for the manual reasons; a positive
                  number of units for order_placed, order_cancelled, order_fulfilled,
                  refund_restock, incoming_received and unavailable_*.
    new_quantity: manual reasons only: the new available total (the change is worked out).
    source:       where the change came from ("admin", "product_page", "order", "import", ...).
    reference_id: the order, fulfillment, purchase order... behind the change.

    One transaction, row locked. Blocked, with nothing saved, when available would go
    below 0 (unless the variant has continue_selling on) or any other number below 0.
    Every query is limited to store_id.
    """
    if reason not in REASONS:
        raise ValidationError({"reason": f"Unknown reason '{reason}'."})
    manual = reason in MANUAL_REASONS
    if (delta is None) == (new_quantity is None):
        raise ValidationError("Send either a change or a new quantity.")
    if new_quantity is not None and not manual:
        raise ValidationError({"new_quantity": "A new total can only be set by a manual adjustment."})
    if delta is not None:
        _whole(delta, "delta")
        if delta == 0:
            raise ValidationError({"delta": "The change must not be 0."})
        if not manual and delta < 0:
            raise ValidationError({"delta": "Must be more than 0 for this reason."})
    if new_quantity is not None:
        _whole(new_quantity, "new_quantity")
        if new_quantity < 0:
            raise ValidationError({"new_quantity": "Must be 0 or more."})

    with transaction.atomic():
        variant = (
            ProductVariant.objects.select_related("product")
            .filter(pk=variant_id, product__store_id=store_id)
            .first()
        )
        location = Location.objects.filter(pk=location_id, store_id=store_id).first()
        if variant is None:
            raise ValidationError({"variant": "That product isn't in this store."})
        if location is None:
            raise ValidationError({"location": "That location isn't in this store."})

        item = _locked_item(variant, location)
        before = (item.available, item.committed, item.unavailable, item.incoming)

        if new_quantity is not None:
            delta = new_quantity - item.available
            if delta == 0:
                return item  # nothing to change, nothing to record

        da, dc, du, di = (m * delta for m in REASONS[reason])
        available, committed, unavailable = item.available + da, item.committed + dc, item.unavailable + du
        incoming = max(0, item.incoming + di)  # more arrived than was expected: not an error

        if available < 0 and not variant.continue_selling:
            if reason == "order_placed":
                raise ValidationError(f"Only {item.available} left of {_label(variant)}.")
            raise ValidationError(
                f"Only {item.available} available of {_label(variant)} at {location.name}. "
                f"Can't take away {-da}."
            )
        if committed < 0:
            raise ValidationError(f"Only {item.committed} committed of {_label(variant)} at {location.name}.")
        if unavailable < 0:
            raise ValidationError(f"Only {item.unavailable} unavailable of {_label(variant)} at {location.name}.")

        on_hand = available + committed + unavailable
        # Write only if nobody changed the row since we read it, so two changes at the same
        # moment are both counted (the row lock already guarantees it on PostgreSQL)
        changed = InventoryItem.objects.filter(
            pk=item.pk,
            available=before[0], committed=before[1], unavailable=before[2], incoming=before[3],
        ).update(
            available=available, committed=committed, unavailable=unavailable,
            incoming=incoming, on_hand=on_hand, updated_at=timezone.now(),
        )
        if not changed:
            raise ValidationError("This stock was just changed by someone else. Try again.")
        item.available, item.committed, item.unavailable = available, committed, unavailable
        item.incoming, item.on_hand = incoming, on_hand

        InventoryHistory.objects.create(
            store_id=store_id,
            variant=variant,
            location=location,
            reason=reason,
            source=source,
            reference_id=str(reference_id) if reference_id is not None else None,
            note=(note or "")[:500],
            user_id=user_id,
            before=before[0],
            after=available,
            change=da,
            committed_change=dc,
            unavailable_change=du,
            committed=committed,
            unavailable=unavailable,
            on_hand=on_hand,
            incoming=incoming,
        )
        # .update() sends no signal; automated collections and others listen for stock changes
        post_save.send(sender=InventoryItem, instance=item, created=False, raw=False, using="default")
        return item


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def sellable(variant):
    """
    Units of `variant` a shopper can buy: available stock over all locations, never below 0 (a variant that
    sells past its stock can be negative; the shopper sees 0). 0 with no stock record. Staff screens show the
    plain sum instead, so they can see oversold stock.
    """
    return max(InventoryItem.objects.filter(variant=variant).aggregate(total=Sum("available"))["total"] or 0, 0)


def reservation_ttl():
    """Configured checkout stock-hold window from settings.STOCK_HOLD_MINUTES (default 15)."""
    minutes = getattr(settings, "STOCK_HOLD_MINUTES", DEFAULT_RESERVATION_MINUTES)
    return timedelta(minutes=minutes)


def reserved(variant, exclude_checkout_id=None):
    """Units of `variant` held by live (active, unexpired) checkout reservations, optionally not counting one checkout's."""
    expire_reservations(variant_ids=[variant.pk])
    qs = StockReservation.objects.filter(variant=variant, status=StockReservation.ACTIVE, expires_at__gt=timezone.now())
    if exclude_checkout_id is not None:
        qs = qs.exclude(checkout_id=exclude_checkout_id)
    return qs.aggregate(total=Sum("quantity"))["total"] or 0


def sellable_for(variant, checkout_id=None):
    """What a shopper can buy right now: sellable stock minus other checkouts' live holds (their own hold doesn't count)."""
    return max(sellable(variant) - reserved(variant, checkout_id), 0)


def default_location(store):
    """The store's first location, created if it has none."""
    location = Location.objects.filter(store=store).order_by("created_at").first()
    return location or Location.objects.create(store=store, name=DEFAULT_LOCATION)


def is_tracked(variant):
    return InventoryItem.objects.filter(variant=variant).exists()


def sells_without_stock(variant):
    """True when stock never limits this variant: it keeps selling when out of stock, or it isn't tracked (no inventory rows)."""
    return variant.continue_selling or not is_tracked(variant)


def _store_id(variant):
    return variant.product.store_id


def _call(variant, location, reason, **kwargs):
    return adjust_inventory(_store_id(variant), variant.pk, location.pk, reason, **kwargs)


# ---------------------------------------------------------------------------
# What the rest of the app calls. Each one is adjust_inventory() with a reason.
# ---------------------------------------------------------------------------


def set_available(variant, location, available, user_id=None, source="admin", reason="correction",
                  reference_id=None, note=""):
    """Make the available total exactly `available` (a manual adjustment)."""
    if available < 0:
        raise ValidationError({"available": "Must be 0 or more."})
    return _call(variant, location, reason, new_quantity=available, user_id=user_id,
                 source=source, reference_id=reference_id, note=note)


def import_stock(entries, user_id=None, source="import", reason="import"):
    """
    Starting stock for brand-new variants, in a few queries instead of a set_available() per variant.
    entries: [(variant, location, quantity)]. The variants have no stock rows yet, so each gets one,
    with a history line when quantity is above 0 (as set_available would write).
    """
    now = timezone.now()
    items, history = [], []
    for variant, location, quantity in entries:
        quantity = int(quantity or 0)
        if quantity < 0:
            raise ValidationError({"available": "Must be 0 or more."})
        items.append(InventoryItem(
            variant=variant, location=location, available=quantity, committed=0,
            unavailable=0, on_hand=quantity, incoming=0, created_at=now, updated_at=now,
        ))
        if quantity:
            history.append(InventoryHistory(
                store_id=variant.product.store_id, variant=variant, location=location, reason=reason, source=source,
                reference_id=str(variant.product_id), user_id=user_id, before=0, after=quantity,
                change=quantity, committed_change=0, unavailable_change=0, committed=0,
                unavailable=0, on_hand=quantity, incoming=0,
            ))
    InventoryItem.objects.bulk_create(items, batch_size=500)
    InventoryHistory.objects.bulk_create(history, batch_size=500)


def adjust(variant, location, delta, user_id=None, source="admin", reason="correction",
           reference_id=None, note=""):
    """Change available (and on hand) by `delta`, + or -."""
    return _call(variant, location, reason, delta=delta, user_id=user_id,
                 source=source, reference_id=reference_id, note=note)


def mark_unavailable(variant, location, quantity, why, user_id=None, source="admin", reference_id=None, note=""):
    """Move stock from available to unavailable. why: damaged, quality_control, safety_stock or other."""
    if why not in UNAVAILABLE_REASONS:
        raise ValidationError({"reason": f"Choose one of: {', '.join(UNAVAILABLE_REASONS)}."})
    return _call(variant, location, f"unavailable_{why}", delta=quantity, user_id=user_id,
                 source=source, reference_id=reference_id, note=note)


def release_unavailable(variant, location, quantity, why, user_id=None, source="admin", reference_id=None, note=""):
    """Move stock from unavailable back to available (why: the reason it was set aside for)."""
    if why not in UNAVAILABLE_REASONS:
        raise ValidationError({"reason": f"Choose one of: {', '.join(UNAVAILABLE_REASONS)}."})
    return _call(variant, location, f"unavailable_released_{why}", delta=quantity, user_id=user_id,
                 source=source, reference_id=reference_id, note=note)


def restock_refund(variant, location, quantity, user_id=None, source="refund", reference_id=None, note=""):
    """A refunded item came back to the shelf: available and on hand go up."""
    return _call(variant, location, "refund_restock", delta=quantity, user_id=user_id,
                 source=source, reference_id=reference_id, note=note)


def _held_by(variant, reference_id):
    """{location_id: units still committed to this order}, from the order's own history lines."""
    rows = (
        InventoryHistory.objects.filter(store_id=_store_id(variant), variant=variant, reference_id=str(reference_id))
        .exclude(committed_change=0)
        .values("location_id")
        .annotate(units=Sum("committed_change"))
    )
    return {row["location_id"]: row["units"] for row in rows}


def _split(variant, quantity, field, reason, user_id, source, reference_id):
    """
    Spread `quantity` over the variant's locations (most `field` first) through adjust_inventory.
    With a reference (the order), committed units are only taken where that order committed them,
    never another order's: an order placed while the variant was untracked committed nothing.
    """
    items = list(variant_stock_lock_query(variant, f"-{field}"))
    held = _held_by(variant, reference_id) if field == "committed" and reference_id is not None else None
    left = quantity
    for item in items:
        take = min(getattr(item, field), left)
        if held is not None:
            take = min(take, held.get(item.location_id, 0))
        if take <= 0:
            continue
        _call(variant, item.location, reason, delta=take, user_id=user_id,
              source=source, reference_id=reference_id)
        left -= take
        if left == 0:
            break
    return left


@transaction.atomic
def commit(variant, quantity, user_id=None, source="order", reference_id=None, checkout_id=None):
    """
    An order was placed: move stock from available to committed. Stock held by other checkouts' live
    reservations can't be taken (the order's own checkout, `checkout_id`, doesn't count against it).
    """
    if variant is None or not is_tracked(variant):
        return
    items = list(variant_stock_lock_query(variant, "-available"))
    total = sum(i.available for i in items)
    free = total - reserved(variant, checkout_id)
    if free < quantity and not variant.continue_selling:
        raise ValidationError(f"Only {max(free, 0)} left of {_label(variant)}.")
    left = quantity
    for i, item in enumerate(items):
        # With continue_selling on, whatever is not in stock goes on the first location
        take = left if (variant.continue_selling and i == 0 and total < quantity) else min(max(item.available, 0), left)
        if take <= 0:
            continue
        _call(variant, item.location, "order_placed", delta=take, user_id=user_id,
              source=source, reference_id=reference_id)
        left -= take
        if left == 0:
            break


@transaction.atomic
def release(variant, quantity, user_id=None, source="order", reference_id=None):
    """An order was cancelled: move committed stock back to available."""
    if variant is None:
        return
    _split(variant, quantity, "committed", "order_cancelled", user_id, source, reference_id)


@transaction.atomic
def release_as_unavailable(variant, quantity, user_id=None, source="order", reference_id=None):
    """
    An order was cancelled without restocking: committed stock for it is no longer held for that
    order, but goes to unavailable instead of back on sale (on_hand is unchanged either way).
    """
    if variant is None:
        return
    _split(variant, quantity, "committed", "order_cancelled_no_restock", user_id, source, reference_id)


@transaction.atomic
def ship(variant, quantity, user_id=None, source="fulfillment", reference_id=None):
    """Items left the building: committed stock is no longer on hand."""
    if variant is None:
        return
    _split(variant, quantity, "committed", "order_fulfilled", user_id, source, reference_id)


def receive(variant, location, quantity, user_id=None, source="purchase_order", reference_id=None):
    """New stock arrived (purchase order or transfer)."""
    return _call(variant, location, "incoming_received", delta=quantity, user_id=user_id,
                 source=source, reference_id=reference_id)


@transaction.atomic
def ship_transfer(variant, source_location, destination, quantity, user_id=None, reference_id=None):
    """
    A transfer was marked in transit: take `quantity` out of the source's available stock and record
    it as incoming at the destination (not yet on the destination's available/on-hand count). Blocked,
    same as any other reason, if the source doesn't have enough and the variant doesn't continue
    selling past zero.
    """
    _call(variant, source_location, "transfer_shipped", delta=quantity, user_id=user_id,
          source="transfer", reference_id=reference_id)
    _call(variant, destination, "transfer_incoming", delta=quantity, user_id=user_id,
          source="transfer", reference_id=reference_id)


@transaction.atomic
def cancel_shipped_transfer(variant, source_location, destination, quantity, user_id=None, reference_id=None):
    """An in-transit transfer was cancelled: give the unreceived `quantity` back to the source's
    available stock and take it back out of the destination's incoming count."""
    _call(variant, source_location, "transfer_shipped_cancelled", delta=quantity, user_id=user_id,
          source="transfer", reference_id=reference_id)
    _call(variant, destination, "transfer_incoming_cancelled", delta=quantity, user_id=user_id,
          source="transfer", reference_id=reference_id)


@transaction.atomic
def move(variant, source_location, destination, quantity, user_id=None, reference_id=None):
    # Only stock that is there can move, even when the variant keeps selling past zero
    on_shelf = InventoryItem.objects.filter(variant=variant, location=source_location).values_list(
        "available", flat=True
    ).first() or 0
    if on_shelf < quantity:
        raise ValidationError(
            f"Only {max(on_shelf, 0)} available of {_label(variant)} at {source_location.name}. "
            f"Can't move {quantity}."
        )
    adjust(variant, source_location, -quantity, user_id=user_id, source="transfer",
           reason="correction", reference_id=reference_id)
    receive(variant, destination, quantity, user_id=user_id, source="transfer", reference_id=reference_id)


# ---------------------------------------------------------------------------
# Checkout holds
# ---------------------------------------------------------------------------


@transaction.atomic
def reserve(checkout_id, store_id, lines, ttl=None):
    """
    Hold stock for a checkout while its shopper pays. `lines` is [(variant, quantity)]; `ttl` a timedelta
    (defaults to `reservation_ttl()`). Asking again for the same checkout renews and resizes its holds.
    Untracked variants and variants that continue selling out of stock are never held. Raises ValidationError
    if another checkout's holds leave too little; nothing is held then.
    """
    if ttl is None:
        ttl = reservation_ttl()
    wanted = {}
    for variant, quantity in lines:
        if variant is not None and quantity > 0:
            wanted[variant.pk] = (variant, wanted.get(variant.pk, (variant, 0))[1] + quantity)
    lock_stock(store_id, list(wanted))  # one fixed order, so two checkouts can't deadlock each other
    expire_reservations(variant_ids=list(wanted))
    expires_at = timezone.now() + ttl
    held = []
    for variant, quantity in wanted.values():
        if variant.continue_selling or not is_tracked(variant):
            continue
        held.append(variant.pk)
        left = sellable(variant) - reserved(variant, checkout_id)
        if left <= 0:
            raise ValidationError({"product": f"{variant.product.title} is sold out."})
        if quantity > left:
            raise ValidationError({"quantity": f"Only {left} of {variant.product.title} left."})
        StockReservation.objects.update_or_create(
            checkout_id=checkout_id, variant=variant,
            defaults={"store_id": store_id, "quantity": quantity, "status": StockReservation.ACTIVE,
                      "expires_at": expires_at},
        )
    # Lines taken out of the cart (or no longer needing a hold) give their stock back now, not at expiry
    StockReservation.objects.filter(checkout_id=checkout_id, status=StockReservation.ACTIVE).exclude(
        variant_id__in=held
    ).update(status=StockReservation.RELEASED, updated_at=timezone.now())


def _finish(checkout_id, status):
    return StockReservation.objects.filter(checkout_id=checkout_id, status=StockReservation.ACTIVE).update(
        status=status, updated_at=timezone.now()
    )


def convert_reservations(checkout_id):
    """The order was placed (stock committed): the holds have done their job."""
    return _finish(checkout_id, StockReservation.CONVERTED)


def release_reservations(checkout_id, keep_variant_ids=None):
    """Payment failed, was cancelled or the shopper left: give the held stock back to everyone."""
    qs = StockReservation.objects.filter(checkout_id=checkout_id, status=StockReservation.ACTIVE)
    if keep_variant_ids is not None:
        qs = qs.exclude(variant_id__in=list(keep_variant_ids))
    return qs.update(status=StockReservation.RELEASED, updated_at=timezone.now())


def expire_reservations(variant_ids=None, store_id=None):
    """
    Mark active holds past their expires_at as released. Returns how many transitioned.
    Idempotent and safe under concurrency: only ACTIVE rows past expiry are updated;
    CONVERTED reservations (completed orders) are never touched.
    """
    now = timezone.now()
    qs = StockReservation.objects.filter(status=StockReservation.ACTIVE, expires_at__lte=now)
    if store_id is not None:
        qs = qs.filter(store_id=store_id)
    if variant_ids is not None:
        ids = [pk for pk in variant_ids if pk is not None]
        if not ids:
            return 0
        qs = qs.filter(variant_id__in=ids)
    if not qs.exists():
        return 0
    return qs.update(status=StockReservation.RELEASED, updated_at=now)
