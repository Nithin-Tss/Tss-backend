from unittest.mock import Mock

from rest_framework.test import APIClient

from apps.core.tests.test_rbac import RbacTestBase
from apps.delivery.models import Shipment
from apps.fulfillment import services
from apps.fulfillment.models import Fulfillment, FulfillmentItem
from apps.inventory.models import InventoryHistory, InventoryItem
from apps.orders.models import Order


class FulfillmentApiTests(RbacTestBase):
    def setUp(self):
        super().setUp()
        self.product = self.make_product("Linen Shirt", sku="LS-1")
        self.variant = self.product["variants"][0]["id"]
        self.warehouse = self.ok(
            "post", "/api/v1/inventory/locations/", {"name": "Warehouse"}, expect=201
        )["id"]
        self.set_stock(self.variant, 10)

    def make_product(self, title, sku, price="25"):
        return self.ok(
            "post",
            "/api/v1/catalog/products/",
            {"title": title, "status": "active", "price": price, "sku": sku},
            expect=201,
        )

    def set_stock(self, variant_id, available):
        self.ok(
            "post",
            "/api/v1/inventory/items/set/",
            {"variant": variant_id, "location": self.warehouse, "available": available},
        )

    def place_order(self, items=None, quantity=3, **extra):
        payload = items or [{"product": self.product["id"], "quantity": quantity}]
        return self.ok("post", "/api/v1/orders/", {"items": payload, **extra}, expect=201)

    def test_create_fulfillment_saves_records_updates_inventory_and_emits_signal(self):
        order = self.place_order(quantity=3, delivery_method="standard")
        self.assertEqual(self.stock(self.variant), {"available": 7, "committed": 3, "on_hand": 10})

        listener = Mock()
        services.order_fulfilled.connect(listener)
        self.addCleanup(lambda: services.order_fulfilled.disconnect(listener))

        with self.captureOnCommitCallbacks(execute=True):
            created = self.ok(
                "post",
                "/api/v1/fulfillments/",
                {
                    "order": order["id"],
                    "delivery_method": "express",
                    "carrier": " BlueDart ",
                    "tracking_number": " BD-100 ",
                    "tracking_url": " https://track.test/BD-100 ",
                },
                expect=201,
            )

        self.assertEqual(created["order"], order["id"])
        self.assertEqual(created["order_number"], order["order_number"])
        self.assertEqual(created["status"], "fulfilled")
        self.assertEqual(created["delivery_method"], "express")
        self.assertEqual(len(created["items"]), 1)
        self.assertEqual(created["items"][0]["order_item"], order["items"][0]["id"])
        self.assertEqual(created["items"][0]["quantity"], 3)
        self.assertEqual(
            created["tracking"],
            {
                "carrier": "BlueDart",
                "tracking_number": "BD-100",
                "tracking_url": "https://track.test/BD-100",
            },
        )

        fulfillment = Fulfillment.objects.get(pk=created["id"])
        item = FulfillmentItem.objects.get(fulfillment=fulfillment)
        self.assertEqual(str(item.order_item_id), order["items"][0]["id"])
        self.assertEqual(item.quantity, 3)

        order_obj = Order.objects.get(pk=order["id"])
        self.assertEqual(order_obj.fulfillment_status, "fulfilled")
        self.assertNotIn("fulfillment_tracking", order_obj.metadata or {})
        shipment = Shipment.objects.get(fulfillment=fulfillment)
        self.assertEqual(shipment.delivery_gateway.provider, "manual")
        self.assertEqual(shipment.tracking_number, "BD-100")
        self.assertEqual(shipment.tracking_url, "https://track.test/BD-100")
        self.assertEqual(shipment.metadata["carrier"], "BlueDart")

        self.assertEqual(self.stock(self.variant), {"available": 7, "committed": 0, "on_hand": 7})
        inv_item = InventoryItem.objects.get(variant_id=self.variant, location_id=self.warehouse)
        self.assertEqual((inv_item.available, inv_item.committed, inv_item.on_hand), (7, 0, 7))
        history = InventoryHistory.objects.filter(
            reason="order_fulfilled", reference_id=order["id"]
        )
        self.assertEqual(history.count(), 1)
        self.assertEqual(history.first().committed_change, -3)

        listener.assert_called_once()
        self.assertEqual(listener.call_args.kwargs["fulfillment"].pk, fulfillment.pk)

        listed = self.ok("get", f"/api/v1/fulfillments/?order={order['id']}")
        self.assertEqual([row["id"] for row in listed], [created["id"]])
        detail = self.ok("get", f"/api/v1/fulfillments/{created['id']}/")
        self.assertEqual(detail["id"], created["id"])

        self.assertEqual(
            self.client.patch(f"/api/v1/fulfillments/{created['id']}/", {}, format="json").status_code,
            405,
        )
        self.assertEqual(
            self.client.delete(f"/api/v1/fulfillments/{created['id']}/").status_code, 405
        )

    def test_partial_fulfillment_updates_status_and_allows_fulfilling_remainder(self):
        order = self.place_order(quantity=5)
        item_id = order["items"][0]["id"]

        first = self.ok(
            "post",
            "/api/v1/fulfillments/",
            {"order": order["id"], "items": [{"order_item": item_id, "quantity": 2}]},
            expect=201,
        )

        self.assertEqual(len(first["items"]), 1)
        self.assertEqual(first["items"][0]["quantity"], 2)

        order_obj = Order.objects.get(pk=order["id"])
        self.assertEqual(order_obj.fulfillment_status, "partial")
        self.assertEqual(self.stock(self.variant), {"available": 5, "committed": 3, "on_hand": 8})
        remaining = services.remaining(order_obj)
        self.assertEqual({str(k.pk): v for k, v in remaining.items()}, {item_id: 3})

        second = self.ok("post", "/api/v1/fulfillments/", {"order": order["id"]}, expect=201)
        self.assertEqual(len(second["items"]), 1)
        self.assertEqual(second["items"][0]["quantity"], 3)

        order_obj.refresh_from_db()
        self.assertEqual(order_obj.fulfillment_status, "fulfilled")
        self.assertEqual(Fulfillment.objects.filter(order=order_obj).count(), 2)
        self.assertEqual(
            list(
                FulfillmentItem.objects.filter(fulfillment__order=order_obj)
                .order_by("created_at")
                .values_list("quantity", flat=True)
            ),
            [2, 3],
        )
        self.assertEqual(self.stock(self.variant), {"available": 5, "committed": 0, "on_hand": 5})
        self.assertEqual(services.remaining(order_obj), {})

    def test_partial_fulfillment_across_multiple_order_items(self):
        hat = self.make_product("Sun Hat", sku="SH-1", price="15")
        hat_variant = hat["variants"][0]["id"]
        self.set_stock(hat_variant, 6)

        order = self.place_order(
            items=[
                {"product": self.product["id"], "quantity": 2},
                {"product": hat["id"], "quantity": 3},
            ]
        )
        items_by_product = {line["product"]: line["id"] for line in order["items"]}

        self.ok(
            "post",
            "/api/v1/fulfillments/",
            {
                "order": order["id"],
                "items": [{"order_item": items_by_product[self.product["id"]], "quantity": 1}],
            },
            expect=201,
        )

        order_obj = Order.objects.get(pk=order["id"])
        self.assertEqual(order_obj.fulfillment_status, "partial")
        self.assertEqual(self.stock(self.variant), {"available": 8, "committed": 1, "on_hand": 9})
        self.assertEqual(self.stock(hat_variant), {"available": 3, "committed": 3, "on_hand": 6})

    def test_rejects_over_fulfillment_before_and_after_partial_without_mutating_state(self):
        order = self.place_order(quantity=3)
        item_id = order["items"][0]["id"]

        r = self.client.post(
            "/api/v1/fulfillments/",
            {"order": order["id"], "items": [{"order_item": item_id, "quantity": 4}]},
            format="json",
        )
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("Only 3 of", str(r.json()))
        self.assertEqual(Fulfillment.objects.filter(order_id=order["id"]).count(), 0)
        self.assertEqual(FulfillmentItem.objects.count(), 0)
        self.assertEqual(Order.objects.get(pk=order["id"]).fulfillment_status, "unfulfilled")
        self.assertEqual(self.stock(self.variant), {"available": 7, "committed": 3, "on_hand": 10})

        self.ok(
            "post",
            "/api/v1/fulfillments/",
            {"order": order["id"], "items": [{"order_item": item_id, "quantity": 2}]},
            expect=201,
        )

        r2 = self.client.post(
            "/api/v1/fulfillments/",
            {"order": order["id"], "items": [{"order_item": item_id, "quantity": 2}]},
            format="json",
        )
        self.assertEqual(r2.status_code, 400, r2.content)
        self.assertIn("Only 1 of", str(r2.json()))
        self.assertEqual(Fulfillment.objects.filter(order_id=order["id"]).count(), 1)
        self.assertEqual(FulfillmentItem.objects.count(), 1)
        self.assertEqual(Order.objects.get(pk=order["id"]).fulfillment_status, "partial")
        self.assertEqual(self.stock(self.variant), {"available": 7, "committed": 1, "on_hand": 8})

        self.ok("post", "/api/v1/fulfillments/", {"order": order["id"]}, expect=201)
        r3 = self.client.post("/api/v1/fulfillments/", {"order": order["id"]}, format="json")
        self.assertEqual(r3.status_code, 400, r3.content)
        self.assertIn("already fulfilled", str(r3.json()))
        self.assertEqual(Fulfillment.objects.filter(order_id=order["id"]).count(), 2)

    def test_rejects_invalid_quantities_and_cancelled_or_stock_released_orders(self):
        order = self.place_order(quantity=2)
        item_id = order["items"][0]["id"]

        bad_qty = self.client.post(
            "/api/v1/fulfillments/",
            {"order": order["id"], "items": [{"order_item": item_id, "quantity": 0}]},
            format="json",
        )
        self.assertEqual(bad_qty.status_code, 400, bad_qty.content)
        self.assertFalse(Fulfillment.objects.exists())

        self.ok("post", f"/api/v1/orders/{order['id']}/cancel/")
        cancelled_res = self.client.post(
            "/api/v1/fulfillments/", {"order": order["id"]}, format="json"
        )
        self.assertEqual(cancelled_res.status_code, 400, cancelled_res.content)
        self.assertIn("cancelled", str(cancelled_res.json()))
        self.assertFalse(Fulfillment.objects.exists())

        released_order = self.place_order(quantity=1)
        Order.objects.filter(pk=released_order["id"]).update(metadata={"stock_released": True})
        released_res = self.client.post(
            "/api/v1/fulfillments/", {"order": released_order["id"]}, format="json"
        )
        self.assertEqual(released_res.status_code, 400, released_res.content)
        self.assertIn("stock was put back", str(released_res.json()))
        self.assertFalse(Fulfillment.objects.exists())

    def test_rejects_order_item_belonging_to_another_order(self):
        order_a = self.place_order(quantity=2)
        order_b = self.place_order(quantity=2)

        r = self.client.post(
            "/api/v1/fulfillments/",
            {
                "order": order_a["id"],
                "items": [{"order_item": order_b["items"][0]["id"], "quantity": 1}],
            },
            format="json",
        )
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("not in this order", str(r.json()))
        self.assertFalse(Fulfillment.objects.exists())
        self.assertFalse(FulfillmentItem.objects.exists())
        self.assertEqual(Order.objects.get(pk=order_a["id"]).fulfillment_status, "unfulfilled")
        self.assertEqual(Order.objects.get(pk=order_b["id"]).fulfillment_status, "unfulfilled")
        self.assertEqual(self.stock(self.variant), {"available": 6, "committed": 4, "on_hand": 10})

    def test_permission_checks_and_cross_store_isolation(self):
        order = self.place_order(quantity=2)

        # Unauthenticated and missing store header
        anon = APIClient()
        self.assertEqual(
            anon.post(
                "/api/v1/fulfillments/",
                {"order": order["id"]},
                format="json",
                HTTP_X_STORE_ID=self.store_id,
            ).status_code,
            401,
        )
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.owner_token}")
        self.assertEqual(self.client.get("/api/v1/fulfillments/").status_code, 400)

        # Staff member without roles
        self.as_owner()
        self.staff("nobody@example.com")
        self.ok("get", "/api/v1/fulfillments/", expect=403)
        self.ok("post", "/api/v1/fulfillments/", {"order": order["id"]}, expect=403)
        self.assertFalse(Fulfillment.objects.exists())

        # Staff member with customer_support (orders perm, no fulfillment.manage)
        self.as_owner()
        self.staff("support@example.com", "customer_support")
        self.ok("get", "/api/v1/fulfillments/", expect=403)
        self.ok("post", "/api/v1/fulfillments/", {"order": order["id"]}, expect=403)
        self.assertFalse(Fulfillment.objects.exists())

        # Custom view-only role: GET allowed, POST denied
        self.as_owner()
        self.roles["Fulfillment viewer"] = self.ok(
            "post",
            "/api/v1/roles/",
            {"name": "Fulfillment viewer", "permissions": ["fulfillment.view"]},
            expect=201,
        )
        self.staff("viewer@example.com", "Fulfillment viewer")
        self.ok("get", "/api/v1/fulfillments/", expect=200)
        self.ok("post", "/api/v1/fulfillments/", {"order": order["id"]}, expect=403)
        self.assertFalse(Fulfillment.objects.exists())

        # Built-in shipping_coordinator has fulfillment.manage + orders.view
        self.as_owner()
        self.staff("ship@example.com", "shipping_coordinator")
        created = self.ok("post", "/api/v1/fulfillments/", {"order": order["id"]}, expect=201)
        self.assertEqual(Fulfillment.objects.count(), 1)

        # Separate store cannot view or fulfill Store A records
        other_token, other_store = self.sign_up("other-store@example.com", "Other Store")
        self.use(other_token, other_store["storeId"])
        self.assertEqual(self.ok("get", "/api/v1/fulfillments/"), [])
        self.ok("get", f"/api/v1/fulfillments/{created['id']}/", expect=404)
        self.ok("post", "/api/v1/fulfillments/", {"order": order["id"]}, expect=400)
