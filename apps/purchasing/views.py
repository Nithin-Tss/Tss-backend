from django.db import transaction
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.core.numbering import next_number
from apps.core.viewsets import StoreScopedViewSet
from apps.inventory import services as inventory

from .models import PurchaseOrder, PurchaseOrderItem
from .serializers import PurchaseOrderSerializer, ReceiveSerializer

DRAFT, ORDERED, RECEIVED, CANCELLED = "draft", "ordered", "received", "cancelled"
PARTIALLY_RECEIVED = "partially_received"


class PurchaseOrderViewSet(StoreScopedViewSet):
    """
    /api/v1/purchase-orders/                       buying stock from suppliers
    POST /api/v1/purchase-orders/<id>/order/       mark as sent to the supplier
    POST /api/v1/purchase-orders/<id>/receive/     {location, items?}: adds items to stock, partial or full
    POST /api/v1/purchase-orders/<id>/cancel/
    Only drafts can be edited or deleted.
    """

    permission_resource = "purchasing"
    queryset = PurchaseOrder.objects.prefetch_related("items__variant__product").order_by("-created_at")
    serializer_class = PurchaseOrderSerializer

    def _replace_items(self, po, items):
        po.items.all().delete()
        PurchaseOrderItem.objects.bulk_create(
            [PurchaseOrderItem(purchase_order=po, **item) for item in items]
        )

    @transaction.atomic
    def perform_create(self, serializer):
        items = serializer.validated_data.pop("items")
        po = serializer.save(
            store=self.request.store,
            status=DRAFT,
            po_number=next_number(self.request.store, PurchaseOrder, "po_number", "PO-"),
        )
        self._replace_items(po, items)

    @transaction.atomic
    def perform_update(self, serializer):
        if serializer.instance.status != DRAFT:
            raise ValidationError("Only draft purchase orders can be changed.")
        items = serializer.validated_data.pop("items", None)
        po = serializer.save()
        if items is not None:
            self._replace_items(po, items)

    def perform_destroy(self, instance):
        if instance.status != DRAFT:
            raise ValidationError("Only draft purchase orders can be deleted. Cancel it instead.")
        with transaction.atomic():
            instance.items.all().delete()
            instance.delete()

    @transaction.atomic
    def _move(self, allowed, new_status):
        # Lock the row so two requests at the same moment can't both pass the status check.
        po = PurchaseOrder.objects.select_for_update().get(pk=self.get_object().pk)
        if po.status not in allowed:
            raise ValidationError(f"A {po.status} purchase order can't become {new_status}.")
        po.status = new_status
        po.save(update_fields=["status", "updated_at"])
        return po

    @action(detail=True, methods=["post"])
    def order(self, request, pk=None):
        return Response(self.get_serializer(self._move((DRAFT,), ORDERED)).data)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return Response(self.get_serializer(self._move((DRAFT, ORDERED), CANCELLED)).data)

    @action(detail=True, methods=["post"])
    def receive(self, request, pk=None):
        """
        Receive a chosen quantity of some or all items.
        body: {"location": id, "items": [{"item": id, "quantity": n}, ...]}
        Omitting "items" receives everything still outstanding.
        """
        data = ReceiveSerializer(data=request.data, context={"request": request})
        data.is_valid(raise_exception=True)
        location = data.validated_data["location"]

        with transaction.atomic():
            # Lock the row so two requests at the same moment can't both pass the status check.
            po = PurchaseOrder.objects.select_for_update().get(pk=self.get_object().pk)
            if po.status not in (ORDERED, PARTIALLY_RECEIVED):
                raise ValidationError(f"A {po.status} purchase order can't be received.")

            items_by_id = {
                str(item.pk): item
                for item in po.items.select_for_update().select_related("variant__product")
            }

            lines = request.data.get("items") or []
            if lines:
                to_receive = []
                for line in lines:
                    item = items_by_id.get(str(line.get("item", "")))
                    if item is None:
                        raise ValidationError(f"Item {line.get('item')} does not belong to this purchase order.")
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
            else:
                to_receive = [
                    (item, item.quantity - item.received_quantity)
                    for item in items_by_id.values()
                    if item.quantity > item.received_quantity
                ]

            if not to_receive:
                raise ValidationError("There is nothing outstanding to receive.")

            inventory.lock_stock(request.store.pk, [item.variant_id for item, _ in to_receive])
            for item, quantity in to_receive:
                inventory.receive(item.variant, location, quantity, user_id=request.user.pk, reference_id=po.pk)
                item.received_quantity += quantity
                item.save(update_fields=["received_quantity"])

            po.status = (
                RECEIVED
                if all(i.received_quantity == i.quantity for i in items_by_id.values())
                else PARTIALLY_RECEIVED
            )
            po.save(update_fields=["status", "updated_at"])

        return Response(self.get_serializer(po).data)
