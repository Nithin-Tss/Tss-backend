from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.core.viewsets import StoreScopedViewSet

from . import services
from .models import Discount, DiscountCode, DiscountCustomer, DiscountProduct
from .serializers import CodeCheckSerializer, DiscountSerializer


def _priced_items(items, store=None):
    """Turn validated {"product", "quantity"} entries into amount_for's item dicts,
    with unit_price looked up from the product's own cheapest variant (never a client-sent price)."""
    if items is None:
        return None
    priced = []
    for entry in items:
        product = entry["product"]
        if store is not None and product.store_id != store.pk:
            raise ValidationError({"items": "Product does not belong to this store."})
        variant = product.variants.order_by("price").first()
        priced.append({
            "product_id": product.pk,
            "quantity": entry["quantity"],
            "unit_price": variant.price if variant else Decimal("0"),
        })
    return priced


class DiscountViewSet(StoreScopedViewSet):
    """
    /api/v1/discounts/                 list, create, retrieve, update, delete
    POST /api/v1/discounts/check/      {code, subtotal} -> how much the code takes off
    """

    permission_resource = "discounts"
    action_permissions = {"check": "discounts.view"}
    queryset = Discount.objects.order_by("-created_at")
    serializer_class = DiscountSerializer

    def _save_links(self, discount, codes, products, buy_products=None, get_products=None, customers=None):
        if customers is not None:
            keep = {c.pk for c in customers}
            existing = {row.customer_id: row for row in discount.customers.all()}
            for customer_id, row in existing.items():
                gone = customer_id not in keep
                if row.is_deleted != gone:
                    row.is_deleted, row.deleted_at = gone, timezone.now() if gone else None
                    row.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
            for customer_id in keep - set(existing):
                DiscountCustomer.objects.create(discount=discount, customer_id=customer_id, is_deleted=False)

        if codes is not None:
            keep = set(codes)
            existing = {c.code: c for c in discount.codes.all()}
            for code, row in existing.items():
                gone = code not in keep
                if row.is_deleted != gone:
                    row.is_deleted, row.deleted_at = gone, timezone.now() if gone else None
                    row.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
            for code in keep - set(existing):
                DiscountCode.objects.create(discount=discount, code=code, is_active=True, is_deleted=False)

        if products is not None:
            keep = {p.pk for p in products}
            existing = {row.product_id: row for row in discount.products.all()}
            for product_id, row in existing.items():
                gone = product_id not in keep
                if row.is_deleted != gone:
                    row.is_deleted, row.deleted_at = gone, timezone.now() if gone else None
                    row.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
            for product_id in keep - set(existing):
                DiscountProduct.objects.create(discount=discount, product_id=product_id, is_deleted=False)

        self._sync_role(discount, buy_products, "buy")
        self._sync_role(discount, get_products, "get")

    def _sync_role(self, discount, products, role):
        """Like the products block above, but scoped to one buy_x_get_y role."""
        if products is None:
            return
        keep = {p.pk for p in products}
        existing = {row.product_id: row for row in discount.products.filter(role=role)}
        for product_id, row in existing.items():
            gone = product_id not in keep
            if row.is_deleted != gone:
                row.is_deleted, row.deleted_at = gone, timezone.now() if gone else None
                row.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
        for product_id in keep - set(existing):
            DiscountProduct.objects.create(discount=discount, product_id=product_id, role=role, is_deleted=False)

    @transaction.atomic
    def perform_create(self, serializer):
        codes = serializer.validated_data.pop("codes", [])
        products = serializer.validated_data.pop("products", [])
        buy_products = serializer.validated_data.pop("buy_products", None)
        get_products = serializer.validated_data.pop("get_products", None)
        customers = serializer.validated_data.pop("customers", None)
        if "starts_at" not in serializer.validated_data:
            serializer.validated_data["starts_at"] = timezone.now()
        discount = serializer.save(store=self.request.store, is_deleted=False)
        self._save_links(discount, codes, products, buy_products, get_products, customers)

    @transaction.atomic
    def perform_update(self, serializer):
        codes = serializer.validated_data.pop("codes", None)
        products = serializer.validated_data.pop("products", None)
        buy_products = serializer.validated_data.pop("buy_products", None)
        get_products = serializer.validated_data.pop("get_products", None)
        customers = serializer.validated_data.pop("customers", None)
        discount = serializer.save()
        self._save_links(discount, codes, products, buy_products, get_products, customers)

    @action(detail=False, methods=["post"])
    def check(self, request):
        data = CodeCheckSerializer(data=request.data, context=self.get_serializer_context())
        data.is_valid(raise_exception=True)
        code = services.find_code(request.store, data.validated_data["code"])
        items = _priced_items(data.validated_data.get("items"), store=request.store)
        amount = services.amount_for(code.discount, data.validated_data["subtotal"], items=items)
        return Response({
            "code": code.code,
            "discount": str(code.discount.id),
            "name": code.discount.name,
            "amount": str(amount),
        })
