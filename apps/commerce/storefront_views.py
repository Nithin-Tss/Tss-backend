"""
Public cart and checkout API for shoppers. No sign-in: a cart belongs to the
`session_id` the storefront sends (X-Cart-Session header).

/api/v1/storefront/<store_slug>/cart/                 GET the cart (prices refreshed), DELETE to empty it
/api/v1/storefront/<store_slug>/cart/items/           POST {product, variant?, quantity}
/api/v1/storefront/<store_slug>/cart/items/<id>/      PATCH {quantity} (0 removes), DELETE removes
/api/v1/storefront/<store_slug>/checkout/             POST {email?, shipping_address?, billing_address?, discount_code?, gift_card_code?}
/api/v1/storefront/<store_slug>/checkout/<id>/        GET, PATCH ("discount_code": "" removes it; "gift_card_code" adds a card, "" removes all; "remove_gift_card": <id> removes one)
/api/v1/storefront/<store_slug>/checkout/<id>/complete/   POST {payment_method?: "cod"|"gift_card"}: place the order (repeat-safe)
/api/v1/storefront/<store_slug>/orders/               GET orders placed from this session's carts
/api/v1/storefront/<store_slug>/orders/<id>/          GET
/api/v1/storefront/<store_slug>/orders/<id>/cancel/   POST: cancel, stock goes back
"""
import re

from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle, ScopedRateThrottle
from rest_framework.views import APIView

from apps.catalog.models import Product, ProductVariant
from apps.orders import services as orders_services
from apps.orders.models import Order
from apps.orders.serializers import ShopperOrderSerializer
from apps.tenancy.models import Store

from apps.gift_cards.services import code_attempts

from . import services
from .models import Checkout
from .serializers import CartSerializer, CheckoutSerializer

SESSION_HEADER = "X-Cart-Session"
STORE_ACTIVE = "active"


SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")

# Digits with the usual separators, at least 7 of them: 9876543210, +91 98765-43210, (044) 2345 6789
PHONE_PATTERN = re.compile(r"^[+(]?[0-9][0-9 ()./-]{5,28}[0-9]$")
# Letters, digits, spaces and hyphens: 600001, SW1A 1AA, 10001-1234
POSTAL_CODE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 -]{1,19}$")


class StorefrontView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "storefront"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.store = Store.objects.filter(store_slug=kwargs["store_slug"], status=STORE_ACTIVE).first()
        if self.store is None:
            raise Http404("Store not found.")

    def get_ident(self, request):
        """The client's address, as the throttles see it (honours the proxy settings)."""
        return BaseThrottle().get_ident(request)

    def session_id(self, request):
        session_id = request.headers.get(SESSION_HEADER)
        if not session_id:
            raise ValidationError(f"{SESSION_HEADER} header is required.")
        # The session id is the shopper's only credential: it must be long and random (e.g. a UUID)
        if not SESSION_ID_PATTERN.match(session_id):
            raise ValidationError(f"{SESSION_HEADER} must be 16-64 letters, digits, '-' or '_'.")
        return session_id

    def cart(self, request):
        return services.get_or_create_cart(self.store, session_id=self.session_id(request))


class AddItemSerializer(serializers.Serializer):
    product = serializers.UUIDField()
    variant = serializers.UUIDField(required=False, allow_null=True)
    quantity = serializers.IntegerField(min_value=1, max_value=services.MAX_LINE_QUANTITY, default=1)


class QuantitySerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=0, max_value=services.MAX_LINE_QUANTITY)


class CompleteSerializer(serializers.Serializer):
    payment_method = serializers.ChoiceField(choices=services.PAYMENT_METHODS, default="cod")


class AddressSerializer(serializers.Serializer):
    first_name = serializers.CharField(max_length=100)
    last_name = serializers.CharField(max_length=100)
    company = serializers.CharField(max_length=150, required=False, allow_blank=True)
    address_line_1 = serializers.CharField(max_length=255)
    address_line_2 = serializers.CharField(max_length=255, required=False, allow_blank=True)
    city = serializers.CharField(max_length=100)
    state = serializers.CharField(max_length=100)
    postal_code = serializers.CharField(max_length=20)
    country = serializers.CharField(max_length=100)
    phone = serializers.CharField(max_length=30, required=False, allow_blank=True)

    def validate_postal_code(self, value):
        if not POSTAL_CODE_PATTERN.match(value):
            raise serializers.ValidationError("Enter a valid postal code.")
        return value

    def validate_phone(self, value):
        if value and not PHONE_PATTERN.match(value):
            raise serializers.ValidationError("Enter a valid phone number.")
        return value

    def to_representation(self, instance):
        return dict(super().to_representation(instance))

    def validate(self, attrs):
        return dict(attrs)


class CheckoutInputSerializer(serializers.Serializer):
    email = serializers.EmailField(required=False, max_length=254)
    shipping_address = AddressSerializer(required=False)
    billing_address = AddressSerializer(required=False)
    discount_code = serializers.CharField(required=False, allow_blank=True, max_length=50)
    gift_card_code = serializers.CharField(required=False, allow_blank=True, max_length=50)
    remove_gift_card = serializers.UUIDField(required=False)
    shipping_rate_id = serializers.UUIDField(required=False, allow_null=True)

    def validate_email(self, value):
        # Customers are matched by email, so store it the way the rest of the app does
        return value.strip().lower()


class CartView(StorefrontView):
    def get(self, request, store_slug):
        cart = self.cart(request)
        services.refresh_prices(cart)
        return Response(CartSerializer(cart).data)

    def delete(self, request, store_slug):
        cart = self.cart(request)
        services.clear_cart(cart)
        orders_services.mark_cart_event(self.store, cart.session_id, touch=True)
        return Response(CartSerializer(cart).data)


class CartItemsView(StorefrontView):
    def post(self, request, store_slug):
        data = AddItemSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data

        product = Product.objects.filter(store=self.store, pk=v["product"]).first()
        if product is None:
            raise ValidationError({"product": "This product isn't available."})

        variant = None
        if v.get("variant"):
            variant = ProductVariant.objects.filter(product=product, pk=v["variant"]).first()
            if variant is None:
                raise ValidationError({"variant": f"Doesn't belong to {product.title}."})

        cart = self.cart(request)
        services.add_item(cart, product, v["quantity"], variant=variant)
        orders_services.mark_cart_event(self.store, cart.session_id, added_to_cart=True)
        return Response(CartSerializer(cart).data, status=status.HTTP_201_CREATED)


class CartItemView(StorefrontView):
    def patch(self, request, store_slug, item_id):
        data = QuantitySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        cart = self.cart(request)
        services.set_quantity(cart, item_id, data.validated_data["quantity"])
        has_items = cart.items.filter(is_deleted=False).exists()
        orders_services.mark_cart_event(self.store, cart.session_id, added_to_cart=has_items, touch=True)
        return Response(CartSerializer(cart).data)

    def delete(self, request, store_slug, item_id):
        cart = self.cart(request)
        services.set_quantity(cart, item_id, 0)
        orders_services.mark_cart_event(self.store, cart.session_id, touch=True)
        return Response(CartSerializer(cart).data)


class CheckoutStartView(StorefrontView):
    throttle_scope = "storefront_checkout"

    def post(self, request, store_slug):
        data = CheckoutInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        with code_attempts(self.store, self.get_ident(request)):
            checkout = services.start_checkout(self.cart(request), **data.validated_data)
        orders_services.mark_cart_event(self.store, checkout.cart.session_id, reached_checkout=True)
        return Response(CheckoutSerializer(checkout).data, status=status.HTTP_201_CREATED)


class CheckoutDetailView(StorefrontView):
    def _checkout(self, request, checkout_id):
        # Only the session that owns the cart may see its checkout. Matched by
        # session (not the open cart) so a completed checkout stays reachable.
        checkout = Checkout.objects.filter(
            pk=checkout_id, store=self.store, cart__session_id=self.session_id(request), is_deleted=False
        ).first()
        if checkout is None:
            raise Http404("Checkout not found.")
        return checkout

    def get(self, request, store_slug, checkout_id):
        return Response(CheckoutSerializer(self._checkout(request, checkout_id)).data)

    def patch(self, request, store_slug, checkout_id):
        checkout = self._checkout(request, checkout_id)
        data = CheckoutInputSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        with code_attempts(self.store, self.get_ident(request)):
            checkout = services.update_checkout(checkout, **data.validated_data)
        return Response(CheckoutSerializer(checkout).data)


class CheckoutCompleteView(CheckoutDetailView):
    throttle_scope = "storefront_checkout"
    http_method_names = ["post", "options"]

    def post(self, request, store_slug, checkout_id):
        data = CompleteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        order = services.place_order(self._checkout(request, checkout_id), **data.validated_data)
        return Response(ShopperOrderSerializer(order).data, status=status.HTTP_201_CREATED)


class SessionOrdersMixin:
    """Orders placed from this session's carts: the shopper's only way to find them."""

    def session_orders(self, request):
        order_ids = [
            (c.metadata or {}).get("order_id")
            for c in Checkout.objects.filter(
                cart__session_id=self.session_id(request), store=self.store, is_deleted=False
            )
        ]
        return Order.objects.filter(store=self.store, pk__in=[i for i in order_ids if i]).prefetch_related("items")

    def session_order(self, request, order_id):
        order = self.session_orders(request).filter(pk=order_id).first()
        if order is None:
            raise Http404("Order not found.")
        return order


class OrderListView(SessionOrdersMixin, StorefrontView):
    def get(self, request, store_slug):
        orders = self.session_orders(request).order_by("-created_at")
        return Response(ShopperOrderSerializer(orders, many=True).data)


class OrderDetailView(SessionOrdersMixin, StorefrontView):
    def get(self, request, store_slug, order_id):
        return Response(ShopperOrderSerializer(self.session_order(request, order_id)).data)


class OrderCancelView(SessionOrdersMixin, StorefrontView):
    def post(self, request, store_slug, order_id):
        # Puts the stock back; refused once items have shipped or money has been received
        # (the shopper's session id is the only proof here, so refunds go through staff).
        order = self.session_order(request, order_id)
        # Shoppers only: staff cancel without a time limit (orders.services.cancel_order does not check it)
        if not order.store.cancellations_enabled:
            raise ValidationError("This store doesn't accept cancellations online. Please contact the store.")
        if timezone.now() > orders_services.customer_cancel_deadline(order):
            raise ValidationError(
                f"Orders can only be cancelled within {orders_services.customer_cancel_window_text(order.store)} "
                "of ordering. Please contact the store."
            )
        order = orders_services.cancel_order(order, refuse_if_paid=True)
        return Response(ShopperOrderSerializer(order).data)
