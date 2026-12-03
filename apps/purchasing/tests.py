"""
Purchase order tests.

    python manage.py test apps.purchasing --settings=config.test_settings
"""
import copy
from unittest import mock

from django.db import IntegrityError, transaction
from rest_framework.test import APIClient, APITestCase

from apps.core.tests.test_flow import StoreClientMixin
from apps.core.tests.test_rbac import RbacTestBase
from apps.inventory.models import InventoryHistory
from apps.purchasing.models import PurchaseOrder, PurchaseOrderItem
from apps.purchasing.views import PurchaseOrderViewSet


class PurchaseOrderReceiveTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.sign_up("po@example.com", "PO Store")
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Tee", "status": "active", "price": "500", "sku": "TEE-1",
        }, expect=201)
        self.variant = product["variants"][0]["id"]
        self.warehouse = self.ok("post", "/api/v1/inventory/locations/", {"name": "Warehouse"}, expect=201)["id"]

    def test_two_requests_that_both_read_the_old_status_add_stock_once(self):
        po = self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "Acme", "items": [{"variant": self.variant, "quantity": 10}],
        }, expect=201)
        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/order/", {})
        url = f"/api/v1/purchase-orders/{po['id']}/receive/"
        body = {"location": self.warehouse}
        stale = PurchaseOrder.objects.get(pk=po["id"])  # each request gets its own copy of this old row; no request sees the other's change in memory
        #: status "ordered"

        with mock.patch.object(PurchaseOrderViewSet, "get_object", lambda view: copy.copy(stale)):
            self.ok("post", url, body)
            self.ok("post", url, body, expect=400)  # still sees the old status, but the locked row says received

        self.assertEqual(self.stock(self.variant)["available"], 10)
        self.assertEqual(PurchaseOrder.objects.get(pk=po["id"]).status, "received")


    def test_receiving_locks_every_variant_first_in_one_call(self):
        from apps.inventory import services

        hat = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Hat", "status": "active", "price": "5", "sku": "HAT-1",
        }, expect=201)["variants"][0]["id"]
        po = self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "Acme",
            "items": [{"variant": hat, "quantity": 2}, {"variant": self.variant, "quantity": 3}],
        }, expect=201)
        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/order/", {})
        with mock.patch.object(services, "lock_stock", wraps=services.lock_stock) as locked:
            self.ok("post", f"/api/v1/purchase-orders/{po['id']}/receive/", {"location": self.warehouse})
        self.assertEqual(locked.call_count, 1)
        self.assertEqual({str(v) for v in locked.call_args.args[1]}, {hat, self.variant})
        self.assertEqual(self.stock(hat)["available"], 2)


class PurchaseOrderPermissionTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, store = self.sign_up("po-permissions@example.com", "PO permissions")
        self.store_id = store["storeId"]
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Tee", "status": "active", "price": "500", "sku": "TEE-PERM-1",
        }, expect=201)
        self.variant = product["variants"][0]["id"]
        self.location = self.ok("post", "/api/v1/inventory/locations/", {"name": "Warehouse"}, expect=201)["id"]
        self.po_body = {"supplier_name": "Acme", "items": [{"variant": self.variant, "quantity": 2}]}
        po = self.ok("post", "/api/v1/purchase-orders/", self.po_body, expect=201)
        self.po_id = po["id"]

    def test_purchase_order_endpoints_require_auth_and_purchasing_permission(self):
        actions = (
            ("get", "/api/v1/purchase-orders/", None),
            ("post", "/api/v1/purchase-orders/", self.po_body),
            ("post", f"/api/v1/purchase-orders/{self.po_id}/order/", {}),
            ("post", f"/api/v1/purchase-orders/{self.po_id}/cancel/", {}),
            ("post", f"/api/v1/purchase-orders/{self.po_id}/receive/", {"location": self.location}),
        )

        role = self.ok("post", "/api/v1/roles/", {
            "name": "No purchasing permissions", "permissions": [],
        }, expect=201)
        member_token, _ = self.sign_up("po-no-permissions@example.com", "PO member shop")
        self.use(self.token, self.store_id)
        self.ok("post", "/api/v1/members/", {
            "email": "po-no-permissions@example.com", "roleIds": [role["id"]],
        }, expect=201)
        self.use(member_token, self.store_id)
        for method, url, body in actions:
            self.ok(method, url, body, expect=403)

        self.client.credentials()
        self.client.cookies.clear()
        for method, url, body in actions:
            response = getattr(self.client, method)(url, body, format="json")
            self.assertEqual(response.status_code, 401, f"{method.upper()} {url}: {response.content[:300]}")


class PurchaseOrderCrudAndLifecycleTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("po-crud@example.com", "PO CRUD Store")
        self.store_id = self.store["storeId"]
        tee = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Tee", "status": "active", "price": "500", "sku": "PO-TEE-1",
        }, expect=201)
        hat = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Hat", "status": "active", "price": "200", "sku": "PO-HAT-1",
        }, expect=201)
        self.variant_tee = tee["variants"][0]["id"]
        self.variant_hat = hat["variants"][0]["id"]
        self.warehouse = self.ok("post", "/api/v1/inventory/locations/", {"name": "Warehouse"}, expect=201)["id"]
        self.overflow = self.ok("post", "/api/v1/inventory/locations/", {"name": "Overflow"}, expect=201)["id"]

    def _create_po(self, **overrides):
        body = {
            "supplier_name": "Acme Supply",
            "destination_location": self.warehouse,
            "items": [
                {"variant": self.variant_tee, "quantity": 5, "unit_cost": "100.50"},
                {"variant": self.variant_hat, "quantity": 3},
            ],
            **overrides,
        }
        return self.ok("post", "/api/v1/purchase-orders/", body, expect=201)

    def test_create_po_sequential_numbers_costs_and_readonly_fields(self):
        po1 = self._create_po(status="received", po_number="CUSTOM-999")
        self.assertEqual(po1["po_number"], "PO-1001")
        self.assertEqual(po1["status"], "draft")
        self.assertEqual(po1["supplier_name"], "Acme Supply")
        self.assertEqual(po1["destination_location"], self.warehouse)
        self.assertEqual(po1["total_cost"], "502.50")
        self.assertEqual(len(po1["items"]), 2)
        by_variant = {item["variant"]: item for item in po1["items"]}
        self.assertEqual(by_variant[self.variant_tee]["sku"], "PO-TEE-1")
        self.assertEqual(by_variant[self.variant_tee]["product_title"], "Tee")
        self.assertEqual(by_variant[self.variant_tee]["received_quantity"], 0)
        self.assertEqual(by_variant[self.variant_tee]["outstanding_quantity"], 5)
        self.assertIsNone(by_variant[self.variant_hat]["unit_cost"])

        po2 = self._create_po(destination_location=None, items=[{"variant": self.variant_hat, "quantity": 2, "unit_cost": "0"}])
        self.assertEqual(po2["po_number"], "PO-1002")
        self.assertEqual(po2["total_cost"], "0.00")

        # Numbering is independent per store
        self.sign_up("po-other@example.com", "Second PO Store")
        other_prod = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Mug", "status": "active", "price": "100", "sku": "MUG-1",
        }, expect=201)
        other_po = self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "Other Co",
            "items": [{"variant": other_prod["variants"][0]["id"], "quantity": 1}],
        }, expect=201)
        self.assertEqual(other_po["po_number"], "PO-1001")

    def test_list_and_retrieve_purchase_orders(self):
        po = self._create_po()
        listed = self.ok("get", "/api/v1/purchase-orders/")
        self.assertEqual([row["id"] for row in listed], [po["id"]])
        detail = self.ok("get", f"/api/v1/purchase-orders/{po['id']}/")
        self.assertEqual(detail["id"], po["id"])
        self.assertEqual(len(detail["items"]), 2)

    def test_update_draft_po_and_replace_items(self):
        po = self._create_po()
        # PATCH without items keeps existing items
        patched = self.ok("patch", f"/api/v1/purchase-orders/{po['id']}/", {
            "supplier_name": "Acme Updated",
            "destination_location": self.overflow,
        })
        self.assertEqual(patched["supplier_name"], "Acme Updated")
        self.assertEqual(patched["destination_location"], self.overflow)
        self.assertEqual(len(patched["items"]), 2)

        # PATCH with items replaces item rows completely
        replaced = self.ok("patch", f"/api/v1/purchase-orders/{po['id']}/", {
            "items": [{"variant": self.variant_hat, "quantity": 4, "unit_cost": "25.00"}],
        })
        self.assertEqual(len(replaced["items"]), 1)
        self.assertEqual(replaced["total_cost"], "100.00")
        self.assertEqual(PurchaseOrderItem.objects.filter(purchase_order_id=po["id"]).count(), 1)

        # PUT full update on draft PO
        put_res = self.ok("put", f"/api/v1/purchase-orders/{po['id']}/", {
            "supplier_name": "Acme Final",
            "destination_location": None,
            "items": [{"variant": self.variant_tee, "quantity": 2, "unit_cost": "50"}],
        })
        self.assertEqual(put_res["supplier_name"], "Acme Final")
        self.assertIsNone(put_res["destination_location"])
        self.assertEqual(put_res["total_cost"], "100.00")

    def test_delete_draft_po_and_reject_update_or_delete_in_non_draft_states(self):
        draft_po = self._create_po()
        self.ok("delete", f"/api/v1/purchase-orders/{draft_po['id']}/", expect=204)
        self.assertFalse(PurchaseOrder.objects.filter(pk=draft_po["id"]).exists())
        self.assertFalse(PurchaseOrderItem.objects.filter(purchase_order_id=draft_po["id"]).exists())

        # Ordered PO cannot be updated or deleted
        ordered_po = self._create_po()
        self.ok("post", f"/api/v1/purchase-orders/{ordered_po['id']}/order/", {})
        self.ok("patch", f"/api/v1/purchase-orders/{ordered_po['id']}/", {"supplier_name": "X"}, expect=400)
        self.ok("put", f"/api/v1/purchase-orders/{ordered_po['id']}/", {
            "supplier_name": "X", "items": [{"variant": self.variant_tee, "quantity": 1}],
        }, expect=400)
        self.ok("delete", f"/api/v1/purchase-orders/{ordered_po['id']}/", expect=400)
        self.assertTrue(PurchaseOrder.objects.filter(pk=ordered_po["id"]).exists())

        # Partially received PO cannot be updated or deleted
        item_id = ordered_po["items"][0]["id"]
        self.ok("post", f"/api/v1/purchase-orders/{ordered_po['id']}/receive/", {
            "location": self.warehouse, "items": [{"item": item_id, "quantity": 1}],
        })
        self.ok("patch", f"/api/v1/purchase-orders/{ordered_po['id']}/", {"supplier_name": "X"}, expect=400)
        self.ok("delete", f"/api/v1/purchase-orders/{ordered_po['id']}/", expect=400)

        # Received PO cannot be updated or deleted
        self.ok("post", f"/api/v1/purchase-orders/{ordered_po['id']}/receive/", {"location": self.warehouse})
        self.ok("patch", f"/api/v1/purchase-orders/{ordered_po['id']}/", {"supplier_name": "X"}, expect=400)
        self.ok("delete", f"/api/v1/purchase-orders/{ordered_po['id']}/", expect=400)

        # Cancelled PO cannot be updated or deleted
        cancelled_po = self._create_po()
        self.ok("post", f"/api/v1/purchase-orders/{cancelled_po['id']}/cancel/", {})
        self.ok("patch", f"/api/v1/purchase-orders/{cancelled_po['id']}/", {"supplier_name": "X"}, expect=400)
        self.ok("delete", f"/api/v1/purchase-orders/{cancelled_po['id']}/", expect=400)

    def test_order_and_cancel_state_transitions(self):
        # draft -> cancelled
        po1 = self._create_po()
        cancelled1 = self.ok("post", f"/api/v1/purchase-orders/{po1['id']}/cancel/", {})
        self.assertEqual(cancelled1["status"], "cancelled")
        self.ok("post", f"/api/v1/purchase-orders/{po1['id']}/order/", {}, expect=400)
        self.ok("post", f"/api/v1/purchase-orders/{po1['id']}/cancel/", {}, expect=400)

        # draft -> ordered -> cancelled
        po2 = self._create_po()
        ordered = self.ok("post", f"/api/v1/purchase-orders/{po2['id']}/order/", {})
        self.assertEqual(ordered["status"], "ordered")
        self.ok("post", f"/api/v1/purchase-orders/{po2['id']}/order/", {}, expect=400)
        cancelled2 = self.ok("post", f"/api/v1/purchase-orders/{po2['id']}/cancel/", {})
        self.assertEqual(cancelled2["status"], "cancelled")

    def test_partial_and_complete_receive_updates_stock_and_history(self):
        po = self._create_po()
        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/order/", {})
        items_by_variant = {item["variant"]: item for item in po["items"]}
        tee_item = items_by_variant[self.variant_tee]["id"]
        hat_item = items_by_variant[self.variant_hat]["id"]

        # Partial receive: 2 of 5 Tees, 1 of 3 Hats
        partial = self.ok("post", f"/api/v1/purchase-orders/{po['id']}/receive/", {
            "location": self.warehouse,
            "items": [
                {"item": tee_item, "quantity": 2},
                {"item": hat_item, "quantity": 1},
            ],
        })
        self.assertEqual(partial["status"], "partially_received")
        partial_by_id = {item["id"]: item for item in partial["items"]}
        self.assertEqual(partial_by_id[tee_item]["received_quantity"], 2)
        self.assertEqual(partial_by_id[tee_item]["outstanding_quantity"], 3)
        self.assertEqual(partial_by_id[hat_item]["received_quantity"], 1)
        self.assertEqual(partial_by_id[hat_item]["outstanding_quantity"], 2)
        self.assertEqual(self.stock(self.variant_tee), {"available": 2, "committed": 0, "on_hand": 2})
        self.assertEqual(self.stock(self.variant_hat), {"available": 1, "committed": 0, "on_hand": 1})

        # Cannot cancel or re-order a partially received PO
        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/cancel/", {}, expect=400)
        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/order/", {}, expect=400)

        # Complete remaining quantities by omitting "items"
        completed = self.ok("post", f"/api/v1/purchase-orders/{po['id']}/receive/", {
            "location": self.overflow,
        })
        self.assertEqual(completed["status"], "received")
        done_by_id = {item["id"]: item for item in completed["items"]}
        self.assertEqual(done_by_id[tee_item]["received_quantity"], 5)
        self.assertEqual(done_by_id[tee_item]["outstanding_quantity"], 0)
        self.assertEqual(done_by_id[hat_item]["received_quantity"], 3)
        self.assertEqual(done_by_id[hat_item]["outstanding_quantity"], 0)
        self.assertEqual(self.stock(self.variant_tee), {"available": 5, "committed": 0, "on_hand": 5})
        self.assertEqual(self.stock(self.variant_hat), {"available": 3, "committed": 0, "on_hand": 3})

        # InventoryHistory recorded all 4 incoming_received movements with PO reference
        history = list(
            InventoryHistory.objects.filter(
                store_id=self.store_id, reference_id=str(po["id"]),
            ).order_by("created_at")
        )
        self.assertEqual(len(history), 4)
        self.assertTrue(all(h.source == "purchase_order" and h.reason == "incoming_received" for h in history))
        self.assertEqual(
            sum(h.change for h in history if str(h.variant_id) == self.variant_tee),
            5,
        )
        self.assertEqual(
            sum(h.change for h in history if str(h.variant_id) == self.variant_hat),
            3,
        )

        # Already-received PO cannot be received or cancelled again
        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/receive/", {"location": self.warehouse}, expect=400)
        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/cancel/", {}, expect=400)


class PurchaseOrderValidationTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token_a, self.store_a = self.sign_up("po-val-a@example.com", "PO Val A")
        self.store_a_id = self.store_a["storeId"]
        prod_a = self.ok("post", "/api/v1/catalog/products/", {
            "title": "A Shirt", "status": "active", "price": "100", "sku": "VAL-A-1",
        }, expect=201)
        self.variant_a = prod_a["variants"][0]["id"]
        self.location_a = self.ok("post", "/api/v1/inventory/locations/", {"name": "Loc A"}, expect=201)["id"]

        self.token_b, self.store_b = self.sign_up("po-val-b@example.com", "PO Val B")
        self.store_b_id = self.store_b["storeId"]
        prod_b = self.ok("post", "/api/v1/catalog/products/", {
            "title": "B Shirt", "status": "active", "price": "100", "sku": "VAL-B-1",
        }, expect=201)
        self.variant_b = prod_b["variants"][0]["id"]
        self.location_b = self.ok("post", "/api/v1/inventory/locations/", {"name": "Loc B"}, expect=201)["id"]

    def test_create_po_input_validation(self):
        self.use(self.token_a, self.store_a_id)
        invalid_bodies = [
            {"supplier_name": "", "items": [{"variant": self.variant_a, "quantity": 1}]},
            {"items": [{"variant": self.variant_a, "quantity": 1}]},
            {"supplier_name": "Acme", "items": []},
            {"supplier_name": "Acme"},
            {"supplier_name": "Acme", "items": [{"variant": self.variant_a, "quantity": 0}]},
            {"supplier_name": "Acme", "items": [{"variant": self.variant_a, "quantity": -3}]},
            {"supplier_name": "Acme", "items": [{"variant": self.variant_a, "quantity": 1, "unit_cost": "-0.01"}]},
            {"supplier_name": "Acme", "items": [{"variant": "00000000-0000-0000-0000-000000000000", "quantity": 1}]},
            {
                "supplier_name": "Acme",
                "destination_location": "00000000-0000-0000-0000-000000000000",
                "items": [{"variant": self.variant_a, "quantity": 1}],
            },
        ]
        for body in invalid_bodies:
            self.ok("post", "/api/v1/purchase-orders/", body, expect=400)
        self.assertEqual(PurchaseOrder.objects.count(), 0)

    def test_receive_validation_errors(self):
        self.use(self.token_a, self.store_a_id)
        po = self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "Acme",
            "items": [{"variant": self.variant_a, "quantity": 4}],
        }, expect=201)
        item_id = po["items"][0]["id"]

        # Draft PO cannot be received
        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/receive/", {"location": self.location_a}, expect=400)

        self.ok("post", f"/api/v1/purchase-orders/{po['id']}/order/", {})

        # Cancelled PO cannot be received
        po_cancel = self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "Acme",
            "items": [{"variant": self.variant_a, "quantity": 1}],
        }, expect=201)
        self.ok("post", f"/api/v1/purchase-orders/{po_cancel['id']}/cancel/", {})
        self.ok("post", f"/api/v1/purchase-orders/{po_cancel['id']}/receive/", {"location": self.location_a}, expect=400)

        bad_receives = [
            {},
            {"location": "00000000-0000-0000-0000-000000000000"},
            {"location": self.location_a, "items": [{"item": "00000000-0000-0000-0000-000000000000", "quantity": 1}]},
            {"location": self.location_a, "items": [{"item": item_id, "quantity": "bad"}]},
            {"location": self.location_a, "items": [{"item": item_id, "quantity": None}]},
            {"location": self.location_a, "items": [{"item": item_id, "quantity": 0}]},
            {"location": self.location_a, "items": [{"item": item_id, "quantity": -1}]},
            {"location": self.location_a, "items": [{"item": item_id, "quantity": 5}]},
        ]
        for body in bad_receives:
            self.ok("post", f"/api/v1/purchase-orders/{po['id']}/receive/", body, expect=400)
        self.assertEqual(self.stock(self.variant_a)["available"], 0)

    def test_cross_store_variant_and_location_rejected(self):
        self.use(self.token_b, self.store_b_id)
        # Cross-store variant on create
        self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "Cross",
            "items": [{"variant": self.variant_a, "quantity": 1}],
        }, expect=400)
        # Cross-store destination_location on create
        self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "Cross",
            "destination_location": self.location_a,
            "items": [{"variant": self.variant_b, "quantity": 1}],
        }, expect=400)

        po_b = self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "Own",
            "destination_location": self.location_b,
            "items": [{"variant": self.variant_b, "quantity": 2}],
        }, expect=201)
        # Cross-store destination_location on update
        self.ok("patch", f"/api/v1/purchase-orders/{po_b['id']}/", {
            "destination_location": self.location_a,
        }, expect=400)
        # Cross-store location on receive
        self.ok("post", f"/api/v1/purchase-orders/{po_b['id']}/order/", {})
        self.ok("post", f"/api/v1/purchase-orders/{po_b['id']}/receive/", {
            "location": self.location_a,
        }, expect=400)
        self.assertEqual(self.stock(self.variant_b)["available"], 0)

    def test_purchase_order_item_db_constraints(self):
        self.use(self.token_a, self.store_a_id)
        po_data = self.ok("post", "/api/v1/purchase-orders/", {
            "supplier_name": "DB",
            "items": [{"variant": self.variant_a, "quantity": 2}],
        }, expect=201)
        po = PurchaseOrder.objects.get(pk=po_data["id"])
        for bad_kwargs in (
            {"quantity": 0, "received_quantity": 0},
            {"quantity": -1, "received_quantity": 0},
            {"quantity": 2, "received_quantity": 3},
        ):
            with self.subTest(**bad_kwargs), self.assertRaises(IntegrityError), transaction.atomic():
                PurchaseOrderItem.objects.create(
                    purchase_order=po, variant_id=self.variant_a, **bad_kwargs,
                )


class PurchaseOrderRbacAndApiKeyTests(RbacTestBase):
    def setUp(self):
        super().setUp()
        prod = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Scarf", "status": "active", "price": "300", "sku": "SCARF-1",
        }, expect=201)
        self.variant = prod["variants"][0]["id"]
        self.location = self.ok("post", "/api/v1/inventory/locations/", {"name": "Main"}, expect=201)["id"]
        self.po_body = {
            "supplier_name": "Silk Co",
            "destination_location": self.location,
            "items": [{"variant": self.variant, "quantity": 3}],
        }
        self.po = self.ok("post", "/api/v1/purchase-orders/", self.po_body, expect=201)

    def _custom_role(self, name, permissions):
        self.as_owner()
        role = self.ok("post", "/api/v1/roles/", {"name": name, "permissions": permissions}, expect=201)
        self.roles[name] = role

    def test_detail_update_delete_require_auth_and_permission(self):
        detail_url = f"/api/v1/purchase-orders/{self.po['id']}/"
        self.staff("po-none@example.com")
        self.ok("get", detail_url, expect=403)
        self.ok("patch", detail_url, {"supplier_name": "X"}, expect=403)
        self.ok("put", detail_url, self.po_body, expect=403)
        self.ok("delete", detail_url, expect=403)

        anon = APIClient()
        for method, body in (("get", None), ("patch", {"supplier_name": "X"}), ("put", self.po_body), ("delete", None)):
            resp = getattr(anon, method)(detail_url, body, format="json", HTTP_X_STORE_ID=self.store_id)
            self.assertEqual(resp.status_code, 401)

    def test_purchasing_view_only_allows_read_and_denies_mutations(self):
        self._custom_role("PO Viewer", ["purchasing.view"])
        self.staff("po-viewer@example.com", "PO Viewer")
        detail_url = f"/api/v1/purchase-orders/{self.po['id']}/"

        self.ok("get", "/api/v1/purchase-orders/")
        self.ok("get", detail_url)
        self.ok("post", "/api/v1/purchase-orders/", self.po_body, expect=403)
        self.ok("patch", detail_url, {"supplier_name": "Changed"}, expect=403)
        self.ok("put", detail_url, self.po_body, expect=403)
        self.ok("delete", detail_url, expect=403)
        self.ok("post", f"{detail_url}order/", {}, expect=403)
        self.ok("post", f"{detail_url}cancel/", {}, expect=403)
        self.ok("post", f"{detail_url}receive/", {"location": self.location}, expect=403)

    def test_purchasing_manage_role_allows_full_flow(self):
        # StoreScopedSerializerMixin also checks .view on referenced ProductVariant ("products") & Location ("inventory")
        self._custom_role("PO Manager", ["purchasing.manage", "products.view", "inventory.view"])
        self.staff("po-mgr@example.com", "PO Manager")

        created = self.ok("post", "/api/v1/purchase-orders/", self.po_body, expect=201)
        detail_url = f"/api/v1/purchase-orders/{created['id']}/"
        self.ok("patch", detail_url, {"supplier_name": "Silk Co Ltd"})
        self.ok("post", f"{detail_url}order/", {})
        self.ok("post", f"{detail_url}receive/", {"location": self.location})

        draft = self.ok("post", "/api/v1/purchase-orders/", self.po_body, expect=201)
        self.ok("delete", f"/api/v1/purchase-orders/{draft['id']}/", expect=204)

    def test_api_key_purchasing_scopes(self):
        self.as_owner()
        read_key = self.ok("post", "/api/v1/api-keys/", {
            "name": "PO Reader", "scopes": ["purchasing.view"],
        }, expect=201)["key"]
        read_client = APIClient()
        read_client.credentials(HTTP_AUTHORIZATION=f"Bearer {read_key}")
        self.assertEqual(read_client.get("/api/v1/purchase-orders/").status_code, 200)
        self.assertEqual(read_client.get(f"/api/v1/purchase-orders/{self.po['id']}/").status_code, 200)
        self.assertEqual(read_client.post("/api/v1/purchase-orders/", self.po_body, format="json").status_code, 403)
        self.assertEqual(read_client.patch(f"/api/v1/purchase-orders/{self.po['id']}/", {"supplier_name": "X"}, format="json").status_code, 403)
        self.assertEqual(read_client.delete(f"/api/v1/purchase-orders/{self.po['id']}/").status_code, 403)
        self.assertEqual(read_client.post(f"/api/v1/purchase-orders/{self.po['id']}/order/", {}, format="json").status_code, 403)

        self.as_owner()
        write_key = self.ok("post", "/api/v1/api-keys/", {
            "name": "PO Writer", "scopes": ["purchasing.manage", "products.view", "inventory.view"],
        }, expect=201)["key"]
        write_client = APIClient()
        write_client.credentials(HTTP_X_API_KEY=write_key)
        created = write_client.post("/api/v1/purchase-orders/", self.po_body, format="json")
        self.assertEqual(created.status_code, 201, created.content)
        po_id = created.json()["id"]
        self.assertEqual(write_client.post(f"/api/v1/purchase-orders/{po_id}/order/", {}, format="json").status_code, 200)
        self.assertEqual(write_client.post(f"/api/v1/purchase-orders/{po_id}/receive/", {"location": self.location}, format="json").status_code, 200)
        draft = write_client.post("/api/v1/purchase-orders/", self.po_body, format="json").json()
        self.assertEqual(write_client.delete(f"/api/v1/purchase-orders/{draft['id']}/").status_code, 204)

        # Cross-store header with API key is denied
        _, other_store = self.sign_up("po-key-other@example.com", "Other Store")
        self.assertEqual(
            write_client.get("/api/v1/purchase-orders/", HTTP_X_STORE_ID=other_store["storeId"]).status_code,
            403,
        )

