from decimal import Decimal

from rest_framework import serializers

from apps.core.viewsets import StoreScopedSerializerMixin
from apps.orders.models import OrderItem

from .models import Payment, PaymentTransaction
from .services import PROVIDERS


class PaymentTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentTransaction
        fields = [
            "id", "transaction_type", "amount", "status", "provider_transaction_id",
            "provider_refund_id", "failure_reason", "reason", "metadata", "created_at",
        ]
        read_only_fields = fields


def gift_card_summary(payment):
    """For a gift card payment: which card paid ({id, last4, status, expires_at, is_expired}); else None."""
    if payment.provider != "gift_card":
        return None
    from django.utils import timezone

    from apps.gift_cards.services import card_for_payment

    card = card_for_payment(payment)
    if card is None:
        return None
    return {
        "id": str(card.pk),
        "last4": card.code_last4,
        "status": card.status,
        "expires_at": card.expires_at,
        "is_expired": bool(card.expires_at and card.expires_at <= timezone.now()),
    }


class PaymentSerializer(serializers.ModelSerializer):
    transactions = PaymentTransactionSerializer(many=True, read_only=True)
    gift_card = serializers.SerializerMethodField()

    def get_gift_card(self, payment):
        return gift_card_summary(payment)

    class Meta:
        model = Payment
        fields = [
            "id", "order_id", "checkout", "customer", "currency", "amount", "status",
            "provider", "provider_payment_id", "gift_card", "transactions", "created_at", "updated_at",
        ]
        read_only_fields = fields


class RecordPaymentSerializer(serializers.Serializer):
    order = serializers.UUIDField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    provider = serializers.ChoiceField(choices=PROVIDERS, default="manual")
    reference = serializers.CharField(max_length=255, required=False, allow_blank=True)


class RefundSerializer(StoreScopedSerializerMixin, serializers.Serializer):
    # Either give amount, or give order_item + quantity and let the server work the amount out.
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False)
    # Omitted: a gift card payment goes back to its card, anything else to its original method
    destination = serializers.ChoiceField(choices=("gift_card", "original"), required=False)
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True)
    # Also put the order's already-shipped units back in stock (see orders.services.restock_shipped_units)
    restock = serializers.BooleanField(required=False, default=False)
    # Refund a specific line's units instead of typing an amount (see services.refund).
    order_item = serializers.PrimaryKeyRelatedField(queryset=OrderItem.objects.all(), required=False)
    quantity = serializers.IntegerField(min_value=1, required=False)

    def validate(self, data):
        has_item = "order_item" in data or "quantity" in data
        if has_item and not ("order_item" in data and "quantity" in data):
            raise serializers.ValidationError({"quantity": "Give both an item and a quantity, or neither."})
        if not has_item and "amount" not in data:
            raise serializers.ValidationError({"amount": "Enter an amount, or choose an item and quantity."})
        return data
