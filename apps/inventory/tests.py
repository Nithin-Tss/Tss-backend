"""
Inventory API tests.

    python manage.py test apps.inventory --settings=config.test_settings
"""
import uuid
import copy
import unittest
from unittest import mock

from django.db import connection, transaction
from rest_framework.test import APITestCase

from apps.catalog.models import ProductVariant
from apps.core.tests.test_flow import StoreClientMixin
from apps.inventory.models import Transfer
from apps.inventory.views import TransferViewSet

ITEMS = "/api/v1/inventory/items/"


class InventoryTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.sign_up("stock@example.com", "Stock Store")
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Tee", "status": "active", "price": "500", "sku": "TEE-1",
        }, expect=201)
        self.product = product["id"]
        self.variant = product["variants"][0]["id"]
        self.warehouse = self.ok("post", "/api/v1/inventory/locations/", {"name": "Warehouse"}, expect=201)["id"]

    def set_stock(self, available, location=None):
        return self.ok("post", f"{ITEMS}set/", {
            "variant": self.variant, "location": location or self.warehouse, "available": available,
        })

    def test_set_creates_and_updates_stock(self):
        row = self.set_stock(10)
        self.assertEqual((row["available"], row["on_hand"], row["committed"]), (10, 10, 0))
        self.assertEqual(row["sku"], "TEE-1")
        self.assertEqual(row["product"], self.product)

        row = self.set_stock(4)
        self.assertEqual((row["available"], row["on_hand"]), (4, 4))
        self.assertEqual(len(self.ok("get", ITEMS)), 1)  # updated in place, not duplicated

    def test_list_filters_and_retrieve(self):
        row = self.set_stock(3)
        other = self.ok("post", "/api/v1/inventory/locations/", {"name": "Shop"}, expect=201)["id"]
        self.set_stock(2, location=other)

        self.assertEqual(len(self.ok("get", f"{ITEMS}?variant={self.variant}")), 2)
        self.assertEqual(len(self.ok("get", f"{ITEMS}?location={other}")), 1)
        self.assertEqual(len(self.ok("get", f"{ITEMS}?product={self.product}")), 2)
        self.assertEqual(self.ok("get", f"{ITEMS}{row['id']}/")["available"], 3)

    def test_adjust_adds_and_removes(self):
        self.set_stock(5)
        row = self.ok("post", f"{ITEMS}adjust/", {
            "variant": self.variant, "location": self.warehouse, "delta": 7,
        })
        self.assertEqual((row["available"], row["on_hand"]), (12, 12))
        row = self.ok("post", f"{ITEMS}adjust/", {
            "variant": self.variant, "location": self.warehouse, "delta": -2,
        })
        self.assertEqual(row["available"], 10)

    def test_invalid_quantities_are_rejected(self):
        self.set_stock(5)
        base = {"variant": self.variant, "location": self.warehouse}
        self.ok("post", f"{ITEMS}set/", {**base, "available": -1}, expect=400)
        non_integer = self.client.post(f"{ITEMS}set/", {**base, "available": "lots"}, format="json")
        self.assertEqual(non_integer.status_code, 400)
        self.assertIn("available", str(non_integer.json()).lower())
        self.ok("post", f"{ITEMS}adjust/", {**base, "delta": -6}, expect=400)  # more than available
        self.ok("post", f"{ITEMS}adjust/", {**base, "delta": 0}, expect=400)
        self.ok("post", f"{ITEMS}adjust/", {**base, "available": 5, "delta": 1}, expect=400)
        self.ok("post", f"{ITEMS}set/", base, expect=400)  # quantity missing
        self.assertEqual(self.ok("get", ITEMS)[0]["available"], 5)  # nothing changed

    def test_missing_variant_or_location_is_rejected(self):
        ghost = str(uuid.uuid4())
        self.ok("post", f"{ITEMS}set/", {
            "variant": ghost, "location": self.warehouse, "available": 1,
        }, expect=400)
        self.ok("post", f"{ITEMS}set/", {
            "variant": self.variant, "location": ghost, "available": 1,
        }, expect=400)
        self.ok("post", f"{ITEMS}set/", {"location": self.warehouse, "available": 1}, expect=400)
        self.ok("get", f"{ITEMS}{ghost}/", expect=404)

    def test_stock_cannot_be_edited_directly(self):
        row = self.set_stock(5)
        self.ok("post", ITEMS, {"variant": self.variant, "location": self.warehouse}, expect=400)
        self.ok("put", f"{ITEMS}{row['id']}/", {"available": 99}, expect=405)
        self.ok("delete", f"{ITEMS}{row['id']}/", expect=405)

    def test_other_stores_cannot_see_or_use_this_stock(self):
        row = self.set_stock(5)
        self.sign_up("rival@example.com", "Rival Store")
        self.assertEqual(self.ok("get", ITEMS), [])
        self.ok("get", f"{ITEMS}{row['id']}/", expect=404)
        self.ok("post", f"{ITEMS}set/", {
            "variant": self.variant, "location": self.warehouse, "available": 1,
        }, expect=400)

    def availability(self, expect=200, **params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return self.ok("get", f"{ITEMS}availability/?{query}", expect=expect)

    def test_availability_status_boundaries(self):
        for quantity, status, in_stock in (
            (0, "OUT_OF_STOCK", False), (1, "LOW_STOCK", True), (5, "LOW_STOCK", True),
            (6, "IN_STOCK", True), (50, "IN_STOCK", True),
        ):
            self.set_stock(quantity)
            body = self.availability(variant=self.variant)
            self.assertEqual((body["quantity"], body["status"], body["inStock"]), (quantity, status, in_stock))
            self.assertEqual(
                body["variants"],
                [{
                    "variantId": self.variant, "tracked": True, "inStock": in_stock,
                    "quantity": quantity, "status": status, "continueSelling": False,
                }],
            )

    def test_availability_sums_locations_and_filters_by_location(self):
        shop = self.ok("post", "/api/v1/inventory/locations/", {"name": "Shop"}, expect=201)["id"]
        self.set_stock(2)
        self.set_stock(3, location=shop)

        body = self.availability(variant=self.variant)
        self.assertEqual((body["quantity"], body["status"]), (5, "LOW_STOCK"))
        self.assertEqual(len(body["variants"]), 1)

        body = self.availability(variant=self.variant, location=shop)
        self.assertEqual((body["quantity"], body["status"]), (3, "LOW_STOCK"))

    def test_availability_by_product_lists_each_variant(self):
        self.set_stock(4)
        body = self.availability(product=self.product)
        self.assertEqual(body["quantity"], 4)
        self.assertEqual([v["variantId"] for v in body["variants"]], [self.variant])

    def test_availability_reflects_adjustments(self):
        self.set_stock(10)
        self.assertEqual(self.availability(variant=self.variant)["status"], "IN_STOCK")
        self.ok("post", f"{ITEMS}adjust/", {"variant": self.variant, "location": self.warehouse, "delta": -7})
        body = self.availability(variant=self.variant)
        self.assertEqual((body["quantity"], body["status"]), (3, "LOW_STOCK"))
        self.ok("post", f"{ITEMS}adjust/", {"variant": self.variant, "location": self.warehouse, "delta": -3})
        body = self.availability(variant=self.variant)
        self.assertEqual((body["quantity"], body["status"], body["inStock"]), (0, "OUT_OF_STOCK", False))

    def test_availability_bad_requests(self):
        self.set_stock(5)
        self.availability(expect=400)  # neither variant nor product
        self.availability(location=self.warehouse, expect=400)
        self.availability(variant="not-a-uuid", expect=400)
        self.availability(product="nope", expect=400)
        self.availability(variant=self.variant, location="nope", expect=400)
        body = self.availability(variant=str(uuid.uuid4()), expect=404)
        self.assertEqual(body["detail"], "No inventory found.")

    def test_availability_untracked_variant_is_in_stock(self):
        # no stock rows at all: orders never block it, so it is not "not found"
        body = self.availability(variant=self.variant)
        self.assertEqual((body["tracked"], body["inStock"], body["quantity"], body["status"]),
                         (False, True, None, "IN_STOCK"))
        self.assertEqual(body["variants"][0]["tracked"], False)
        self.assertEqual(body["variants"][0]["quantity"], None)

    def test_availability_continue_selling_keeps_real_quantity(self):
        ProductVariant.objects.filter(pk=self.variant).update(continue_selling=True)
        self.set_stock(0)
        body = self.availability(variant=self.variant)
        self.assertEqual((body["quantity"], body["status"], body["inStock"]), (0, "OUT_OF_STOCK", True))
        self.assertEqual(
            (body["variants"][0]["tracked"], body["variants"][0]["continueSelling"]), (True, True),
        )

        self.set_stock(3)
        body = self.availability(variant=self.variant)
        self.assertEqual((body["quantity"], body["status"], body["inStock"]), (3, "LOW_STOCK", True))

    def test_availability_quantity_is_clamped_when_sold_past_zero(self):
        ProductVariant.objects.filter(pk=self.variant).update(continue_selling=True)
        self.set_stock(0)
        self.ok("post", f"{ITEMS}adjust/", {"variant": self.variant, "location": self.warehouse, "delta": -2})
        body = self.availability(variant=self.variant)
        self.assertEqual((body["quantity"], body["inStock"]), (0, True))

    def test_availability_location_filter_on_a_tracked_variant_without_a_row_there(self):
        shop = self.ok("post", "/api/v1/inventory/locations/", {"name": "Shop"}, expect=201)["id"]
        self.set_stock(8)
        body = self.availability(variant=self.variant, location=shop)
        self.assertEqual((body["tracked"], body["quantity"], body["status"], body["inStock"]),
                         (True, 0, "OUT_OF_STOCK", False))

    def test_availability_by_product_covers_every_variant(self):
        extra = ProductVariant.objects.create(product_id=self.product, sku="TEE-2", price="500").pk
        self.set_stock(0)  # TEE-1 tracked and sold out, TEE-2 not tracked
        body = self.availability(product=self.product)
        by_id = {v["variantId"]: v for v in body["variants"]}
        self.assertEqual(set(by_id), {self.variant, str(extra)})
        self.assertEqual((by_id[self.variant]["inStock"], by_id[self.variant]["status"]), (False, "OUT_OF_STOCK"))
        self.assertEqual((by_id[str(extra)]["tracked"], by_id[str(extra)]["inStock"]), (False, True))
        self.assertTrue(body["inStock"])  # any variant that can be sold
        self.assertEqual((body["quantity"], body["status"]), (0, "IN_STOCK"))

        self.set_stock(0, location=self.warehouse)
        ProductVariant.objects.filter(pk=extra).delete()
        body = self.availability(product=self.product)
        self.assertEqual((body["inStock"], body["status"]), (False, "OUT_OF_STOCK"))

    def test_availability_is_hidden_from_other_stores(self):
        self.set_stock(5)
        self.sign_up("rival@example.com", "Rival Store")
        self.availability(variant=self.variant, expect=404)
        self.availability(product=self.product, expect=404)

    def test_transfer_moves_stock_and_checks_availability(self):
        self.set_stock(5)
        shop = self.ok("post", "/api/v1/inventory/locations/", {"name": "Shop"}, expect=201)["id"]

        def transfer(quantity, source=self.warehouse, destination=shop, expect=201):
            return self.ok("post", "/api/v1/inventory/transfers/", {
                "source_location": source, "destination_location": destination,
                "items": [{"variant": self.variant, "quantity": quantity}],
            }, expect=expect)

        transfer(1, destination=self.warehouse, expect=400)  # same location
        transfer(0, expect=400)

        too_many = transfer(6)  # creating is allowed; completing is not
        self.ok("post", f"/api/v1/inventory/transfers/{too_many['id']}/complete/", expect=400)
        self.assertEqual(self.ok("get", ITEMS)[0]["available"], 5)

        good = transfer(2)
        done = self.ok("post", f"/api/v1/inventory/transfers/{good['id']}/complete/")
        self.assertEqual(done["status"], "completed")
        self.ok("post", f"/api/v1/inventory/transfers/{good['id']}/complete/", expect=400)  # only once
        self.ok("post", f"/api/v1/inventory/transfers/{good['id']}/cancel/", expect=400)

        by_location = {r["location"]: r["available"] for r in self.ok("get", ITEMS)}
        self.assertEqual(by_location, {self.warehouse: 3, shop: 2})

    def test_two_requests_that_both_read_the_old_status_move_stock_once(self):
        self.set_stock(20)
        shop = self.ok("post", "/api/v1/inventory/locations/", {"name": "Shop"}, expect=201)["id"]
        made = self.ok("post", "/api/v1/inventory/transfers/", {
            "source_location": self.warehouse, "destination_location": shop,
            "items": [{"variant": self.variant, "quantity": 10}],
        }, expect=201)
        url = f"/api/v1/inventory/transfers/{made['id']}/complete/"
        stale = Transfer.objects.get(pk=made["id"])  # each request gets its own copy of this old row; no request sees the other's change in memory
        #: status "pending"

        with mock.patch.object(TransferViewSet, "get_object", lambda view: copy.copy(stale)):
            self.ok("post", url)
            self.ok("post", url, expect=400)  # still sees the old status, but the locked row says completed

        by_location = {r["location"]: r["available"] for r in self.ok("get", ITEMS)}
        self.assertEqual(by_location, {self.warehouse: 10, shop: 10})


class InventoryResourceApiTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, store = self.sign_up("inventory-resources@example.com", "Inventory resources")
        self.store_id = store["storeId"]
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Mug", "sku": "MUG-1", "price": "5",
        }, expect=201)
        self.product = product["id"]
        self.variant = product["variants"][0]["id"]
        self.location = self.ok("post", "/api/v1/inventory/locations/", {"name": "Main"}, expect=201)["id"]

    def test_locations_list_retrieve_update_delete_and_validation(self):
        loc = self.ok("post", "/api/v1/inventory/locations/", {"name": "  Back room  "}, expect=201)
        self.assertEqual(loc["name"], "Back room")
        self.assertIn(loc["id"], [x["id"] for x in self.ok("get", "/api/v1/inventory/locations/")])
        self.assertEqual(self.ok("get", f"/api/v1/inventory/locations/{loc['id']}/")["name"], "Back room")
        self.assertEqual(self.ok("patch", f"/api/v1/inventory/locations/{loc['id']}/", {"name": "Stock room"})["name"], "Stock room")
        self.ok("post", "/api/v1/inventory/locations/", {"name": "   "}, expect=400)
        self.ok("delete", f"/api/v1/inventory/locations/{loc['id']}/", expect=204)

    def test_history_breakdown_zero_stock_and_rejects_below_zero(self):
        row = self.ok("post", f"{ITEMS}set/", {
            "variant": self.variant, "location": self.location, "available": 2,
        })
        self.assertEqual((row["available"], row["on_hand"]), (2, 2))
        below_zero = self.client.post(f"{ITEMS}adjust/", {
            "variant": self.variant, "location": self.location, "delta": -3,
        }, format="json")
        self.assertEqual(below_zero.status_code, 400)
        self.assertIn("available", str(below_zero.json()).lower())
        zeroed = self.ok("post", f"{ITEMS}adjust/", {
            "variant": self.variant, "location": self.location, "delta": -2,
        })
        self.assertEqual((zeroed["available"], zeroed["on_hand"]), (0, 0))
        current = self.ok("get", f"{ITEMS}{row['id']}/")
        self.assertEqual((current["available"], current["on_hand"]), (0, 0))
        history = self.ok("get", f"{ITEMS}history/?variant={self.variant}&limit=1")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["after"], 0)
        breakdown = self.ok("get", f"{ITEMS}{row['id']}/breakdown/")
        self.assertEqual(breakdown["committed_total"], 0)

    def test_transfer_list_retrieve_cancel_and_reject_invalid_input(self):
        dest = self.ok("post", "/api/v1/inventory/locations/", {"name": "Shop"}, expect=201)["id"]
        payload = {"source_location": self.location, "destination_location": dest,
                   "items": [{"variant": self.variant, "quantity": 1}]}
        same = self.ok("post", "/api/v1/inventory/transfers/", {
            **payload, "destination_location": self.location,
        }, expect=400)
        self.assertTrue(same)
        self.ok("post", "/api/v1/inventory/transfers/", {
            **payload, "items": [{"variant": self.variant, "quantity": 1.5}],
        }, expect=400)
        made = self.ok("post", "/api/v1/inventory/transfers/", payload, expect=201)
        self.assertEqual(made["status"], "pending")
        self.assertIn(made["id"], [x["id"] for x in self.ok("get", "/api/v1/inventory/transfers/")])
        self.assertEqual(self.ok("get", f"/api/v1/inventory/transfers/{made['id']}/")["id"], made["id"])
        cancelled = self.ok("post", f"/api/v1/inventory/transfers/{made['id']}/cancel/")
        self.assertEqual(cancelled["status"], "cancelled")
        self.ok("post", f"/api/v1/inventory/transfers/{made['id']}/cancel/", expect=400)
        self.ok("post", f"/api/v1/inventory/transfers/{made['id']}/complete/", expect=400)

    def test_inventory_permissions_authentication_and_store_isolation(self):
        row = self.ok("post", f"{ITEMS}set/", {
            "variant": self.variant, "location": self.location, "available": 4,
        })
        destination = self.ok("post", "/api/v1/inventory/locations/", {"name": "Transfer target"}, expect=201)["id"]
        transfer = self.ok("post", "/api/v1/inventory/transfers/", {
            "source_location": self.location, "destination_location": destination,
            "items": [{"variant": self.variant, "quantity": 1}],
        }, expect=201)
        role = self.ok("post", "/api/v1/roles/", {"name": "No inventory", "permissions": []}, expect=201)
        member_token, _ = self.sign_up("inventory-member@example.com", "Member shop")
        self.use(self.token, self.store_id)
        self.ok("post", "/api/v1/members/", {"email": "inventory-member@example.com", "roleIds": [role["id"]]}, expect=201)
        self.use(member_token, self.store_id)
        self.ok("get", "/api/v1/inventory/locations/", expect=403)
        self.ok("get", ITEMS, expect=403)
        self.ok("post", "/api/v1/inventory/locations/", {"name": "Denied"}, expect=403)
        self.ok("post", f"{ITEMS}set/", {
            "variant": self.variant, "location": self.location, "available": 4,
        }, expect=403)
        self.ok("post", f"{ITEMS}adjust/", {
            "variant": self.variant, "location": self.location, "delta": 1,
        }, expect=403)
        self.ok("post", f"{ITEMS}unavailable/", {
            "variant": self.variant, "location": self.location, "quantity": 1, "reason": "damaged",
        }, expect=403)
        self.ok("get", f"{ITEMS}history/?variant={self.variant}", expect=403)
        self.ok("get", f"{ITEMS}{row['id']}/breakdown/", expect=403)
        self.ok("get", "/api/v1/inventory/transfers/", expect=403)
        self.ok("post", "/api/v1/inventory/transfers/", {
            "source_location": self.location, "destination_location": self.location,
            "items": [],
        }, expect=403)
        self.ok("post", "/api/v1/inventory/transfers/00000000-0000-0000-0000-000000000001/complete/", expect=403)
        self.ok("post", f"/api/v1/inventory/transfers/{transfer['id']}/cancel/", expect=403)
        self.use(self.token, self.store_id)
        other_token, other_store = self.sign_up("inventory-other@example.com", "Other shop")
        self.use(other_token, other_store["storeId"])
        self.assertEqual(self.ok("get", "/api/v1/inventory/locations/"), [])
        self.ok("get", f"/api/v1/inventory/locations/{self.location}/", expect=404)
        self.ok("patch", f"/api/v1/inventory/locations/{self.location}/", {"name": "Hijacked"}, expect=404)
        self.assertEqual(self.ok("get", ITEMS), [])
        self.ok("get", f"{ITEMS}{row['id']}/", expect=404)
        self.ok("post", f"{ITEMS}set/", {
            "variant": self.variant, "location": self.location, "available": 99,
        }, expect=400)
        self.client.credentials()
        self.client.cookies.clear()
        for url, body in (
            (f"{ITEMS}set/", {"variant": self.variant, "location": self.location, "available": 1}),
            (f"{ITEMS}adjust/", {"variant": self.variant, "location": self.location, "delta": 1}),
            (f"{ITEMS}unavailable/", {
                "variant": self.variant, "location": self.location, "quantity": 1, "reason": "damaged",
            }),
        ):
            self.assertEqual(self.client.post(url, body, format="json").status_code, 401, url)
        for url in (
            f"{ITEMS}history/?variant={self.variant}",
            f"{ITEMS}{row['id']}/breakdown/",
            "/api/v1/inventory/locations/",
            ITEMS,
            "/api/v1/inventory/transfers/",
        ):
            self.assertEqual(self.client.get(url).status_code, 401, url)
        for action in ("complete", "cancel"):
            url = f"/api/v1/inventory/transfers/{transfer['id']}/{action}/"
            self.assertEqual(self.client.post(url, {}, format="json").status_code, 401, url)

    def test_transfer_isolation_and_unknown_ids(self):
        dest = self.ok("post", "/api/v1/inventory/locations/", {"name": "Shop"}, expect=201)["id"]
        self.ok("post", "/api/v1/inventory/transfers/", {
            "source_location": self.location, "destination_location": dest,
            "items": [{"variant": self.variant, "quantity": 1}],
        }, expect=201)
        transfer = self.ok("get", "/api/v1/inventory/transfers/")[0]
        other_token, other = self.sign_up("inventory-transfer-other@example.com", "Other transfer store")
        self.use(other_token, other["storeId"])
        self.assertEqual(self.ok("get", "/api/v1/inventory/transfers/"), [])
        self.ok("get", f"/api/v1/inventory/transfers/{transfer['id']}/", expect=404)
        self.ok("post", f"/api/v1/inventory/transfers/{transfer['id']}/complete/", expect=404)
        self.ok("post", "/api/v1/inventory/transfers/", {
            "source_location": self.location, "destination_location": dest,
            "items": [{"variant": self.variant, "quantity": 1}],
        }, expect=400)


class StockLockOrderTests(StoreClientMixin, APITestCase):
    """lock_stock(): one fixed locking order for every path that changes several variants at once."""

    def setUp(self):
        self.token, store = self.sign_up("lockorder@example.com", "Lock Order Store")
        self.store_id = store["storeId"]
        self.variants = []
        for title in ("Tee", "Hat", "Cap"):
            product = self.ok("post", "/api/v1/catalog/products/", {
                "title": title, "status": "active", "price": "5", "sku": f"{title.upper()}-1",
            }, expect=201)
            self.variants.append(product["variants"][0]["id"])
        self.warehouse = self.ok("post", "/api/v1/inventory/locations/", {"name": "Warehouse"}, expect=201)["id"]
        self.shop = self.ok("post", "/api/v1/inventory/locations/", {"name": "Shop"}, expect=201)["id"]
        for variant in self.variants:
            for location in (self.warehouse, self.shop):
                self.ok("post", f"{ITEMS}set/", {"variant": variant, "location": location, "available": 5})

    def test_rows_are_locked_by_variant_id_then_location_id_whatever_order_they_are_asked_for_in(self):
        from apps.inventory.models import InventoryItem
        from apps.inventory.services import lock_stock

        expected = [
            item.pk for item in sorted(
                InventoryItem.objects.filter(variant_id__in=self.variants), key=lambda i: (i.variant_id, i.location_id)
            )
        ]
        self.assertEqual(len(expected), 6)
        for asked in (self.variants, list(reversed(self.variants)), [self.variants[1], self.variants[2], self.variants[0]]):
            with transaction.atomic():
                self.assertEqual(lock_stock(self.store_id, asked), expected)

    def test_another_stores_stock_is_never_locked(self):
        from apps.inventory.services import lock_stock

        rival_token, rival = self.sign_up("lockrival@example.com", "Lock Rival Store")
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Rival", "status": "active", "price": "5", "sku": "RIVAL-1",
        }, expect=201)
        location = self.ok("post", "/api/v1/inventory/locations/", {"name": "Rival warehouse"}, expect=201)["id"]
        self.ok("post", f"{ITEMS}set/", {"variant": product["variants"][0]["id"], "location": location, "available": 5})
        with transaction.atomic():
            self.assertEqual(lock_stock(self.store_id, [product["variants"][0]["id"]]), [])
            self.assertEqual(len(lock_stock(rival["storeId"], [product["variants"][0]["id"]])), 1)

    def test_no_variants_locks_nothing(self):
        from apps.inventory.services import lock_stock

        with transaction.atomic():
            self.assertEqual(lock_stock(self.store_id, []), [])
            self.assertEqual(lock_stock(self.store_id, [None]), [])

    def test_a_transfer_locks_all_its_variants_first_in_one_call(self):
        from apps.inventory import services

        body = {
            "source_location": self.warehouse, "destination_location": self.shop,
            "items": [{"variant": self.variants[2], "quantity": 1}, {"variant": self.variants[0], "quantity": 2}],
        }
        transfer = self.ok("post", "/api/v1/inventory/transfers/", body, expect=201)
        with mock.patch.object(services, "lock_stock", wraps=services.lock_stock) as locked:
            self.ok("post", f"/api/v1/inventory/transfers/{transfer['id']}/complete/")
        self.assertEqual(locked.call_count, 1)
        self.assertEqual({str(v) for v in locked.call_args.args[1]}, {self.variants[0], self.variants[2]})

    def test_the_lock_queries_have_no_of_and_no_join(self):
        """
        PostgreSQL refuses FOR UPDATE OF "schema"."table" (our tables are schema-qualified), and a join would
        lock the joined tables too. SQLite ignores FOR UPDATE completely, so look at the SQL itself.
        """
        import re

        from django.db import connection

        from apps.catalog.models import ProductVariant
        from apps.inventory import services
        from apps.inventory.models import InventoryItem

        def sql_of(queryset):
            with mock.patch.object(connection.features, "has_select_for_update", True), mock.patch.object(
                connection.features, "has_select_for_update_of", True
            ):
                return queryset.query.get_compiler(using=queryset.db).as_sql()[0]

        variant = ProductVariant.objects.get(pk=self.variants[0])
        queries = {
            "lock_stock": services.stock_lock_query(self.variants),
            "commit": services.variant_stock_lock_query(variant, "-available"),
            "split": services.variant_stock_lock_query(variant, "-committed"),
        }
        for name, queryset in queries.items():
            with self.subTest(query=name):
                sql = sql_of(queryset)
                self.assertIn("FOR UPDATE", sql)
                self.assertNotRegex(sql, r"FOR UPDATE OF")
                self.assertNotIn("JOIN", sql.upper())
        self.assertRegex(sql_of(queries["lock_stock"]), r'ORDER BY [^,]*"variant_id" ASC, [^,]*"location_id" ASC')

        # The same check must see the two mistakes it is here for
        self.assertRegex(sql_of(InventoryItem.objects.select_for_update(of=("self",))), r"FOR UPDATE OF")
        self.assertIn("JOIN", sql_of(
            InventoryItem.objects.select_for_update().filter(variant__product__store_id=self.store_id)
        ).upper())

    @unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL: SQLite ignores row locks")
    def test_the_lock_queries_run_on_postgresql(self):
        from apps.catalog.models import ProductVariant
        from apps.inventory import services

        variant = ProductVariant.objects.get(pk=self.variants[0])
        with transaction.atomic():
            self.assertEqual(len(services.lock_stock(self.store_id, self.variants)), 6)
            services.commit(variant, 2)  # the lock query that runs when an order is placed
            services.release(variant, 2)  # and the one that runs when it is cancelled


class ReservationTests(StoreClientMixin, APITestCase):
    """Checkout stock holds: reserve, release, the order commit, and the read-only API."""

    def setUp(self):
        self.sign_up("hold@example.com", "Hold Store")
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Tee", "status": "active", "price": "500", "sku": "TEE-1",
        }, expect=201)
        self.variant = product["variants"][0]["id"]
        self.warehouse = self.ok("post", "/api/v1/inventory/locations/", {"name": "Warehouse"}, expect=201)["id"]
        from datetime import timedelta
        from apps.inventory import services
        self.services, self.ttl = services, timedelta(minutes=15)
        self.v = ProductVariant.objects.select_related("product").get(pk=self.variant)
        self.store_id = self.v.product.store_id
        self.ok("post", f"{ITEMS}set/", {"variant": self.variant, "location": self.warehouse, "available": 10})

    def other_variant(self):
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Cap", "status": "active", "price": "100", "sku": "CAP-1",
        }, expect=201)
        v = ProductVariant.objects.select_related("product").get(pk=product["variants"][0]["id"])
        self.services.set_available(v, self.services.default_location(v.product.store), 10)
        return v

    def test_asking_again_drops_holds_for_lines_no_longer_wanted(self):
        from apps.inventory.models import StockReservation
        cap, checkout = self.other_variant(), uuid.uuid4()
        self.services.reserve(checkout, self.store_id, [(self.v, 3), (cap, 2)], self.ttl)
        self.assertEqual((self.services.reserved(self.v), self.services.reserved(cap)), (3, 2))

        self.services.reserve(checkout, self.store_id, [(self.v, 4)], self.ttl)
        self.assertEqual((self.services.reserved(self.v), self.services.reserved(cap)), (4, 0))
        self.assertEqual(StockReservation.objects.get(variant=cap).status, "released")

    def test_commit_cannot_take_stock_held_by_another_checkout(self):
        from rest_framework.exceptions import ValidationError
        mine, theirs = uuid.uuid4(), uuid.uuid4()
        self.services.reserve(theirs, self.store_id, [(self.v, 8)], self.ttl)
        with self.assertRaises(ValidationError):
            self.services.commit(self.v, 5)
        with self.assertRaises(ValidationError):
            self.services.commit(self.v, 5, checkout_id=mine)
        self.services.commit(self.v, 2, checkout_id=mine)  # the 2 nobody holds
        self.assertEqual(self.services.sellable(self.v), 8)

    def test_commit_by_the_holding_checkout_is_allowed(self):
        mine = uuid.uuid4()
        self.services.reserve(mine, self.store_id, [(self.v, 8)], self.ttl)
        self.services.commit(self.v, 8, checkout_id=mine)
        self.assertEqual(self.services.convert_reservations(mine), 1)
        self.assertEqual(self.services.reserved(self.v), 0)

    def test_untracked_and_continue_selling_variants_are_not_held(self):
        from apps.inventory.models import StockReservation
        ProductVariant.objects.filter(pk=self.v.pk).update(continue_selling=True)
        self.v.refresh_from_db()
        self.services.reserve(uuid.uuid4(), self.store_id, [(self.v, 3)], self.ttl)
        self.assertEqual(StockReservation.objects.count(), 0)

    def test_over_asking_holds_nothing(self):
        from rest_framework.exceptions import ValidationError
        from apps.inventory.models import StockReservation
        with self.assertRaises(ValidationError):
            self.services.reserve(uuid.uuid4(), self.store_id, [(self.v, 11)], self.ttl)
        self.assertEqual(StockReservation.objects.count(), 0)

    def test_expire_marks_only_timed_out_holds(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.inventory.models import StockReservation
        old, fresh = uuid.uuid4(), uuid.uuid4()
        self.services.reserve(old, self.store_id, [(self.v, 2)], self.ttl)
        self.services.reserve(fresh, self.store_id, [(self.v, 2)], self.ttl)
        StockReservation.objects.filter(checkout_id=old).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.services.expire_reservations(), 1)
        self.assertEqual(StockReservation.objects.get(checkout_id=fresh).status, "active")
        self.assertEqual(self.services.release_reservations(fresh), 1)
        self.assertEqual(self.services.release_reservations(fresh), 0)  # already ended

    def test_reservations_api_lists_filters_and_is_read_only(self):
        a, b = uuid.uuid4(), uuid.uuid4()
        self.services.reserve(a, self.store_id, [(self.v, 2)], self.ttl)
        self.services.reserve(b, self.store_id, [(self.v, 3)], self.ttl)
        self.services.release_reservations(b)
        url = "/api/v1/inventory/reservations/"
        rows = self.ok("get", url)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(self.ok("get", f"{url}?live=true")), 1)
        self.assertEqual(self.ok("get", f"{url}?status=released")[0]["quantity"], 3)
        self.assertEqual(self.ok("get", f"{url}?checkout={a}")[0]["is_live"], True)
        self.assertEqual(self.ok("get", f"{url}?variant={self.variant}")[0]["sku"], "TEE-1")
        self.ok("post", url, {}, expect=405)

    def test_ttl_reads_stock_hold_minutes_setting(self):
        from datetime import timedelta
        from django.test import override_settings

        self.assertEqual(self.services.reservation_ttl(), timedelta(minutes=15))
        with override_settings(STOCK_HOLD_MINUTES=5):
            self.assertEqual(self.services.reservation_ttl(), timedelta(minutes=5))

    def test_expired_reservation_automatically_releases_without_celery(self):
        from datetime import timedelta
        from unittest import mock
        from django.test import override_settings
        from django.utils import timezone
        from apps.inventory.models import StockReservation

        t0 = timezone.now()
        checkout = uuid.uuid4()
        with override_settings(STOCK_HOLD_MINUTES=10), mock.patch("django.utils.timezone.now", return_value=t0):
            self.services.reserve(checkout, self.store_id, [(self.v, 10)], self.services.reservation_ttl())
            row = StockReservation.objects.get(checkout_id=checkout)
            self.assertEqual(row.status, StockReservation.ACTIVE)
            self.assertEqual(row.expires_at, t0 + timedelta(minutes=10))
            self.assertEqual(self.services.sellable_for(self.v), 0)

        t_after = t0 + timedelta(minutes=10, seconds=1)
        with mock.patch("django.utils.timezone.now", return_value=t_after):
            # Querying reservations API or checking sellable_for automatically marks timed-out holds released
            rows = self.ok("get", f"/api/v1/inventory/reservations/?checkout={checkout}")
            self.assertEqual(rows[0]["status"], StockReservation.RELEASED)
            self.assertFalse(rows[0]["is_live"])
            self.assertEqual(self.services.sellable_for(self.v), 10)
            row.refresh_from_db()
            self.assertEqual(row.status, StockReservation.RELEASED)

    def test_multiple_expiry_calls_and_completed_orders_never_double_release_or_go_negative(self):
        from datetime import timedelta
        from unittest import mock
        from django.utils import timezone
        from apps.inventory.models import InventoryItem, StockReservation

        t0 = timezone.now()
        completed_checkout = uuid.uuid4()
        expired_checkout = uuid.uuid4()
        with mock.patch("django.utils.timezone.now", return_value=t0):
            self.services.reserve(completed_checkout, self.store_id, [(self.v, 4)], self.ttl)
            self.services.commit(self.v, 4, checkout_id=completed_checkout)
            self.services.convert_reservations(completed_checkout)
            self.services.reserve(expired_checkout, self.store_id, [(self.v, 6)], self.ttl)

        with mock.patch("django.utils.timezone.now", return_value=t0 + timedelta(minutes=20)):
            self.assertEqual(self.services.expire_reservations(), 1)
            # Repeat expiry or explicit release does not release again or touch converted orders
            self.assertEqual(self.services.expire_reservations(), 0)
            self.assertEqual(self.services.release_reservations(expired_checkout), 0)
            self.assertEqual(self.services.release_reservations(completed_checkout), 0)

        self.assertEqual(StockReservation.objects.get(checkout_id=completed_checkout).status, StockReservation.CONVERTED)
        self.assertEqual(StockReservation.objects.get(checkout_id=expired_checkout).status, StockReservation.RELEASED)
        item = InventoryItem.objects.get(variant=self.v, location_id=self.warehouse)
        self.assertEqual((item.available, item.committed, item.on_hand), (6, 4, 10))
        self.assertEqual(self.services.sellable_for(self.v), 6)

    def test_reserve_after_expiry_locks_stock_and_refuses_second_shopper_without_overselling(self):
        from datetime import timedelta
        from unittest import mock
        from django.utils import timezone
        from rest_framework.exceptions import ValidationError
        from apps.inventory.models import InventoryItem, StockReservation

        self.ok("post", f"{ITEMS}set/", {"variant": self.variant, "location": self.warehouse, "available": 1})
        t0 = timezone.now()
        old_checkout, shopper1, shopper2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        with mock.patch("django.utils.timezone.now", return_value=t0):
            self.services.reserve(old_checkout, self.store_id, [(self.v, 1)], self.ttl)

        t_after = t0 + self.ttl + timedelta(seconds=1)
        with mock.patch("django.utils.timezone.now", return_value=t_after):
            with mock.patch.object(self.services, "lock_stock", wraps=self.services.lock_stock) as lock_spy:
                self.services.reserve(shopper1, self.store_id, [(self.v, 1)], self.ttl)
                self.assertEqual(lock_spy.call_count, 1)
            with self.assertRaises(ValidationError):
                self.services.reserve(shopper2, self.store_id, [(self.v, 1)], self.ttl)
            self.services.commit(self.v, 1, checkout_id=shopper1)
            self.services.convert_reservations(shopper1)
            with self.assertRaises(ValidationError):
                self.services.commit(self.v, 1, checkout_id=shopper2)

        self.assertEqual(StockReservation.objects.get(checkout_id=old_checkout).status, StockReservation.RELEASED)
        self.assertEqual(StockReservation.objects.get(checkout_id=shopper1).status, StockReservation.CONVERTED)
        self.assertFalse(StockReservation.objects.filter(checkout_id=shopper2).exists())
        item = InventoryItem.objects.get(variant=self.v, location_id=self.warehouse)
        self.assertEqual((item.available, item.committed, item.on_hand), (0, 1, 1))
