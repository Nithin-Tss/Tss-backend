from decimal import Decimal

from rest_framework import serializers

from apps.core.viewsets import StoreScopedSerializerMixin
from apps.inventory.models import Location

from .models import PurchaseOrder, PurchaseOrderItem


class PurchaseOrderItemSerializer(StoreScopedSerializerMixin, serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)
    product_title = serializers.CharField(source="variant.product.title", read_only=True)
    received_quantity = serializers.IntegerField(read_only=True)
    outstanding_quantity = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseOrderItem
        fields = [
            "id", "variant", "sku", "product_title", "quantity", "unit_cost",
            "received_quantity", "outstanding_quantity",
        ]
        extra_kwargs = {"quantity": {"min_value": 1}, "unit_cost": {"min_value": 0}}

    def get_outstanding_quantity(self, obj):
        return obj.quantity - obj.received_quantity


class PurchaseOrderSerializer(StoreScopedSerializerMixin, serializers.ModelSerializer):
    items = PurchaseOrderItemSerializer(many=True)
    total_cost = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseOrder
        fields = [
            "id",
            "po_number",
            "supplier_name",
            "destination_location",
            "status",
            "items",
            "total_cost",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["po_number", "status"]

    def get_total_cost(self, po):
        total = sum((item.quantity * (item.unit_cost or 0) for item in po.items.all()), Decimal("0"))
        return str(total.quantize(Decimal("0.01")))

    def validate_items(self, items):
        if not items:
            raise serializers.ValidationError("Add at least one item.")
        return items


class ReceiveSerializer(StoreScopedSerializerMixin, serializers.Serializer):
    location = serializers.PrimaryKeyRelatedField(queryset=Location.objects.all())
