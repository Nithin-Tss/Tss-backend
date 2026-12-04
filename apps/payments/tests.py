from django.test import TestCase

# Create your tests here.
from decimal import Decimal
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase
from django.core.exceptions import ValidationError
from apps.payments.models import PaymentTransaction

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError as DRFValidationError
from unittest import skipUnless

from django.db import DatabaseError, connection, transaction

from apps.core.tests.test_flow import StoreClientMixin
from apps.orders.models import Order
from apps.payments.services import (
    paid_total,
    record_payment,
    record_pending_payment,
    refund,
)
from apps.tenancy.models import Store


class PaidTotalTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, store = self.sign_up(
            "payments@example.com",
            "Payments Store",
        )
        self.store = Store.objects.get(pk=store["storeId"])

        self.product = self.ok(
            "post",
            "/api/v1/catalog/products/",
            {
                "title": "Shirt",
                "sku": "SKU-SHIRT",
                "price": "25",
            },
            expect=201,
        )

        self.customer = self.ok(
            "post",
            "/api/v1/customers/",
            {
                "first_name": "Alex",
                "email": "alex@example.com",
            },
            expect=201,
        )

        order_data = self.ok(
            "post",
            "/api/v1/orders/",
            {
                "customer": self.customer["id"],
                "items": [
                    {
                        "product": self.product["id"],
                        "quantity": 2,
                    }
                ],
            },
            expect=201,
        )

        self.order = Order.objects.get(pk=order_data["id"])
    def test_payment_transaction_instance_cannot_be_updated_or_deleted(self):
        payment = record_payment(
            store=self.store,
            order=self.order,
            amount=Decimal("50.00"),
        )
        transaction_record = payment.transactions.get(
            transaction_type="capture"
        )

        transaction_record.amount = Decimal("1.00")

        with self.assertRaises(ValidationError):
            transaction_record.save()

        transaction_record.refresh_from_db()
        self.assertEqual(
            transaction_record.amount,
            Decimal("50.00"),
        )

        with self.assertRaises(ValidationError):
            transaction_record.delete()

        self.assertTrue(
            PaymentTransaction.objects.filter(
                pk=transaction_record.pk
            ).exists()
        )

    @skipUnless(
        connection.vendor == "postgresql",
        "The append-only trigger is created by a PostgreSQL-only migration; "
        "config.test_settings uses SQLite without migrations.",
    )
    def test_database_trigger_blocks_payment_transaction_updates_and_deletes(self):
        payment = record_payment(
            store=self.store,
            order=self.order,
            amount=Decimal("50.00"),
        )
        record = payment.transactions.get(transaction_type="capture")

        # Direct SQL UPDATE should be rejected by PostgreSQL.
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        'UPDATE "payments"."payment_transactions" '
                        'SET reason = %s WHERE id = %s',
                        ["tampered", str(record.pk)],
                    )

        # Direct SQL DELETE should also be rejected.
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        'DELETE FROM "payments"."payment_transactions" '
                        'WHERE id = %s',
                        [str(record.pk)],
                    )

        self.assertTrue(
            payment.transactions.filter(pk=record.pk).exists()
        )
    def test_payment_transaction_queryset_cannot_be_updated_or_deleted(self):
        payment = record_payment(
            store=self.store,
            order=self.order,
            amount=Decimal("50.00"),
        )
        transaction_record = payment.transactions.get(
            transaction_type="capture"
        )

        with self.assertRaises(ValidationError):
            PaymentTransaction.objects.filter(
                pk=transaction_record.pk
            ).update(amount=Decimal("1.00"))

        with self.assertRaises(ValidationError):
            PaymentTransaction.objects.filter(
                pk=transaction_record.pk
            ).delete()

        self.assertTrue(
            PaymentTransaction.objects.filter(
                pk=transaction_record.pk
            ).exists()
        )

    def test_pending_payment_cannot_be_refunded(self):
        payment = record_pending_payment(
            store=self.store,
            order=self.order,
            checkout=None,
            amount=Decimal("50.00"),
            provider="cod",
            customer=self.order.customer,
        )

        with self.assertRaises(DRFValidationError):
            refund(payment, Decimal("10.00"))

        payment.refresh_from_db()
        self.assertEqual(payment.status, "pending")
        self.assertFalse(
            payment.transactions.filter(
                transaction_type="refund",
                status="success",
            ).exists()
        )

    def test_pending_payment_is_excluded(self):
        record_pending_payment(
            store=self.store,
            order=self.order,
            checkout=None,
            amount=Decimal("50.00"),
            provider="cod",
            customer=self.order.customer,
        )

        self.assertEqual(
            paid_total(self.order),
            Decimal("0.00"),
        )

    def test_captured_payment_is_included(self):
        record_payment(
            store=self.store,
            order=self.order,
            amount=Decimal("50.00"),
        )

        self.assertEqual(
            paid_total(self.order),
            Decimal("50.00"),
        )

    def test_successful_refund_is_subtracted(self):
        payment = record_payment(
            store=self.store,
            order=self.order,
            amount=Decimal("50.00"),
        )

        refund(payment, Decimal("10.00"))

        self.assertEqual(
            paid_total(self.order),
            Decimal("40.00"),
        )

    def test_deleted_payment_is_excluded(self):
        payment = record_payment(
            store=self.store,
            order=self.order,
            amount=Decimal("50.00"),
        )

        payment.is_deleted = True
        payment.save(update_fields=["is_deleted"])

        self.assertEqual(
            paid_total(self.order),
            Decimal("0.00"),
        )

class RefundOrderItemStoreScopingTest(StoreClientMixin, APITestCase):
    """PND-013: a refund's order_item must belong to the caller's own store."""

    def _make_order(self, title, sku, first_name, email):
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": title, "sku": sku, "price": "25",
        }, expect=201)
        customer = self.ok("post", "/api/v1/customers/", {
            "first_name": first_name, "email": email,
        }, expect=201)
        order_data = self.ok("post", "/api/v1/orders/", {
            "customer": customer["id"],
            "items": [{"product": product["id"], "quantity": 2}],
        }, expect=201)
        return Order.objects.get(pk=order_data["id"])

    def setUp(self):
        self.token_a, store_a = self.sign_up("refund-a@example.com", "Refund Store A")
        self.store_a = Store.objects.get(pk=store_a["storeId"])
        self.order_a = self._make_order("Shirt A", "SKU-REFUND-A", "Alex", "alexa@example.com")
        self.payment_a = record_payment(store=self.store_a, order=self.order_a, amount=Decimal("50.00"))

        self.token_b, store_b = self.sign_up("refund-b@example.com", "Refund Store B")
        self.store_b = Store.objects.get(pk=store_b["storeId"])
        self.order_b = self._make_order("Shirt B", "SKU-REFUND-B", "Blair", "blair@example.com")

        self.use(self.token_a, store_a["storeId"])  # act as store A for the test itself

    def test_refund_rejects_another_stores_order_item(self):
        order_item_b = self.order_b.items.get()
        transactions_before = PaymentTransaction.objects.filter(payment=self.payment_a).count()

        self.ok(
            "post", f"/api/v1/payments/{self.payment_a.pk}/refund/",
            {"order_item": str(order_item_b.pk), "quantity": 1},
            expect=400,
        )

        self.assertEqual(PaymentTransaction.objects.filter(payment=self.payment_a).count(), transactions_before)
        self.payment_a.refresh_from_db()
        self.assertEqual(self.payment_a.status, "captured")

    def test_refund_accepts_the_same_stores_order_item(self):
        order_item_a = self.order_a.items.get()

        self.ok(
            "post", f"/api/v1/payments/{self.payment_a.pk}/refund/",
            {"order_item": str(order_item_a.pk), "quantity": 1},
            expect=200,
        )

        self.assertTrue(
            PaymentTransaction.objects.filter(
                payment=self.payment_a, transaction_type="refund", status="success",
            ).exists()
        )


class ProcessEventRetryTests(TestCase):
    """A broken event is not retried forever; a transient failure is."""

    def run_task(self, exc):
        from unittest import mock
        from . import tasks
        task = tasks.process_event._get_current_object()
        task.push_request(is_eager=False, retries=0)
        self.addCleanup(task.pop_request)
        with mock.patch.object(tasks, "_handle", side_effect=exc), \
                mock.patch.object(task, "retry", side_effect=RuntimeError("retried")) as retry:
            try:
                task.run("{}")
            except Exception as raised:
                return raised, retry
        return None, retry

    def test_permanent_errors_are_not_retried(self):
        raised, retry = self.run_task(KeyError("x"))
        self.assertIsInstance(raised, KeyError)
        retry.assert_not_called()

    def test_transient_errors_are_retried(self):
        raised, retry = self.run_task(ConnectionError("db down"))
        retry.assert_called_once()
        self.assertIsInstance(raised, RuntimeError)
