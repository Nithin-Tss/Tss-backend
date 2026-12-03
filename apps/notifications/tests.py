"""
    python manage.py test apps.notifications --settings=config.test_settings
"""
from unittest import mock

from django.core import mail
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from apps.core.tests.test_flow import StoreClientMixin
from apps.core.tests.test_rbac import RbacTestBase
from apps.customers.models import Customer
from apps.identity.models import User
from apps.notifications import services as notification_services
from apps.tenancy.models import Store, StoreMembership

from .models import NotificationSettings

SETTINGS = "/api/v1/notifications/settings/"


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, DEFAULT_FROM_EMAIL="no-reply@tss.test")
class NotificationTest(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("owner@example.com", "Notify Shop")
        mail.outbox.clear()

    def place_order(self, email="buyer@example.com"):
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Shirt", "status": "active", "price": "100", "sku": "S-1",
        }, expect=201)
        variant = product["variants"][0]["id"]
        warehouse = self.ok("post", "/api/v1/inventory/locations/", {"name": "W"}, expect=201)
        self.ok("post", "/api/v1/inventory/items/set/", {"variant": variant, "location": warehouse["id"], "available": 5})
        customer = self.ok("post", "/api/v1/customers/", {"first_name": "Buyer", "email": email}, expect=201)
        with self.captureOnCommitCallbacks(execute=True):
            return self.ok("post", "/api/v1/orders/", {
                "items": [{"product": product["id"], "quantity": 1}], "customer": customer["id"],
            }, expect=201)

    def test_defaults_then_update(self):
        data = self.ok("get", SETTINGS)
        self.assertTrue(data["customer_order_confirmation"])
        self.assertFalse(data["staff_order_cancelled"])
        data = self.ok("patch", SETTINGS, {"sender_name": "Acme", "staff_recipients": ["A@x.com", "a@x.com", "b@x.com"]})
        self.assertEqual(data["sender_name"], "Acme")
        self.assertEqual(data["staff_recipients"], ["a@x.com", "b@x.com"])

    def test_validation(self):
        self.ok("patch", SETTINGS, {"staff_recipients": ["nope"]}, expect=400)
        self.ok("patch", SETTINGS, {"sender_name": "Evil\r\nBcc: x@y.z"}, expect=400)
        self.ok("patch", SETTINGS, {"reply_to_email": "bad"}, expect=400)

    def test_order_sends_customer_and_staff_emails(self):
        self.ok("patch", SETTINGS, {"sender_name": "Acme", "reply_to_email": "help@acme.test", "staff_recipients": ["ops@acme.test"]})
        self.place_order()
        by_to = {m.to[0]: m for m in mail.outbox}
        self.assertIn("buyer@example.com", by_to)
        self.assertIn("ops@acme.test", by_to)
        customer = by_to["buyer@example.com"]
        self.assertTrue(customer.from_email.startswith("Acme <"))
        self.assertEqual(customer.reply_to, ["help@acme.test"])

    def test_switched_off_events_send_nothing(self):
        self.ok("patch", SETTINGS, {"customer_order_confirmation": False, "staff_new_order": False})
        self.place_order()
        self.assertEqual(mail.outbox, [])

    def test_cancelled_order_emails_the_customer(self):
        order = self.place_order()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", f"/api/v1/orders/{order['id']}/cancel/")
        self.assertEqual([m.to for m in mail.outbox], [["buyer@example.com"]])

    def test_test_email(self):
        data = self.ok("post", f"{SETTINGS}test/", {"email": "me@example.com"}, expect=202)
        self.assertTrue(data["sent"])
        self.assertEqual(mail.outbox[0].to, ["me@example.com"])
        self.ok("post", f"{SETTINGS}test/", {"email": "bad"}, expect=400)

    def test_settings_are_per_store_and_need_the_permission(self):
        self.ok("patch", SETTINGS, {"sender_name": "Mine"})
        self.sign_up("other@example.com", "Other Shop")
        self.assertEqual(self.ok("get", SETTINGS)["sender_name"], "")
        self.assertEqual(NotificationSettings.objects.count(), 2)


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, DEFAULT_FROM_EMAIL="no-reply@tss.test")
class NotificationSettingsApiTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("notify-api@example.com", "Notify API Shop")
        self.store_id = self.store["storeId"]
        mail.outbox.clear()

    def test_singleton_settings_per_store_on_repeated_get_and_patch(self):
        first = self.ok("get", SETTINGS)
        second = self.ok("get", SETTINGS)
        self.assertEqual(first["updated_at"], second["updated_at"])
        self.ok("patch", SETTINGS, {"sender_name": "Shop One"})
        self.ok("patch", SETTINGS, {"reply_to_email": "support@shopone.test"})
        self.assertEqual(NotificationSettings.objects.filter(store_id=self.store_id).count(), 1)

    def test_put_updates_settings_and_email_footer_normalizes_whitespace(self):
        self.ok("patch", f"/api/v1/stores/{self.store_id}/", {"contactEmail": "store-contact@shop.test"})
        payload = {
            "sender_name": "",
            "reply_to_email": "",
            "email_footer": "  Thanks\n\nfor   shopping   with us!  ",
            "customer_order_confirmation": False,
            "customer_order_cancelled": False,
            "customer_order_refunded": False,
            "customer_shipment_delivered": False,
            "staff_new_order": False,
            "staff_order_cancelled": True,
            "staff_recipients": ["OPS@Example.com", "ops@example.com", "sales@example.com"],
            "updated_at": "1999-01-01T00:00:00Z",
        }
        updated = self.ok("put", SETTINGS, payload)
        self.assertEqual(updated["email_footer"], "Thanks for shopping with us!")
        self.assertFalse(updated["customer_order_confirmation"])
        self.assertFalse(updated["customer_order_cancelled"])
        self.assertFalse(updated["customer_order_refunded"])
        self.assertFalse(updated["customer_shipment_delivered"])
        self.assertFalse(updated["staff_new_order"])
        self.assertTrue(updated["staff_order_cancelled"])
        self.assertEqual(updated["staff_recipients"], ["ops@example.com", "sales@example.com"])
        self.assertFalse(updated["updated_at"].startswith("1999"))

        # Test email reflects empty sender_name fallback to store_name, reply_to fallback to contact_email, and footer
        self.ok("post", f"{SETTINGS}test/", {"email": "check@example.com"}, expect=202)
        sent = mail.outbox[0]
        self.assertTrue(sent.from_email.startswith("Notify API Shop <"))
        self.assertEqual(sent.reply_to, ["store-contact@shop.test"])
        self.assertIn("--\nThanks for shopping with us!", sent.body)

    def test_unsupported_post_and_delete_return_405(self):
        self.ok("post", SETTINGS, {}, expect=405)
        self.ok("delete", SETTINGS, expect=405)
        self.ok("get", f"{SETTINGS}test/", expect=405)
        self.ok("patch", f"{SETTINGS}test/", {"email": "me@example.com"}, expect=405)
        self.ok("put", f"{SETTINGS}test/", {"email": "me@example.com"}, expect=405)
        self.ok("delete", f"{SETTINGS}test/", expect=405)

    def test_validation_limits_and_invalid_inputs(self):
        # Max 10 recipients
        eleven = [f"u{i}@example.com" for i in range(11)]
        self.ok("patch", SETTINGS, {"staff_recipients": eleven}, expect=400)
        self.ok("patch", SETTINGS, {"staff_recipients": "not-a-list"}, expect=400)
        self.ok("patch", SETTINGS, {"staff_recipients": [""]}, expect=400)
        self.ok("patch", SETTINGS, {"staff_recipients": [f"{'a' * 250}@x.com"]}, expect=400)

        # Exactly 10 recipients succeeds
        ten = [f"u{i}@example.com" for i in range(10)]
        res = self.ok("patch", SETTINGS, {"staff_recipients": ten})
        self.assertEqual(len(res["staff_recipients"]), 10)

        # Sender name disallowed characters & max length (100)
        for bad_char in ("\r", "\n", "<", ">", '"', "@"):
            self.ok("patch", SETTINGS, {"sender_name": f"Shop{bad_char}Name"}, expect=400)
        self.ok("patch", SETTINGS, {"sender_name": "a" * 101}, expect=400)
        trimmed = self.ok("patch", SETTINGS, {"sender_name": "  Trimmed Shop  "})
        self.assertEqual(trimmed["sender_name"], "Trimmed Shop")

        # Footer max length (500)
        self.ok("patch", SETTINGS, {"email_footer": "x" * 501}, expect=400)

    def test_test_email_default_recipient_validation_and_send_failure(self):
        # Omitting email defaults to logged-in user's email
        res = self.ok("post", f"{SETTINGS}test/", {}, expect=202)
        self.assertEqual(res, {"sent": True, "to": "notify-api@example.com"})
        self.assertEqual(mail.outbox[0].to, ["notify-api@example.com"])

        # Non-string email rejected
        self.ok("post", f"{SETTINGS}test/", {"email": 123}, expect=400)
        self.ok("post", f"{SETTINGS}test/", {"email": ["a@b.com"]}, expect=400)

        # Whitespace-only with blank user email rejected
        User.objects.filter(email="notify-api@example.com").update(email="")
        self.ok("post", f"{SETTINGS}test/", {"email": "   "}, expect=400)
        self.ok("post", f"{SETTINGS}test/", {}, expect=400)

        # Mailer error returns 502 with sent=False
        with mock.patch("apps.notifications.services.send_store_email", side_effect=RuntimeError("smtp down")):
            failed = self.ok("post", f"{SETTINGS}test/", {"email": "me@example.com"}, expect=502)
        self.assertEqual(failed, {"sent": False, "to": "me@example.com"})


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, DEFAULT_FROM_EMAIL="no-reply@tss.test")
class NotificationPermissionTests(RbacTestBase):
    def setUp(self):
        super().setUp()
        mail.outbox.clear()

    def test_endpoints_require_auth_and_notifications_manage_permission(self):
        endpoints = (
            ("get", SETTINGS, None),
            ("patch", SETTINGS, {"sender_name": "Updated"}),
            ("put", SETTINGS, {"sender_name": "Updated"}),
            ("post", f"{SETTINGS}test/", {"email": "check@example.com"}),
        )

        # Anonymous -> 401
        anon = APIClient()
        for method, url, body in endpoints:
            resp = getattr(anon, method)(url, body, format="json", HTTP_X_STORE_ID=self.store_id)
            self.assertEqual(resp.status_code, 401)

        # Non-member -> 403
        outsider_token, _ = self.sign_up("notify-outsider@example.com", "Outsider")
        self.use(outsider_token, self.store_id)
        for method, url, body in endpoints:
            self.ok(method, url, body, expect=403)

        # Staff with no roles and staff with unrelated role -> 403 (even on GET)
        self.staff("notify-none@example.com")
        for method, url, body in endpoints:
            self.ok(method, url, body, expect=403)

        self.staff("notify-support@example.com", "customer_support")
        for method, url, body in endpoints:
            self.ok(method, url, body, expect=403)

        # Staff with notifications.manage -> allowed
        self.as_owner()
        role = self.ok("post", "/api/v1/roles/", {
            "name": "Notification Manager", "permissions": ["notifications.manage"],
        }, expect=201)
        self.roles["Notification Manager"] = role
        self.staff("notify-mgr@example.com", "Notification Manager")
        self.ok("get", SETTINGS, expect=200)
        self.ok("patch", SETTINGS, {"sender_name": "Mgr"}, expect=200)
        self.ok("put", SETTINGS, {"sender_name": "Mgr Put"}, expect=200)
        self.ok("post", f"{SETTINGS}test/", {"email": "mgr@example.com"}, expect=202)

    def test_api_keys_are_rejected_on_notification_endpoints(self):
        self.as_owner()
        key = self.ok("post", "/api/v1/api-keys/", {
            "name": "Notify Key", "scopes": ["notifications.manage"],
        }, expect=201)["key"]

        bearer_client = APIClient()
        bearer_client.credentials(HTTP_AUTHORIZATION=f"Bearer {key}")
        self.assertEqual(bearer_client.get(SETTINGS).status_code, 403)
        self.assertEqual(bearer_client.patch(SETTINGS, {"sender_name": "Key"}, format="json").status_code, 403)
        self.assertEqual(bearer_client.post(f"{SETTINGS}test/", {"email": "a@b.com"}, format="json").status_code, 403)

        x_client = APIClient()
        x_client.credentials(HTTP_X_API_KEY=key)
        self.assertEqual(x_client.get(SETTINGS).status_code, 403)


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, DEFAULT_FROM_EMAIL="no-reply@tss.test")
class NotificationEventsAndServicesTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("notify-events@example.com", "Notify Events Shop")
        self.store_id = self.store["storeId"]
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Jacket", "status": "active", "price": "250", "sku": "JKT-1",
        }, expect=201)
        self.product_id = product["id"]
        variant = product["variants"][0]["id"]
        warehouse = self.ok("post", "/api/v1/inventory/locations/", {"name": "Depot"}, expect=201)
        self.ok("post", "/api/v1/inventory/items/set/", {
            "variant": variant, "location": warehouse["id"], "available": 20,
        })
        mail.outbox.clear()

    def _place_order(self, customer_email="buyer@example.com"):
        if customer_email is not None:
            existing = Customer.objects.filter(store_id=self.store_id, email__iexact=customer_email).first()
            customer_id = str(existing.pk) if existing else self.ok(
                "post", "/api/v1/customers/", {"first_name": "Buyer", "email": customer_email}, expect=201,
            )["id"]
        else:
            customer_id = self.ok("post", "/api/v1/customers/", {"first_name": "Buyer"}, expect=201)["id"]
        with self.captureOnCommitCallbacks(execute=True):
            return self.ok("post", "/api/v1/orders/", {
                "items": [{"product": self.product_id, "quantity": 1}],
                "customer": customer_id,
            }, expect=201)

    def test_staff_email_fallback_chain_and_empty_recipients(self):
        # 1. With no staff_recipients and no contact_email, active owners are notified
        self.sign_up("co-owner@example.com", "Co Own")
        self.use(self.token, self.store_id)
        self.ok("post", "/api/v1/members/", {"email": "co-owner@example.com", "isOwner": True}, expect=201)
        self.sign_up("old-owner@example.com", "Old Own")
        self.use(self.token, self.store_id)
        m = self.ok("post", "/api/v1/members/", {"email": "old-owner@example.com", "isOwner": True}, expect=201)
        StoreMembership.objects.filter(pk=m["membershipId"]).update(status="removed")

        self.ok("patch", SETTINGS, {"customer_order_confirmation": False, "staff_new_order": True, "staff_recipients": []})
        mail.outbox.clear()
        self._place_order()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(sorted(mail.outbox[0].to), ["co-owner@example.com", "notify-events@example.com"])

        # 2. When store.contact_email is set and staff_recipients is empty, contact_email is used instead
        self.ok("patch", f"/api/v1/stores/{self.store_id}/", {"contactEmail": "orders@shop.test"})
        mail.outbox.clear()
        self._place_order()
        self.assertEqual([m.to for m in mail.outbox], [["orders@shop.test"]])

        # 3. Direct send() with empty recipients returns False and sends nothing
        mail.outbox.clear()
        store = Store.objects.get(pk=self.store_id)
        config = notification_services.get_settings(store)
        self.assertFalse(notification_services.send(store, config, "No one", ["Line"], ["", None]))
        self.assertEqual(mail.outbox, [])

    def test_staff_order_cancelled_notification(self):
        self.ok("patch", SETTINGS, {
            "customer_order_cancelled": True,
            "staff_order_cancelled": True,
            "staff_recipients": ["ops@acme.test"],
        })
        order = self._place_order()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", f"/api/v1/orders/{order['id']}/cancel/")
        self.assertEqual({m.to[0] for m in mail.outbox}, {"buyer@example.com", "ops@acme.test"})

        # Customer toggle off -> only staff gets notified
        self.ok("patch", SETTINGS, {"customer_order_cancelled": False, "staff_order_cancelled": True})
        order2 = self._place_order()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", f"/api/v1/orders/{order2['id']}/cancel/")
        self.assertEqual([m.to for m in mail.outbox], [["ops@acme.test"]])

    def test_payment_refunded_notification_and_toggle(self):
        order = self._place_order()
        payment = self.ok("post", "/api/v1/payments/", {"order": order["id"], "amount": "250.00"}, expect=201)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", f"/api/v1/payments/{payment['id']}/refund/", {"amount": "100.25"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["buyer@example.com"])
        self.assertIn("Refund for order", mail.outbox[0].subject)
        self.assertIn("INR 100.25", mail.outbox[0].body)

        # Toggle off -> no email on second refund
        self.ok("patch", SETTINGS, {"customer_order_refunded": False})
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", f"/api/v1/payments/{payment['id']}/refund/", {"amount": "50.00"})
        self.assertEqual(mail.outbox, [])

        # Guest without email -> no email even when toggle on
        self.ok("patch", SETTINGS, {"customer_order_refunded": True})
        anon_order = self._place_order(customer_email=None)
        anon_pay = self.ok("post", "/api/v1/payments/", {"order": anon_order["id"], "amount": "250.00"}, expect=201)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", f"/api/v1/payments/{anon_pay['id']}/refund/", {"amount": "50.00"})
        self.assertEqual(mail.outbox, [])

    def test_order_fulfilled_notification_with_tracking(self):
        order = self._place_order()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", "/api/v1/fulfillments/", {
                "order": order["id"],
                "carrier": "BlueDart",
                "tracking_number": "BD-999",
                "tracking_url": "https://track.test/BD-999",
            }, expect=201)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["buyer@example.com"])
        self.assertIn("has shipped", mail.outbox[0].subject)
        self.assertIn("BlueDart BD-999", mail.outbox[0].body)
        self.assertIn("https://track.test/BD-999", mail.outbox[0].body)

        # Order without customer email sends nothing
        anon_order = self._place_order(customer_email=None)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", "/api/v1/fulfillments/", {"order": anon_order["id"]}, expect=201)
        self.assertEqual(mail.outbox, [])

    def test_shipment_delivered_notification_and_toggle(self):
        gateway = self.ok("post", "/api/v1/delivery/gateways/", {"name": "Courier", "code": "COURIER"}, expect=201)
        order = self._place_order()
        with self.captureOnCommitCallbacks(execute=True):
            fulfillment = self.ok("post", "/api/v1/fulfillments/", {"order": order["id"]}, expect=201)
        shipment = self.ok("post", "/api/v1/delivery/shipments/", {
            "fulfillment": fulfillment["id"], "delivery_gateway": gateway["id"], "tracking_number": "TRK-1",
        }, expect=201)

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", f"/api/v1/delivery/shipments/{shipment['id']}/events/", {"status": "delivered"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["buyer@example.com"])
        self.assertIn("was delivered", mail.outbox[0].subject)

        # Toggle off -> no delivery email
        self.ok("patch", SETTINGS, {"customer_shipment_delivered": False})
        order2 = self._place_order()
        with self.captureOnCommitCallbacks(execute=True):
            fulfillment2 = self.ok("post", "/api/v1/fulfillments/", {"order": order2["id"]}, expect=201)
        shipment2 = self.ok("post", "/api/v1/delivery/shipments/", {
            "fulfillment": fulfillment2["id"], "delivery_gateway": gateway["id"], "tracking_number": "TRK-2",
        }, expect=201)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.ok("post", f"/api/v1/delivery/shipments/{shipment2['id']}/events/", {"status": "delivered"})
        self.assertEqual(mail.outbox, [])

    def test_receiver_exception_is_swallowed_and_does_not_break_order(self):
        with mock.patch("apps.notifications.services.order_placed", side_effect=RuntimeError("notify crash")):
            order = self._place_order()
        self.assertIsNotNone(order["id"])
        self.assertEqual(mail.outbox, [])

