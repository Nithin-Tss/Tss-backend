from rest_framework import mixins

from apps.core.viewsets import StoreScopedGenericViewSet

from .models import Cart, Checkout
from .serializers import CartSerializer, StaffCheckoutSerializer
from .services import CHECKOUT_COMPLETED


class CartViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, StoreScopedGenericViewSet):
    """
    GET /api/v1/carts/?status=   shoppers' carts (read-only for staff).
    Shoppers create and change carts through the storefront cart API (next phase).
    """

    permission_resource = "orders"
    queryset = Cart.objects.prefetch_related("items__product").order_by("-updated_at")
    serializer_class = CartSerializer
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("status"):
            qs = qs.filter(status=self.request.query_params["status"])
        return qs


class CheckoutViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, StoreScopedGenericViewSet):
    """GET /api/v1/checkouts/?abandoned=true   (read-only for staff)"""

    permission_resource = "orders"
    queryset = Checkout.objects.prefetch_related("items").order_by("-updated_at")
    serializer_class = StaffCheckoutSerializer
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("abandoned") == "true":
            qs = qs.filter(abandoned_at__isnull=False).exclude(status=CHECKOUT_COMPLETED)
        if self.request.query_params.get("status"):
            qs = qs.filter(status=self.request.query_params["status"])
        return qs
