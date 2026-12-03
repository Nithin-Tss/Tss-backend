import uuid

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import mixins
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.catalog.models import ProductVariant
from apps.core.numbering import next_number
from apps.core.viewsets import StoreScopedGenericViewSet, StoreScopedViewSet

from . import services
from .models import InventoryHistory, InventoryItem, Location, StockReservation, Transfer, TransferItem
from .serializers import (
    InventoryHistorySerializer,
    InventoryItemSerializer,
    LocationSerializer,
    StockReservationSerializer,
    StockChangeSerializer,
    TransferSerializer,
    UnavailableChangeSerializer,
)

PENDING, COMPLETED, CANCELLED = "pending", "completed", "cancelled"
PARTIALLY_RECEIVED = "partially_received"
IN_TRANSIT = "in_transit"
LOW_STOCK_THRESHOLD = 5


def stock_status(quantity):
    if quantity <= 0:
        return "OUT_OF_STOCK"
    if quantity <= LOW_STOCK_THRESHOLD:
        return "LOW_STOCK"
    return "IN_STOCK"


class LocationViewSet(StoreScopedViewSet):
    """/api/v1/inventory/locations/  warehouses, shops, ..."""

    permission_resource = "locations"
    queryset = Location.objects.order_by("name")
    serializer_class = LocationSerializer


class InventoryItemViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    StoreScopedGenericViewSet,
):
    """
    GET  /api/v1/inventory/items/?product=&variant=&location=
    POST /api/v1/inventory/items/set/     {variant, location, available}
    POST /api/v1/inventory/items/adjust/  {variant, location, delta, reason, note}
    POST /api/v1/inventory/items/unavailable/  {variant, location, quantity, reason, release, note}
    GET  /api/v1/inventory/items/history/?product=&variant=&location=&limit=
    GET  /api/v1/inventory/items/availability/?variant=|product=&location=   stock status summary
    GET  /api/v1/inventory/items/<id>/breakdown/   what makes up Unavailable and Committed
    Stock is never edited directly, only through these actions (services.adjust_inventory).
    """

    permission_resource = "inventory"
    queryset = InventoryItem.objects.select_related("variant__product", "location").order_by(
        "variant__product__title", "location__name"
    )
    serializer_class = InventoryItemSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        for param, lookup in (("product", "variant__product"), ("variant", "variant"), ("location", "location")):
            if self.request.query_params.get(param):
                qs = qs.filter(**{lookup: self.request.query_params[param]})
        return qs

    def create(self, request, *args, **kwargs):
        raise ValidationError("Use /set/ or /adjust/ to change stock.")

    def _change(self, request, field):
        data = StockChangeSerializer(data=request.data, context={"request": request})
        data.is_valid(raise_exception=True)
        if field not in data.validated_data:
            raise ValidationError({field: "This field is required."})

        v = data.validated_data
        extra = {"user_id": request.user.pk, "source": "admin", "reason": v["reason"], "note": v["note"]}
        if field == "available":
            item = services.set_available(v["variant"], v["location"], v["available"], **extra)
        else:
            item = services.adjust(v["variant"], v["location"], v["delta"], **extra)
        return Response(InventoryItemSerializer(item).data)

    @action(detail=False, methods=["post"])
    def set(self, request):
        return self._change(request, "available")

    @action(detail=False, methods=["post"])
    def adjust(self, request):
        return self._change(request, "delta")

    @action(detail=False, methods=["post"])
    def unavailable(self, request):
        data = UnavailableChangeSerializer(data=request.data, context={"request": request})
        data.is_valid(raise_exception=True)
        v = data.validated_data
        change = services.release_unavailable if v["release"] else services.mark_unavailable
        item = change(
            v["variant"], v["location"], v["quantity"], v["reason"],
            user_id=request.user.pk, source="admin", note=v["note"],
        )
        return Response(InventoryItemSerializer(item).data)

    @action(detail=False, methods=["get"])
    def history(self, request):
        rows = (
            InventoryHistory.objects.filter(store=request.store)
            .select_related("variant__product", "location", "user")
            .order_by("-created_at", "-id")
        )
        for param, lookup in (("product", "variant__product"), ("variant", "variant"), ("location", "location")):
            if request.query_params.get(param):
                rows = rows.filter(**{lookup: request.query_params[param]})
        try:
            limit = min(max(int(request.query_params.get("limit", 100)), 1), 500)
        except ValueError:
            limit = 100
        return Response(InventoryHistorySerializer(rows[:limit], many=True).data)

    @action(detail=False, methods=["get"])
    def availability(self, request):
        """Read-only stock summary for a variant or product, optionally at one location."""
        params = request.query_params
        if not (params.get("variant") or params.get("product")):
            raise ValidationError("Provide variant or product.")
        for param in ("variant", "product", "location"):
            if params.get(param):
                try:
                    uuid.UUID(params[param])
                except ValueError:
                    raise ValidationError({param: "Must be a valid UUID."})

        # Only this store's variants; the same rules as orders (inventory.services.commit)
        catalog = ProductVariant.objects.filter(product__store=request.store).order_by("created_at")
        if params.get("variant"):
            catalog = catalog.filter(pk=params["variant"])
        if params.get("product"):
            catalog = catalog.filter(product=params["product"])
        catalog = list(catalog)
        if not catalog:
            return Response({"detail": "No inventory found."}, status=404)

        # No stock rows at all = not tracked: orders never block it
        tracked = set(
            InventoryItem.objects.filter(variant__in=catalog).values_list("variant_id", flat=True)
        )
        sums = {
            row["variant_id"]: row["quantity"]
            for row in self.get_queryset()
            .order_by()
            .values("variant_id")
            .annotate(quantity=Sum("available"))
        }
        variants = []
        for variant in catalog:
            if variant.pk not in tracked:
                quantity, status, in_stock = None, "IN_STOCK", True
            else:
                quantity = max(sums.get(variant.pk) or 0, 0)
                status = stock_status(quantity)
                in_stock = quantity > 0 or variant.continue_selling
            variants.append({
                "variantId": str(variant.pk),
                "tracked": variant.pk in tracked,
                "inStock": in_stock,
                "quantity": quantity,
                "status": status,
                "continueSelling": variant.continue_selling,
            })

        counted = [v["quantity"] for v in variants if v["quantity"] is not None]
        total = sum(counted) if counted else None
        return Response({
            "tracked": bool(counted),
            "inStock": any(v["inStock"] for v in variants),
            "quantity": total,
            "status": "IN_STOCK" if len(counted) < len(variants) or total is None else stock_status(total),
            "variants": variants,
        })

    @action(detail=True, methods=["get"])
    def breakdown(self, request, pk=None):
        """What makes up Unavailable (by reason) and Committed (by open order), from the stock history."""
        from apps.orders.models import Order

        item = self.get_object()
        rows = InventoryHistory.objects.filter(store=request.store, variant=item.variant, location=item.location)

        unavailable = []
        for why in services.UNAVAILABLE_REASONS:
            net = rows.filter(reason__in=(f"unavailable_{why}", f"unavailable_released_{why}")).aggregate(
                n=Sum("unavailable_change")
            )["n"] or 0
            if net > 0:
                unavailable.append({"reason": why, "quantity": net})

        per_order = {}
        for ref, change in rows.exclude(committed_change=0).values_list("reference_id", "committed_change"):
            if ref:
                per_order[ref] = per_order.get(ref, 0) + change
        open_orders = {ref: qty for ref, qty in per_order.items() if qty > 0}
        numbers = {
            str(pk): number
            for pk, number in Order.objects.filter(store=request.store, pk__in=list(open_orders))
            .values_list("pk", "order_number")
        }
        committed = [
            {"order": ref, "order_number": numbers.get(ref), "quantity": qty} for ref, qty in open_orders.items()
        ]
        return Response({
            "unavailable": unavailable,
            "committed": committed,
            "unavailable_total": item.unavailable,
            "committed_total": item.committed,
        })


class TransferViewSet(StoreScopedViewSet):
    """
    /api/v1/inventory/transfers/                      list, create, retrieve
    POST /api/v1/inventory/transfers/<id>/ship/       mark a pending transfer in transit
    POST /api/v1/inventory/transfers/<id>/receive/    receive some or all of each item
    POST /api/v1/inventory/transfers/<id>/complete/   receives everything still outstanding
    POST /api/v1/inventory/transfers/<id>/cancel/
    """

    permission_resource = "inventory"
    queryset = Transfer.objects.prefetch_related("items__variant").order_by("-created_at")
    serializer_class = TransferSerializer
    http_method_names = ["get", "post", "head", "options"]

    @transaction.atomic
    def perform_create(self, serializer):
        items = serializer.validated_data.pop("items")
        transfer = serializer.save(
            store=self.request.store,
            status=PENDING,
            transfer_number=next_number(self.request.store, Transfer, "transfer_number", "T-"),
        )
        TransferItem.objects.bulk_create(
            [TransferItem(transfer=transfer, **item) for item in items]
        )

    @transaction.atomic
    def _open(self, allowed=(PENDING, PARTIALLY_RECEIVED, IN_TRANSIT)):
        # Lock the row so two requests at the same moment can't both pass the status check.
        transfer = Transfer.objects.select_for_update().get(pk=self.get_object().pk)
        if transfer.status not in allowed:
            raise ValidationError(f"This transfer is already {transfer.status}.")
        return transfer

    @action(detail=True, methods=["post"])
    def ship(self, request, pk=None):
        """Mark a pending transfer as in transit: take stock from the source now, track it as
        incoming at the destination until it's received."""
        with transaction.atomic():
            transfer = self._open(allowed=(PENDING,))
            items = list(transfer.items.select_for_update().select_related("variant__product"))
            services.lock_stock(request.store.pk, [item.variant_id for item in items])
            for item in items:
                services.ship_transfer(
                    item.variant, transfer.source_location, transfer.destination_location, item.quantity,
                    user_id=request.user.pk, reference_id=transfer.pk,
                )
            transfer.status = IN_TRANSIT
            transfer.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(transfer).data)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        """Receive whatever is still outstanding on every item, in one go."""
        with transaction.atomic():
            transfer = self._open()
            shipped = transfer.status == IN_TRANSIT
            items = list(transfer.items.select_for_update().select_related("variant__product"))
            services.lock_stock(request.store.pk, [item.variant_id for item in items])
            for item in items:
                outstanding = item.quantity - item.received_quantity
                if outstanding > 0:
                    if shipped:
                        # Already taken from the source when shipped: only the destination's
                        # incoming moves to its available/on hand now.
                        services.receive(
                            item.variant, transfer.destination_location, outstanding,
                            source="transfer", user_id=request.user.pk, reference_id=transfer.pk,
                        )
                    else:
                        services.move(
                            item.variant, transfer.source_location, transfer.destination_location, outstanding,
                            user_id=request.user.pk, reference_id=transfer.pk,
                        )
                if item.received_quantity != item.quantity:
                    item.received_quantity = item.quantity
                    item.save(update_fields=["received_quantity"])
            transfer.status = COMPLETED
            transfer.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(transfer).data)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        """Cancel what's left. Stock already received by a prior receive/complete call is not reversed.
        If the transfer was in transit, whatever never arrived returns to the source and is cleared
        from the destination's incoming."""
        with transaction.atomic():
            transfer = self._open()
            if transfer.status == IN_TRANSIT:
                items = list(transfer.items.select_for_update().select_related("variant__product"))
                services.lock_stock(request.store.pk, [item.variant_id for item in items])
                for item in items:
                    outstanding = item.quantity - item.received_quantity
                    if outstanding > 0:
                        services.cancel_shipped_transfer(
                            item.variant, transfer.source_location, transfer.destination_location, outstanding,
                            user_id=request.user.pk, reference_id=transfer.pk,
                        )
            transfer.status = CANCELLED
            transfer.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(transfer).data)

    @action(detail=True, methods=["post"])
    def receive(self, request, pk=None):
        """Receive a chosen quantity of some or all items. body: {"items": [{"item": id, "quantity": n}, ...]}"""
        with transaction.atomic():
            transfer = self._open()
            shipped = transfer.status == IN_TRANSIT
            lines = request.data.get("items") or []
            if not lines:
                raise ValidationError("Add at least one item to receive.")
            items_by_id = {
                str(item.pk): item
                for item in transfer.items.select_for_update().select_related("variant__product")
            }

            to_receive = []
            for line in lines:
                item = items_by_id.get(str(line.get("item", "")))
                if item is None:
                    raise ValidationError(f"Item {line.get('item')} does not belong to this transfer.")
                try:
                    quantity = int(line.get("quantity"))
                except (TypeError, ValueError):
                    raise ValidationError(f"{item.variant.sku}: quantity must be a whole number.")
                outstanding = item.quantity - item.received_quantity
                if quantity < 1 or quantity > outstanding:
                    raise ValidationError(
                        f"{item.variant.sku}: can't receive {quantity}, only {outstanding} outstanding."
                    )
                to_receive.append((item, quantity))

            services.lock_stock(request.store.pk, [item.variant_id for item, _ in to_receive])
            for item, quantity in to_receive:
                if shipped:
                    services.receive(
                        item.variant, transfer.destination_location, quantity,
                        source="transfer", user_id=request.user.pk, reference_id=transfer.pk,
                    )
                else:
                    services.move(
                        item.variant, transfer.source_location, transfer.destination_location, quantity,
                        user_id=request.user.pk, reference_id=transfer.pk,
                    )
                item.received_quantity += quantity
                item.save(update_fields=["received_quantity"])

            transfer.status = (
                COMPLETED
                if all(i.received_quantity == i.quantity for i in items_by_id.values())
                else (IN_TRANSIT if shipped else PARTIALLY_RECEIVED)
            )
            transfer.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(transfer).data)


class StockReservationViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    StoreScopedGenericViewSet,
):
    """
    GET /api/v1/inventory/reservations/?variant=&product=&checkout=&status=&live=true
    Checkout stock holds, read-only: they are made and ended by the checkout flow (services.reserve etc.).
    """

    permission_resource = "inventory"
    queryset = StockReservation.objects.select_related("variant__product").order_by("-created_at")
    serializer_class = StockReservationSerializer
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        services.expire_reservations()
        qs = super().get_queryset()
        params = self.request.query_params
        for param, lookup in (
            ("product", "variant__product"), ("variant", "variant"), ("checkout", "checkout_id"), ("status", "status"),
        ):
            if params.get(param):
                qs = qs.filter(**{lookup: params[param]})
        if params.get("live", "").lower() == "true":
            qs = qs.filter(status=StockReservation.ACTIVE, expires_at__gt=timezone.now())
        return qs
