import hashlib
import json
import re
import uuid

from rest_framework.test import APIClient, APITestCase

from apps.commerce import services as commerce_services
from apps.commerce.models import Cart
from apps.core.tests.test_flow import StoreClientMixin
from apps.orders.models import Order
from apps.payments import services as payment_services
from apps.payments.models import Payment
from apps.tenancy.models import Store

from . import services as theme_services


class OrderConfirmationPaymentStatusTests(StoreClientMixin, APITestCase):
    """BUG-061: Order confirmation displays real payment status and Amount due vs Total paid."""

    def setUp(self):
        self.token, self.store = self.sign_up("owner-confirm@example.com", "Confirmation Store")
        self.slug = self.store["storeSlug"]
        self.base = f"/s/{self.slug}"
        self.api_base = f"/api/v1/storefront/{self.slug}"
        self.location = self.ok("post", "/api/v1/inventory/locations/", {"name": "Main"}, expect=201)["id"]
        self.product = self.ok(
            "post",
            "/api/v1/catalog/products/",
            {
                "title": "Minimalist Lamp",
                "sku": "LAMP-61",
                "status": "active",
                "price": "60.00",
                "location": self.location,
                "quantity": 10,
            },
            expect=201,
        )
        self.shopper = APIClient()
        self.use(self.token, self.store["storeId"])
        self.ok("post", "/api/v1/themes/library/", {"source": "blank", "name": "Main Theme"}, expect=201)

    def _new_cart_with_lamp(self, session_id=None, quantity=1):
        if session_id is None:
            home = self.shopper.get(f"{self.base}/")
            session_id = re.search(r'data-cart-session="([0-9a-f]{32})"', home.content.decode()).group(1)
        resp = self.shopper.post(
            f"{self.api_base}/cart/add",
            data=json.dumps({"product": self.product["id"], "quantity": quantity}),
            content_type="application/json",
            HTTP_X_CART_SESSION=session_id,
        )
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        return session_id

    def test_cod_order_confirmation_shows_amount_due_and_pending_not_total_paid(self):
        session_id = self._new_cart_with_lamp()
        post = self.shopper.post(
            f"{self.base}/checkout?cart={session_id}",
            data={
                "email": "cod-buyer@example.com",
                "first_name": "Cod",
                "last_name": "Buyer",
                "phone": "555-0199",
                "address_line_1": "10 Main St",
                "city": "Chennai",
                "state": "TN",
                "postal_code": "600001",
                "country": "India",
                "payment_method": "cod",
            },
        )
        self.assertEqual(post.status_code, 302)
        order = Order.objects.get(customer__email="cod-buyer@example.com")

        conf_html = self.shopper.get(post.url).content.decode()
        self.assertIn(f"Order #{order.order_number}", conf_html)
        self.assertIn("Cod Buyer", conf_html)
        self.assertIn("10 Main St", conf_html)
        self.assertIn("Minimalist Lamp", conf_html)
        self.assertIn("<strong>Payment method:</strong> COD", conf_html)
        self.assertIn("<strong>Payment status:</strong> Pending", conf_html)
        self.assertIn("<strong>Amount due:</strong>", conf_html)
        self.assertIn(f"{order.total}", conf_html)
        self.assertNotIn("Total paid", conf_html)

        # Once COD payment is captured on delivery, confirmation updates to Total paid / Paid
        payment = Payment.objects.get(order=order, provider="cod")
        payment_services.capture_payment(payment, reference="CASH-1")
        paid_html = self.shopper.get(post.url).content.decode()
        self.assertIn("<strong>Payment status:</strong> Paid", paid_html)
        self.assertIn("<strong>Total paid:</strong>", paid_html)
        self.assertIn(f"{order.total}", paid_html)
        self.assertNotIn("Amount due", paid_html)

    def test_online_paid_and_unpaid_order_confirmation_respects_real_payment_status(self):
        store = Store.objects.get(store_id=self.store["storeId"])

        # 1. Paid online order (captured Stripe payment) shows Total paid and Paid
        sess_paid = uuid.uuid4().hex
        self._new_cart_with_lamp(session_id=sess_paid)
        cart_paid = Cart.objects.get(store=store, session_id=sess_paid, status=commerce_services.CART_OPEN)
        checkout_paid = commerce_services.start_checkout(
            cart_paid,
            email="paid-online@example.com",
            shipping_address={
                "first_name": "Paid",
                "last_name": "Online",
                "address1": "20 River Rd",
                "city": "Chennai",
                "state": "TN",
                "postal_code": "600001",
                "country": "India",
            },
        )
        paid_order = commerce_services._place_order(checkout_paid, payment_method="stripe", payment_reference="pi_paid_1")
        paid_html = self.shopper.get(f"{self.base}/checkout/order/{paid_order.pk}/").content.decode()
        self.assertIn("<strong>Payment method:</strong> STRIPE", paid_html)
        self.assertIn("<strong>Payment status:</strong> Paid", paid_html)
        self.assertIn("<strong>Total paid:</strong>", paid_html)
        self.assertIn(f"{paid_order.total}", paid_html)
        self.assertNotIn("Amount due", paid_html)

        # 2. Unpaid online order (pending payment) shows Amount due and Pending, not Total paid
        sess_unpaid = uuid.uuid4().hex
        self._new_cart_with_lamp(session_id=sess_unpaid)
        cart_unpaid = Cart.objects.get(store=store, session_id=sess_unpaid, status=commerce_services.CART_OPEN)
        checkout_unpaid = commerce_services.start_checkout(
            cart_unpaid,
            email="unpaid-online@example.com",
            shipping_address={
                "first_name": "Unpaid",
                "last_name": "Online",
                "address1": "30 Lake Rd",
                "city": "Chennai",
                "state": "TN",
                "postal_code": "600001",
                "country": "India",
            },
        )
        unpaid_order = commerce_services._place_order(checkout_unpaid, payment_method="cod")
        checkout_unpaid.refresh_from_db()
        checkout_unpaid.metadata = {**(checkout_unpaid.metadata or {}), "payment_method": "stripe"}
        checkout_unpaid.save(update_fields=["metadata"])
        Payment.objects.filter(order=unpaid_order).update(provider="stripe", status=payment_services.PENDING)

        unpaid_html = self.shopper.get(f"{self.base}/checkout/order/{unpaid_order.pk}/").content.decode()
        self.assertIn("<strong>Payment method:</strong> STRIPE", unpaid_html)
        self.assertIn("<strong>Payment status:</strong> Pending", unpaid_html)
        self.assertIn("<strong>Amount due:</strong>", unpaid_html)
        self.assertIn(f"{unpaid_order.total}", unpaid_html)
        self.assertNotIn("Total paid", unpaid_html)

    def test_partially_paid_and_refunded_order_confirmation(self):
        from decimal import Decimal

        store = Store.objects.get(store_id=self.store["storeId"])

        # 4. Partially paid (20.00 captured, remaining 40.00 pending COD)
        sess_partial = uuid.uuid4().hex
        self._new_cart_with_lamp(session_id=sess_partial)
        cart_partial = Cart.objects.get(store=store, session_id=sess_partial, status=commerce_services.CART_OPEN)
        checkout_partial = commerce_services.start_checkout(
            cart_partial,
            email="partial@example.com",
            shipping_address={
                "first_name": "Part",
                "last_name": "Pay",
                "address1": "40 Oak St",
                "city": "Chennai",
                "state": "TN",
                "postal_code": "600001",
                "country": "India",
            },
        )
        partial_order = commerce_services._place_order(checkout_partial, payment_method="cod")
        Payment.objects.filter(order=partial_order).update(amount=Decimal("40.00"))
        Payment.objects.create(
            store=store, order=partial_order, currency=store.currency,
            amount=Decimal("20.00"), status=payment_services.CAPTURED, provider="gift_card", is_deleted=False,
        )
        partial_html = self.shopper.get(f"{self.base}/checkout/order/{partial_order.pk}/").content.decode()
        self.assertIn("<strong>Payment status:</strong> Partially paid", partial_html)
        self.assertIn("<strong>Total paid:</strong>", partial_html)
        self.assertIn("20.00", partial_html)
        self.assertIn("<strong>Amount due:</strong>", partial_html)
        self.assertIn("40.00", partial_html)

        # 5. Refunded & partially refunded orders do not show a false Amount due
        sess_ref = uuid.uuid4().hex
        self._new_cart_with_lamp(session_id=sess_ref)
        cart_ref = Cart.objects.get(store=store, session_id=sess_ref, status=commerce_services.CART_OPEN)
        checkout_ref = commerce_services.start_checkout(
            cart_ref,
            email="refund@example.com",
            shipping_address={
                "first_name": "Ref",
                "last_name": "Order",
                "address1": "50 Pine St",
                "city": "Chennai",
                "state": "TN",
                "postal_code": "600001",
                "country": "India",
            },
        )
        refund_order = commerce_services._place_order(checkout_ref, payment_method="stripe", payment_reference="pi_ref_1")
        stripe_pay = Payment.objects.get(order=refund_order, provider="stripe")
        payment_services.record_external_refund(stripe_pay, Decimal("20.00"), reason="partial")
        part_ref_html = self.shopper.get(f"{self.base}/checkout/order/{refund_order.pk}/").content.decode()
        self.assertIn("<strong>Payment status:</strong> Partially refunded", part_ref_html)
        self.assertIn("<strong>Total paid:</strong>", part_ref_html)
        self.assertIn("40.00", part_ref_html)
        self.assertNotIn("Amount due", part_ref_html)

        payment_services.record_external_refund(stripe_pay, Decimal("60.00"), reason="full")
        full_ref_html = self.shopper.get(f"{self.base}/checkout/order/{refund_order.pk}/").content.decode()
        self.assertIn("<strong>Payment status:</strong> Refunded", full_ref_html)
        self.assertNotIn("Amount due", full_ref_html)
        self.assertNotIn("Total paid", full_ref_html)

    def test_previous_starter_checkout_upgrades_and_custom_checkout_is_preserved(self):
        from apps.themes.models import ThemeFile

        for digest in (
            "27817a7316ee638fa5356ac74afc42924204032e72f4155da62b87ea3e05a7d2",
            "4f4f1beade06bd5ac263dbbf24d5560abe3e6830f89ee988f0e761131696266e",
            "8e81bd0249df3414a58b4218d6787da01c4872ef9e909441521d82c935f551a7",
        ):
            self.assertIn(digest, theme_services.STARTER_UPGRADES["sections/main-checkout.liquid"])
        self.assertGreaterEqual(theme_services.STARTER_REVISION, 67)
        current = theme_services.starter_files()["sections/main-checkout.liquid"]
        self.assertNotIn(
            hashlib.sha256(current.encode("utf-8")).hexdigest(),
            theme_services.STARTER_UPGRADES["sections/main-checkout.liquid"],
        )

        # Simulate a theme at revision 66 with the rev-66 starter file -> upgrades cleanly to rev 67
        store = Store.objects.get(store_id=self.store["storeId"])
        st = theme_services.get_store_theme(store)
        rev66_text = current.replace(
            "        {%- elsif pay_status == 'partially_paid' -%}\n"
            "          <div><strong>Total paid:</strong> {{ cur }}{{ order.total_paid | default: '0.00' }}</div>\n"
            "          <div><strong>Amount due:</strong> {{ cur }}{{ order.amount_due | default: order.total }}</div>\n"
            "        {%- elsif pay_status == 'partially_refunded' -%}\n"
            "          <div><strong>Total paid:</strong> {{ cur }}{{ order.total_paid | default: '0.00' }}</div>\n"
            "          <div><strong>Order total:</strong> {{ cur }}{{ order.total }}</div>",
            "        {%- elsif pay_status == 'partially_paid' or pay_status == 'partially_refunded' -%}\n"
            "          <div><strong>Total paid:</strong> {{ cur }}{{ order.total_paid | default: '0.00' }}</div>\n"
            "          <div><strong>Amount due:</strong> {{ cur }}{{ order.amount_due | default: order.total }}</div>",
        )
        rev66_digest = hashlib.sha256(rev66_text.encode("utf-8")).hexdigest()
        ThemeFile.objects.filter(theme=st.theme, file_path="sections/main-checkout.liquid").update(content=rev66_text)
        st.theme.theme_data = {**(st.theme.theme_data or {}), "starter_revision": 66}
        st.theme.save(update_fields=["theme_data"])
        theme_services._files_cache.pop(st.theme_id, None)
        theme_services._prepared.clear()
        theme_services.STARTER_UPGRADES["sections/main-checkout.liquid"].add(rev66_digest)
        try:
            reupgraded = theme_services.get_store_theme(store)
        finally:
            theme_services.STARTER_UPGRADES["sections/main-checkout.liquid"].discard(rev66_digest)
        self.assertEqual(reupgraded.theme.theme_data["starter_revision"], theme_services.STARTER_REVISION)
        self.assertEqual(
            ThemeFile.objects.get(theme=reupgraded.theme, file_path="sections/main-checkout.liquid").content,
            current,
        )

        # Custom merchant edit to sections/main-checkout.liquid is preserved across starter upgrades
        custom_checkout = current.replace("Thank you for your order!", "Merchant Custom Thank You!")
        ThemeFile.objects.filter(theme=st.theme, file_path="sections/main-checkout.liquid").update(content=custom_checkout)
        st.theme.theme_data = {**(st.theme.theme_data or {}), "starter_revision": 60}
        st.theme.save(update_fields=["theme_data"])
        theme_services._files_cache.pop(st.theme_id, None)
        theme_services._prepared.clear()
        upgraded = theme_services.get_store_theme(store)
        self.assertEqual(upgraded.theme.theme_data["starter_revision"], theme_services.STARTER_REVISION)
        kept = ThemeFile.objects.get(theme=upgraded.theme, file_path="sections/main-checkout.liquid").content
        self.assertIn("Merchant Custom Thank You!", kept)
