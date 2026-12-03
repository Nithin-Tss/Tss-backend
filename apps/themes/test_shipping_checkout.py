import hashlib
import json
import re
from decimal import Decimal

from rest_framework.test import APIClient, APITestCase

from apps.core.tests.test_flow import StoreClientMixin
from apps.tenancy.models import ShippingRate, ShippingZone, ShippingZoneLocation, Store

from . import services as theme_services


class StorefrontCheckoutShippingTests(StoreClientMixin, APITestCase):
    """BUG-066: Storefront checkout dynamically computes shipping rates by country/zone and cart weight."""

    def setUp(self):
        self.token, self.store_data = self.sign_up("owner-ship66@example.com", "UK Shipping Shop")
        self.slug = self.store_data["storeSlug"]
        self.store = Store.objects.get(pk=self.store_data["storeId"])
        self.base = f"/s/{self.slug}"
        self.api_base = f"/api/v1/storefront/{self.slug}"
        self.location = self.ok("post", "/api/v1/inventory/locations/", {"name": "Main"}, expect=201)["id"]
        self.product = self.ok(
            "post",
            "/api/v1/catalog/products/",
            {
                "title": "Kettlebell",
                "sku": "KB-066",
                "status": "active",
                "price": "50.00",
                "weight": "1.500",
                "location": self.location,
                "quantity": 10,
            },
            expect=201,
        )
        self.shopper = APIClient()
        self.use(self.token, self.store_data["storeId"])
        self.ok("post", "/api/v1/themes/library/", {"source": "blank", "name": "Main Theme"}, expect=201)

        self.uk_zone = ShippingZone.objects.create(store=self.store, name="UK Zone")
        ShippingZoneLocation.objects.create(store=self.store, zone=self.uk_zone, country="UK")
        self.uk_light = ShippingRate.objects.create(
            store=self.store, zone=self.uk_zone, name="UK Light", min_weight=Decimal("0.000"), max_weight=Decimal("1.000"), price=Decimal("4.00")
        )
        self.uk_heavy = ShippingRate.objects.create(
            store=self.store, zone=self.uk_zone, name="UK Standard", min_weight=Decimal("1.000"), max_weight=Decimal("5.000"), price=Decimal("8.00")
        )

    def _new_cart(self, qty=1, product=None):
        home = self.shopper.get(f"{self.base}/")
        session_id = re.search(r'data-cart-session="([0-9a-f]{32})"', home.content.decode()).group(1)
        resp = self.shopper.post(
            f"{self.api_base}/cart/add",
            data=json.dumps({"product": (product or self.product)["id"], "quantity": qty}),
            content_type="application/json",
            HTTP_X_CART_SESSION=session_id,
        )
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        return session_id

    def _quote(self, session_id, country, state=""):
        return self.shopper.post(
            f"{self.base}/checkout/",
            data=json.dumps({"action": "calculate_shipping", "country": country, "state": state}),
            content_type="application/json",
            HTTP_X_CART_SESSION=session_id,
        )

    def test_checkout_page_renders_shipping_method_section(self):
        session_id = self._new_cart(qty=1)
        resp = self.shopper.get(f"{self.base}/checkout?cart={session_id}")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('id="checkout-shipping-card"', html)
        self.assertIn('id="shipping-rates-list"', html)
        self.assertIn("calculate_shipping", html)
        self.assertIn("refreshShipping", html)

    def test_uk_address_and_switching_to_us_updates_rates_and_blocks_missing_zone(self):
        session_id = self._new_cart(qty=1)  # 1.5 kg total

        # Enter UK shipping address -> £8.00 (1-5 kg band)
        uk_res = self._quote(session_id, "United Kingdom")
        self.assertEqual(uk_res.status_code, 200)
        uk_data = uk_res.json()
        self.assertTrue(uk_data["shipping_available"])
        self.assertEqual(uk_data["shipping_amount"], "8.00")
        self.assertEqual(uk_data["total_amount"], "58.00")
        self.assertEqual([r["id"] for r in uk_data["shipping_rates"]], [str(self.uk_heavy.rate_id)])

        # Change address to US when NO US shipping zone exists -> no shipping rates available
        us_res = self._quote(session_id, "US")
        self.assertEqual(us_res.status_code, 200)
        us_data = us_res.json()
        self.assertFalse(us_data["shipping_available"])
        self.assertEqual(us_data["shipping_rates"], [])
        self.assertIn("No shipping rates", us_data["shipping_message"])

        # Attempting to place an order to US while no US zone exists fails cleanly
        place_us = self.shopper.post(
            f"{self.base}/checkout/",
            data=json.dumps({
                "action": "place_order",
                "email": "buyer@example.com",
                "first_name": "Jane",
                "last_name": "Doe",
                "address1": "100 Main St",
                "city": "New York",
                "state": "NY",
                "postal_code": "10001",
                "country": "US",
                "payment_method": "cod",
            }),
            content_type="application/json",
            HTTP_X_CART_SESSION=session_id,
        )
        self.assertEqual(place_us.status_code, 400)
        self.assertEqual(place_us.json()["field"], "country")

        # Add a US shipping zone & rate -> US returns ONLY matching US zone rate
        us_zone = ShippingZone.objects.create(store=self.store, name="US Zone")
        ShippingZoneLocation.objects.create(store=self.store, zone=us_zone, country="US")
        us_rate = ShippingRate.objects.create(
            store=self.store, zone=us_zone, name="US Standard", min_weight=Decimal("0.000"), max_weight=Decimal("5.000"), price=Decimal("14.00")
        )
        us_res2 = self._quote(session_id, "United States")
        self.assertEqual(us_res2.status_code, 200)
        us_data2 = us_res2.json()
        self.assertTrue(us_data2["shipping_available"])
        self.assertEqual(us_data2["shipping_amount"], "14.00")
        self.assertEqual([r["id"] for r in us_data2["shipping_rates"]], [str(us_rate.rate_id)])

    def test_cart_weight_change_updates_shipping_rate(self):
        light_prod = self.ok(
            "post",
            "/api/v1/catalog/products/",
            {
                "title": "Mug",
                "sku": "MUG-066",
                "status": "active",
                "price": "20.00",
                "weight": "0.500",
                "location": self.location,
                "quantity": 10,
            },
            expect=201,
        )
        session_id = self._new_cart(qty=1, product=light_prod)  # 0.5 kg
        res_light = self._quote(session_id, "UK").json()
        self.assertEqual(res_light["shipping_amount"], "4.00")
        self.assertEqual([r["id"] for r in res_light["shipping_rates"]], [str(self.uk_light.rate_id)])

        # Increase qty to 3 -> 1.5 kg
        add_more = self.shopper.post(
            f"{self.api_base}/cart/add",
            data=json.dumps({"product": light_prod["id"], "quantity": 2}),
            content_type="application/json",
            HTTP_X_CART_SESSION=session_id,
        )
        self.assertEqual(add_more.status_code, 200)
        res_heavy = self._quote(session_id, "UK").json()
        self.assertEqual(res_heavy["shipping_amount"], "8.00")
        self.assertEqual([r["id"] for r in res_heavy["shipping_rates"]], [str(self.uk_heavy.rate_id)])

    def test_starter_revision_67_checkout_upgrades_to_shipping_revision(self):
        self.assertGreaterEqual(theme_services.STARTER_REVISION, 69)
        rev67_digest = "df0479483dcd33c5e95b7084779a96feb3ff76aca97b2aad060b05a9be914f51"
        rev68_digest = "363c637b30d54fa98141afd04a53b0650761f9aafa074aa6ac90ddd30c86ad6f"
        self.assertIn(rev67_digest, theme_services.STARTER_UPGRADES["sections/main-checkout.liquid"])
        self.assertIn(rev68_digest, theme_services.STARTER_UPGRADES["sections/main-checkout.liquid"])
        current = theme_services.starter_files()["sections/main-checkout.liquid"]
        self.assertNotIn(
            hashlib.sha256(current.encode("utf-8")).hexdigest(),
            theme_services.STARTER_UPGRADES["sections/main-checkout.liquid"],
        )

    def test_checkout_renders_searchable_country_dropdown_with_dynamic_countries(self):
        session_id = self._new_cart(qty=1)
        resp = self.shopper.get(f"{self.base}/checkout?cart={session_id}")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        for token in (
            'id="checkout-country-trigger"',
            'id="checkout-country-search"',
            'id="checkout-country-listbox"',
            'id="checkout-countries-json"',
            'aria-describedby="checkout-country-error"',
            'name="country" required',
            "Select a country / region",
        ):
            self.assertIn(token, html)

        match = re.search(r'<script type="application/json" id="checkout-countries-json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(match)
        countries = json.loads(match.group(1))
        self.assertGreaterEqual(len(countries), 200)
        by_code = {c["code"]: c["name"] for c in countries}
        self.assertEqual(by_code["GB"], "United Kingdom")
        self.assertEqual(by_code["US"], "United States")
        self.assertEqual(by_code["IN"], "India")

    def test_empty_country_is_rejected_with_field_error(self):
        session_id = self._new_cart(qty=1)
        resp = self.shopper.post(
            f"{self.base}/checkout/",
            data=json.dumps({
                "action": "place_order",
                "email": "buyer@example.com",
                "first_name": "Jane",
                "last_name": "Doe",
                "address1": "100 Main St",
                "city": "London",
                "state": "Greater London",
                "postal_code": "SW1A 1AA",
                "country": "",
                "phone": "+44 20 7946 0958",
                "payment_method": "cod",
            }),
            content_type="application/json",
            HTTP_X_CART_SESSION=session_id,
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["field"], "country")
        self.assertEqual(resp.json()["error"], "Select a country / region.")

    def test_uk_us_india_country_selection_updates_shipping_and_saves_order_addresses(self):
        from apps.orders.models import Order

        us_zone = ShippingZone.objects.create(store=self.store, name="US Zone")
        ShippingZoneLocation.objects.create(store=self.store, zone=us_zone, country="United States")
        ShippingRate.objects.create(
            store=self.store, zone=us_zone, name="US Standard", min_weight=Decimal("0.000"), max_weight=Decimal("5.000"), price=Decimal("12.00")
        )
        in_zone = ShippingZone.objects.create(store=self.store, name="India Zone")
        ShippingZoneLocation.objects.create(store=self.store, zone=in_zone, country="India")
        ShippingRate.objects.create(
            store=self.store, zone=in_zone, name="India Standard", min_weight=Decimal("0.000"), max_weight=Decimal("5.000"), price=Decimal("5.00")
        )

        scenarios = [
            {
                "input_country": "United Kingdom",
                "expected_country": "United Kingdom",
                "expected_shipping": "8.00",
                "address1": "10 Downing Street",
                "city": "London",
                "state": "Greater London",
                "postal_code": "SW1A 2AA",
                "phone": "+44 20 7946 0958",
                "email": "uk-buyer@example.com",
            },
            {
                "input_country": "United States",
                "expected_country": "United States",
                "expected_shipping": "12.00",
                "address1": "350 Fifth Ave",
                "city": "New York",
                "state": "NY",
                "postal_code": "10118",
                "phone": "+1 212 736 3100",
                "email": "us-buyer@example.com",
            },
            {
                "input_country": "India",
                "expected_country": "India",
                "expected_shipping": "5.00",
                "address1": "14 MG Road",
                "city": "Bengaluru",
                "state": "Karnataka",
                "postal_code": "560001",
                "phone": "+91 80 4000 1234",
                "email": "in-buyer@example.com",
            },
        ]

        for case in scenarios:
            with self.subTest(country=case["input_country"]):
                session_id = self._new_cart(qty=1)
                quote = self._quote(session_id, case["input_country"], state=case["state"])
                self.assertEqual(quote.status_code, 200)
                self.assertEqual(quote.json()["shipping_amount"], case["expected_shipping"])

                order_res = self.shopper.post(
                    f"{self.base}/checkout/",
                    data=json.dumps({
                        "action": "place_order",
                        "email": case["email"],
                        "first_name": "Alex",
                        "last_name": "Tester",
                        "address1": case["address1"],
                        "city": case["city"],
                        "state": case["state"],
                        "postal_code": case["postal_code"],
                        "country": case["input_country"],
                        "phone": case["phone"],
                        "payment_method": "cod",
                    }),
                    content_type="application/json",
                    HTTP_X_CART_SESSION=session_id,
                )
                self.assertEqual(order_res.status_code, 200, order_res.content[:300])
                order_id = order_res.json()["order_id"]
                order = Order.objects.get(pk=order_id)
                self.assertEqual(order.shipping_amount, Decimal(case["expected_shipping"]))
                self.assertEqual(
                    {
                        "city": order.shipping_address["city"],
                        "state": order.shipping_address["state"],
                        "postal_code": order.shipping_address["postal_code"],
                        "country": order.shipping_address["country"],
                        "phone": order.shipping_address["phone"],
                    },
                    {
                        "city": case["city"],
                        "state": case["state"],
                        "postal_code": case["postal_code"],
                        "country": case["expected_country"],
                        "phone": case["phone"],
                    },
                )
