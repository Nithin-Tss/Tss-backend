import uuid

from django.db import models

from apps.catalog.models import ProductVariant
from apps.inventory.models import Location
from apps.tenancy.models import Store


class PurchaseOrder(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.PROTECT,
        db_column="store_id",
        related_name="purchase_orders",
    )

    po_number = models.CharField(
        max_length=50,
    )

    supplier_name = models.CharField(
        max_length=255,
    )

    status = models.CharField(
        max_length=30,
    )

    # Null for purchase orders created before the field existed.
    destination_location = models.ForeignKey(
        Location,
        on_delete=models.PROTECT,
        db_column="destination_location_id",
        related_name="purchase_orders",
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        db_table = '"purchasing"."purchase_orders"'
        verbose_name = "Purchase Order"
        verbose_name_plural = "Purchase Orders"

    def __str__(self):
        return self.po_number


class PurchaseOrderItem(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.PROTECT,
        db_column="purchase_order_id",
        related_name="items",
    )

    variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.PROTECT,
        db_column="variant_id",
        related_name="purchase_order_items",
    )

    quantity = models.IntegerField()

    # Null for items created before the field existed.
    unit_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )

    received_quantity = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = '"purchasing"."purchase_order_items"'
        verbose_name = "Purchase Order Item"
        verbose_name_plural = "Purchase Order Items"

        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="ck_purchase_order_item_quantity_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(received_quantity__gte=0),
                name="ck_purchase_order_item_received_not_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(received_quantity__lte=models.F("quantity")),
                name="ck_purchase_order_item_received_le_quantity",
            ),
        ]

    def __str__(self):
        return f"{self.purchase_order} - {self.variant}"