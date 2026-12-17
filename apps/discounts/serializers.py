from rest_framework import serializers

from apps.catalog.models import Product
from apps.core.viewsets import StoreScopedSerializerMixin
from apps.customers.models import Customer

from .models import Discount, DiscountCode
from .services import BUY_X_GET_Y, PERCENTAGE, TYPES, times_used


class DiscountSerializer(StoreScopedSerializerMixin, serializers.ModelSerializer):
    discount_type = serializers.ChoiceField(choices=TYPES)
    codes = serializers.ListField(
        child=serializers.CharField(max_length=50), required=False, write_only=True,
        help_text="Codes customers type at checkout, e.g. SUMMER10",
    )
    products = serializers.PrimaryKeyRelatedField(
        queryset=Product.objects.all(), many=True, required=False, write_only=True,
        help_text="Limit the discount to these products (empty = whole order)",
    )
    buy_quantity = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    get_quantity = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    buy_products = serializers.PrimaryKeyRelatedField(
        queryset=Product.objects.all(), many=True, required=False, write_only=True,
        help_text="buy_x_get_y only: products the customer must buy",
    )
    get_products = serializers.PrimaryKeyRelatedField(
        queryset=Product.objects.all(), many=True, required=False, write_only=True,
        help_text="buy_x_get_y only: products the customer gets free",
    )
    customers = serializers.PrimaryKeyRelatedField(
        queryset=Customer.objects.all(), many=True, required=False, write_only=True,
        help_text="Limit the discount to these customers (empty = all customers)",
    )
    times_used = serializers.SerializerMethodField()

    class Meta:
        model = Discount
        fields = [
            "id", "name", "discount_type", "value", "minimum_order_amount", "maximum_discount_amount",
            "starts_at", "ends_at", "usage_limit", "per_customer_limit", "is_active",
            "codes", "products", "buy_quantity", "get_quantity", "buy_products", "get_products",
            "customers", "times_used", "created_at", "updated_at",
        ]
        extra_kwargs = {
            "value": {"min_value": 0},
            "minimum_order_amount": {"min_value": 0},
            "maximum_discount_amount": {"min_value": 0},
            "usage_limit": {"min_value": 1},
            "per_customer_limit": {"min_value": 1},
            "is_active": {"default": True},
            "starts_at": {"required": False},  # defaults to now
        }

    def get_times_used(self, discount):
        return times_used(discount)

    def to_representation(self, discount):
        # Codes and products live in their own tables (DiscountCode, DiscountProduct).
        data = super().to_representation(discount)
        data["codes"] = [c.code for c in discount.codes.filter(is_deleted=False).order_by("code")]
        data["products"] = [str(p.product_id) for p in discount.products.filter(is_deleted=False)]
        data["customers"] = [str(c.customer_id) for c in discount.customers.filter(is_deleted=False)]
        if discount.discount_type == BUY_X_GET_Y:
            data["buy_products"] = [
                str(p.product_id) for p in discount.products.filter(is_deleted=False, role="buy")
            ]
            data["get_products"] = [
                str(p.product_id) for p in discount.products.filter(is_deleted=False, role="get")
            ]
        return data

    def validate_codes(self, codes):
        cleaned = sorted({c.strip().upper() for c in codes if c.strip()})
        store = self.context["request"].store
        taken = DiscountCode.objects.filter(
            discount__store=store, code__in=cleaned, is_deleted=False
        )
        if self.instance:
            taken = taken.exclude(discount=self.instance)
        if taken.exists():
            raise serializers.ValidationError(f"Code {taken.first().code} is already used by another discount.")
        return cleaned

    def validate(self, data):
        kind = data.get("discount_type", getattr(self.instance, "discount_type", None))
        value = data.get("value", getattr(self.instance, "value", 0))
        if kind == PERCENTAGE and value > 100:
            raise serializers.ValidationError({"value": "A percentage can't be more than 100."})

        if kind == BUY_X_GET_Y:
            buy_quantity = data.get("buy_quantity", getattr(self.instance, "buy_quantity", None))
            if not buy_quantity:
                raise serializers.ValidationError({"buy_quantity": "Required for a Buy X Get Y discount."})
            get_quantity = data.get("get_quantity", getattr(self.instance, "get_quantity", None))
            if not get_quantity:
                raise serializers.ValidationError({"get_quantity": "Required for a Buy X Get Y discount."})

            buy_products = data.get("buy_products")
            if buy_products is None and self.instance is not None:
                buy_products = list(self.instance.products.filter(is_deleted=False, role="buy"))
            if not buy_products:
                raise serializers.ValidationError(
                    {"buy_products": "Select at least one product customers must buy."}
                )

            get_products = data.get("get_products")
            if get_products is None and self.instance is not None:
                get_products = list(self.instance.products.filter(is_deleted=False, role="get"))
            if not get_products:
                raise serializers.ValidationError(
                    {"get_products": "Select at least one product customers get free."}
                )
        else:
            # Not a Buy X Get Y discount: these fields don't apply, so never persist stray values.
            data["buy_quantity"] = None
            data["get_quantity"] = None
            data.pop("buy_products", None)
            data.pop("get_products", None)

        starts = data.get("starts_at", getattr(self.instance, "starts_at", None))
        ends = data.get("ends_at", getattr(self.instance, "ends_at", None))
        if starts and ends and ends <= starts:
            raise serializers.ValidationError({"ends_at": "Must be after the start date."})
        return data


class CheckItemSerializer(StoreScopedSerializerMixin, serializers.Serializer):
    product_id = serializers.PrimaryKeyRelatedField(queryset=Product.objects.all(), source="product")
    quantity = serializers.IntegerField(min_value=1)


class CodeCheckSerializer(serializers.Serializer):
    code = serializers.CharField()
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)
    items = CheckItemSerializer(many=True, required=False)
