from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from apps.core.tests.test_flow import StoreClientMixin
from apps.core.tests.test_rbac import RbacTestBase
from apps.customers.models import Customer, CustomerAddress
from apps.identity.models import User
from apps.platform_admin.models import ApiKey
from apps.tenancy.models import Store, StoreMembership


class CustomerAddressManagementTest(StoreClientMixin, APITestCase):
    def setUp(self):
        # 1. Owner & Store
        self.owner_token, self.store = self.sign_up("storeowner@example.com", "Test Fashion Store")
        self.store_id = self.store["storeId"]

        # 2. Regular Customer / Shopper (Not an admin/store member)
        self.client.post("/api/v1/auth/signup/", {
            "firstName": "Alice",
            "lastName": "Smith",
            "email": "alice@example.com",
            "password": "StrongPassword123!",
            "confirmPassword": "StrongPassword123!",
            "mobileNumber": "9123456780",
            "agreeTerms": True,
        }, format="json")
        login_res = self.client.post("/api/v1/auth/login/", {
            "email": "alice@example.com",
            "password": "StrongPassword123!",
        }, format="json")
        self.alice_token = login_res.json()["access"]

        # 3. Another Regular Customer (Bob)
        self.client.post("/api/v1/auth/signup/", {
            "firstName": "Bob",
            "lastName": "Jones",
            "email": "bob@example.com",
            "password": "StrongPassword123!",
            "confirmPassword": "StrongPassword123!",
            "mobileNumber": "9123456781",
            "agreeTerms": True,
        }, format="json")
        login_res_bob = self.client.post("/api/v1/auth/login/", {
            "email": "bob@example.com",
            "password": "StrongPassword123!",
        }, format="json")
        self.bob_token = login_res_bob.json()["access"]

        # Shoppers are matched to customer records by email, so theirs must be verified
        User.objects.filter(email__in=["alice@example.com", "bob@example.com"]).update(
            email_verified_at=timezone.now()
        )

    def auth_alice(self):
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.alice_token}",
            HTTP_X_STORE_ID=self.store_id,
        )

    def auth_bob(self):
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.bob_token}",
            HTTP_X_STORE_ID=self.store_id,
        )

    def auth_owner(self):
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.owner_token}",
            HTTP_X_STORE_ID=self.store_id,
        )

    def test_customer_add_view_edit_delete_address(self):
        """Customer Profile address management flow."""
        self.auth_alice()

        # Initial list is empty
        res = self.client.get("/api/v1/customers/addresses/?customer=me")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res.json()), 0)

        # 1. Add first shipping address - should automatically become default
        addr_data = {
            "address_type": "shipping",
            "first_name": "Alice",
            "last_name": "Smith",
            "company": "Smith & Co",
            "address_line_1": "123 Collins St",
            "address_line_2": "Apt 4B",
            "city": "Melbourne",
            "state": "VIC",
            "postal_code": "3000",
            "country": "Australia",
            "phone": "+61 412345678",
            "is_default": False,  # Should become True because it's first of type
        }
        res = self.client.post("/api/v1/customers/addresses/", addr_data, format="json")
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.content)
        addr1 = res.json()
        self.assertTrue(addr1["is_default"])
        self.assertEqual(addr1["address_line_1"], "123 Collins St")
        self.assertEqual(addr1["city"], "Melbourne")

        # 2. Add second shipping address (is_default=True)
        addr2_data = {
            "address_type": "shipping",
            "first_name": "Alice",
            "last_name": "Smith",
            "address_line_1": "456 Bourke St",
            "city": "Melbourne",
            "state": "VIC",
            "postal_code": "3001",
            "country": "Australia",
            "is_default": True,
        }
        res2 = self.client.post("/api/v1/customers/addresses/", addr2_data, format="json")
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)
        addr2 = res2.json()
        self.assertTrue(addr2["is_default"])

        # Check that addr1 was downgraded from default (single default per type rule)
        res_list = self.client.get("/api/v1/customers/addresses/?customer=me")
        addresses = res_list.json()
        self.assertEqual(len(addresses), 2)
        addr1_refreshed = next(a for a in addresses if a["id"] == addr1["id"])
        addr2_refreshed = next(a for a in addresses if a["id"] == addr2["id"])
        self.assertFalse(addr1_refreshed["is_default"])
        self.assertTrue(addr2_refreshed["is_default"])

        # 3. Edit address line 1
        edit_res = self.client.patch(f"/api/v1/customers/addresses/{addr1['id']}/", {
            "address_line_1": "789 Flinders St",
        }, format="json")
        self.assertEqual(edit_res.status_code, status.HTTP_200_OK)
        self.assertEqual(edit_res.json()["address_line_1"], "789 Flinders St")

        # 4. Set as default via set-default action
        set_def_res = self.client.post(f"/api/v1/customers/addresses/{addr1['id']}/set-default/")
        self.assertEqual(set_def_res.status_code, status.HTTP_200_OK)
        self.assertTrue(set_def_res.json()["is_default"])

        # Verify addr2 is no longer default
        res_list = self.client.get("/api/v1/customers/addresses/?customer=me")
        addr1_check = next(a for a in res_list.json() if a["id"] == addr1["id"])
        addr2_check = next(a for a in res_list.json() if a["id"] == addr2["id"])
        self.assertTrue(addr1_check["is_default"])
        self.assertFalse(addr2_check["is_default"])

        # 5. Delete default address: addr2 should be promoted to default
        del_res = self.client.delete(f"/api/v1/customers/addresses/{addr1['id']}/")
        self.assertEqual(del_res.status_code, status.HTTP_204_NO_CONTENT)

        res_list_after = self.client.get("/api/v1/customers/addresses/?customer=me")
        self.assertEqual(len(res_list_after.json()), 1)
        self.assertTrue(res_list_after.json()[0]["is_default"])
        self.assertEqual(res_list_after.json()[0]["id"], addr2["id"])

    def test_security_customer_cannot_access_or_modify_other_customer_address(self):
        """Security: Alice cannot read, edit, or delete Bob's address."""
        # Bob creates an address
        self.auth_bob()
        res_bob = self.client.post("/api/v1/customers/addresses/", {
            "address_type": "shipping",
            "first_name": "Bob",
            "last_name": "Jones",
            "address_line_1": "100 King St",
            "city": "Sydney",
            "state": "NSW",
            "postal_code": "2000",
            "country": "Australia",
        }, format="json")
        self.assertEqual(res_bob.status_code, status.HTTP_201_CREATED)
        bob_addr_id = res_bob.json()["id"]
        bob_cust_id = res_bob.json()["customer"]

        # Alice attempts to query Bob's addresses with ?customer=<bob_cust_id>
        self.auth_alice()
        forbidden_get = self.client.get(f"/api/v1/customers/addresses/?customer={bob_cust_id}")
        self.assertEqual(forbidden_get.status_code, status.HTTP_403_FORBIDDEN)

        # Alice attempts to edit Bob's address
        forbidden_patch = self.client.patch(f"/api/v1/customers/addresses/{bob_addr_id}/", {
            "city": "Hacked City",
        }, format="json")
        self.assertIn(forbidden_patch.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

        # Alice attempts to delete Bob's address
        forbidden_del = self.client.delete(f"/api/v1/customers/addresses/{bob_addr_id}/")
        self.assertIn(forbidden_del.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

        # Alice attempts to set default on Bob's address
        forbidden_def = self.client.post(f"/api/v1/customers/addresses/{bob_addr_id}/set-default/")
        self.assertIn(forbidden_def.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))

    def test_admin_address_management(self):
        """Admin can view, add, edit, and delete any customer's address."""
        # Alice creates an address
        self.auth_alice()
        res_alice = self.client.post("/api/v1/customers/addresses/", {
            "address_type": "shipping",
            "first_name": "Alice",
            "last_name": "Smith",
            "address_line_1": "10 High St",
            "city": "Brisbane",
            "state": "QLD",
            "postal_code": "4000",
            "country": "Australia",
        }, format="json")
        alice_addr_id = res_alice.json()["id"]
        alice_cust_id = res_alice.json()["customer"]

        # Store owner manages Alice's address
        self.auth_owner()

        # Admin lists Alice's addresses
        admin_list = self.client.get(f"/api/v1/customers/addresses/?customer={alice_cust_id}")
        self.assertEqual(admin_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(admin_list.json()), 1)

        # Admin adds an address for Alice
        admin_add = self.client.post("/api/v1/customers/addresses/", {
            "customer": alice_cust_id,
            "address_type": "billing",
            "first_name": "Alice",
            "last_name": "Smith",
            "address_line_1": "20 Queen St",
            "city": "Brisbane",
            "state": "QLD",
            "postal_code": "4000",
            "country": "Australia",
            "is_default": True,
        }, format="json")
        self.assertEqual(admin_add.status_code, status.HTTP_201_CREATED)
        billing_addr_id = admin_add.json()["id"]

        # Admin edits Alice's billing address
        admin_edit = self.client.patch(f"/api/v1/customers/addresses/{billing_addr_id}/", {
            "address_line_1": "22 Queen St Suite 5",
        }, format="json")
        self.assertEqual(admin_edit.status_code, status.HTTP_200_OK)
        self.assertEqual(admin_edit.json()["address_line_1"], "22 Queen St Suite 5")

        # Admin deletes Alice's billing address
        admin_del = self.client.delete(f"/api/v1/customers/addresses/{billing_addr_id}/")
        self.assertEqual(admin_del.status_code, status.HTTP_204_NO_CONTENT)

    def test_validation_required_fields(self):
        """Missing required address fields returns 400 with field errors."""
        self.auth_alice()
        res = self.client.post("/api/v1/customers/addresses/", {
            "first_name": "",
            "address_line_1": "",
        }, format="json")
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        err = res.json()
        self.assertIn("first_name", err)
        self.assertIn("address_line_1", err)
        self.assertIn("city", err)
        self.assertIn("state", err)
        self.assertIn("postal_code", err)
        self.assertIn("country", err)

    def test_store_isolation(self):
        """Addresses in store 1 are not visible from store 2."""
        # Alice creates address in store 1
        self.auth_alice()
        res = self.client.post("/api/v1/customers/addresses/", {
            "address_type": "shipping",
            "first_name": "Alice",
            "last_name": "Smith",
            "address_line_1": "1 Store One Way",
            "city": "Perth",
            "state": "WA",
            "postal_code": "6000",
            "country": "Australia",
        }, format="json")
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        addr1_id = res.json()["id"]

        # Owner 2 creates store 2
        owner2_token, store2 = self.sign_up("owner2@example.com", "Second Store")
        store2_id = store2["storeId"]

        # Alice visits store 2
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.alice_token}",
            HTTP_X_STORE_ID=store2_id,
        )
        # In store 2, Alice's address from store 1 is not in the list
        s2_list = self.client.get("/api/v1/customers/addresses/?customer=me")
        self.assertEqual(s2_list.status_code, status.HTTP_200_OK)
        self.assertNotIn(addr1_id, [a["id"] for a in s2_list.json()])

        # Directly trying to get or patch addr1 with store 2 header returns 404
        s2_get = self.client.get(f"/api/v1/customers/addresses/{addr1_id}/")
        self.assertEqual(s2_get.status_code, status.HTTP_404_NOT_FOUND)


    def _alice_address(self):
        self.auth_alice()
        res = self.client.post("/api/v1/customers/addresses/", {
            "address_type": "shipping",
            "first_name": "Alice",
            "last_name": "Smith",
            "address_line_1": "1 Store One Way",
            "city": "Perth",
            "state": "WA",
            "postal_code": "6000",
            "country": "Australia",
        }, format="json")
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        return res.json()["id"]

    def test_owner_of_another_store_cannot_see_this_stores_addresses(self):
        addr_id = self._alice_address()

        owner2_token, _ = self.sign_up("owner2@example.com", "Second Store")
        User.objects.filter(email="owner2@example.com").update(email_verified_at=timezone.now())
        # Owner 2 is not a member of store 1, so they get shopper access only
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {owner2_token}",
            HTTP_X_STORE_ID=self.store_id,
        )
        listing = self.client.get("/api/v1/customers/addresses/")
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertNotIn(addr_id, [a["id"] for a in listing.json()])

        detail = self.client.get(f"/api/v1/customers/addresses/{addr_id}/")
        self.assertEqual(detail.status_code, status.HTTP_404_NOT_FOUND)
        delete = self.client.delete(f"/api/v1/customers/addresses/{addr_id}/")
        self.assertEqual(delete.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(CustomerAddress.objects.filter(pk=addr_id).exists())

    def test_staff_without_customer_permission_only_sees_own_addresses(self):
        addr_id = self._alice_address()

        # Bob becomes staff of the store with no roles at all
        bob = User.objects.get(email="bob@example.com")
        StoreMembership.objects.create(
            user=bob, store=Store.objects.get(pk=self.store_id), role="staff", status="active",
        )
        self.auth_bob()
        listing = self.client.get("/api/v1/customers/addresses/")
        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertNotIn(addr_id, [a["id"] for a in listing.json()])
        detail = self.client.get(f"/api/v1/customers/addresses/{addr_id}/")
        self.assertEqual(detail.status_code, status.HTTP_404_NOT_FOUND)


class CustomerAddressStoreAccessTest(CustomerAddressManagementTest):
    """Shoppers can only use open stores, and are never silently placed in another one."""

    def setUp(self):
        super().setUp()
        # Sign-up inside setUp already enrols shoppers in the store via the leftover X-Store-Id
        # header; these tests need to start with no customer records so they can assert on creation.
        Customer.objects.filter(email__in=["alice@example.com", "bob@example.com"]).delete()

    def _post_address(self):
        return self.client.post("/api/v1/customers/addresses/", {
            "address_type": "shipping", "first_name": "Alice", "last_name": "Smith",
            "address_line_1": "1 Store One Way", "city": "Perth", "state": "WA",
            "postal_code": "6000", "country": "Australia",
        }, format="json")

    def test_unknown_store_is_not_found_and_creates_no_customer(self):
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {self.alice_token}",
            HTTP_X_STORE_ID="00000000-0000-0000-0000-000000000000",
        )
        self.assertEqual(self._post_address().status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(Customer.objects.filter(email="alice@example.com").exists())

    def test_closed_store_is_not_found_for_shoppers(self):
        Store.objects.filter(pk=self.store_id).update(status="closed")
        self.auth_alice()
        self.assertEqual(self._post_address().status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(Customer.objects.filter(email="alice@example.com").exists())

    def test_missing_header_does_not_fall_back_to_an_arbitrary_store(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.alice_token}")
        self.assertEqual(self._post_address().status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Customer.objects.filter(email="alice@example.com").exists())

    def test_get_user_customer_is_created_once(self):
        self.auth_alice()
        self._post_address()
        self.client.get("/api/v1/customers/addresses/me/")
        self.assertEqual(Customer.objects.filter(email="alice@example.com").count(), 1)


class CustomerAddressEmailAndFilterTest(CustomerAddressManagementTest):
    def test_unverified_email_cannot_reach_an_existing_customers_addresses(self):
        # Sign-up in setUp already enrols alice; start clean so the pre-existing record is the victim
        Customer.objects.filter(email="alice@example.com").delete()
        victim =Customer.objects.create(
            store_id=self.store_id, email="alice@example.com",
            first_name="Alice", last_name="Smith", email_subscription_status="not_subscribed",
        )
        CustomerAddress.objects.create(
            customer=victim, address_type="shipping", first_name="Alice", last_name="Smith",
            address_line_1="1 Private Rd", city="Perth", state="WA", postal_code="6000",
            country="Australia", is_default=True,
        )
        User.objects.filter(email="alice@example.com").update(email_verified_at=None)

        self.auth_alice()
        response = self.client.get("/api/v1/customers/addresses/me/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

        # No store header: an unverified email is not used to pick a store either
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.alice_token}")
        response = self.client.get("/api/v1/customers/addresses/")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_malformed_customer_filter_is_a_400_for_shoppers_and_admins(self):
        for auth in (self.auth_alice, self.auth_owner):
            auth()
            response = self.client.get("/api/v1/customers/addresses/?customer=abc")
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class CustomerEmailUniquenessTest(CustomerAddressManagementTest):
    def test_one_customer_per_store_and_email_ignoring_case(self):
        Customer.objects.create(store_id=self.store_id, email="dup@example.com", email_subscription_status="not_subscribed")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Customer.objects.create(store_id=self.store_id, email="DUP@example.com", email_subscription_status="not_subscribed")
        # several customers without an email are fine
        for _ in range(2):
            Customer.objects.create(store_id=self.store_id, email=None, email_subscription_status="not_subscribed")


class CustomerCrudAndTimelineTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("cust-crud@example.com", "Customer Shop")
        self.store_id = self.store["storeId"]

    def test_create_customer_defaults_and_email_normalization(self):
        minimal = self.ok("post", "/api/v1/customers/", {}, expect=201)
        self.assertEqual(minimal["email_subscription_status"], "not_subscribed")
        self.assertFalse(minimal["tax_exempt"])
        self.assertEqual(minimal["name"], "—")
        self.assertEqual(minimal["location"], "—")
        self.assertEqual(minimal["orders_count"], 0)
        self.assertEqual(minimal["amount_spent"], "0.00")
        self.assertIsNone(minimal["phone"])
        self.assertEqual(minimal["addresses"], [])

        # Second blank-email customer allowed in same store
        self.ok("post", "/api/v1/customers/", {"email": ""}, expect=201)

        full = self.ok("post", "/api/v1/customers/", {
            "first_name": "Alice",
            "last_name": "Smith",
            "email": "  ALICE@Example.COM ",
            "email_subscription_status": "subscribed",
            "city": "Austin",
            "state": "TX",
            "country": "US",
            "tax_exempt": True,
        }, expect=201)
        self.assertEqual(full["email"], "alice@example.com")
        self.assertEqual(full["name"], "Alice Smith")
        self.assertEqual(full["location"], "Austin, TX, US")
        self.assertTrue(full["tax_exempt"])

        # Same email is allowed in a different store
        self.sign_up("cust-other@example.com", "Second Shop")
        other_full = self.ok("post", "/api/v1/customers/", {"email": "alice@example.com"}, expect=201)
        self.assertEqual(other_full["email"], "alice@example.com")

    def test_list_search_and_computed_fields_with_orders_and_addresses(self):
        priya = self.ok("post", "/api/v1/customers/", {
            "first_name": "Priya", "last_name": "Nair", "email": "priya@example.com",
            "city": "Kochi", "state": "KL", "country": "IN",
        }, expect=201)
        rohan = self.ok("post", "/api/v1/customers/", {
            "first_name": "Rohan", "last_name": "Verma", "email": "rohan@example.com",
        }, expect=201)

        self.ok("post", "/api/v1/customers/addresses/", {
            "customer": priya["id"],
            "address_type": "shipping",
            "first_name": "Priya",
            "last_name": "Nair",
            "address_line_1": "42 Marine Dr",
            "city": "Kochi",
            "state": "KL",
            "postal_code": "682001",
            "country": "India",
            "phone": "+919999999999",
            "is_default": True,
        }, expect=201)

        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Kurta", "status": "active", "price": "100", "sku": "KRT-1",
        }, expect=201)
        open_order = self.ok("post", "/api/v1/orders/", {
            "customer": priya["id"], "items": [{"product": product["id"], "quantity": 2}],
        }, expect=201)
        cancelled_order = self.ok("post", "/api/v1/orders/", {
            "customer": priya["id"], "items": [{"product": product["id"], "quantity": 1}],
        }, expect=201)
        self.ok("post", f"/api/v1/orders/{cancelled_order['id']}/cancel/", {})

        detail = self.ok("get", f"/api/v1/customers/{priya['id']}/")
        self.assertEqual(detail["orders_count"], 1)
        self.assertEqual(detail["amount_spent"], "200.00")
        self.assertEqual(detail["phone"], "+919999999999")
        self.assertEqual(detail["location"], "42 Marine Dr, Kochi, KL, India")
        self.assertEqual(len(detail["addresses"]), 1)
        self.assertEqual(open_order["customer"], priya["id"])

        # Search by first name, last name, or email
        self.assertEqual([c["id"] for c in self.ok("get", "/api/v1/customers/?search=priya")], [priya["id"]])
        self.assertEqual([c["id"] for c in self.ok("get", "/api/v1/customers/?search=VERMA")], [rohan["id"]])
        self.assertEqual([c["id"] for c in self.ok("get", "/api/v1/customers/?search=rohan@example")], [rohan["id"]])

    def test_update_customer_and_email_uniqueness(self):
        c1 = self.ok("post", "/api/v1/customers/", {"first_name": "One", "email": "one@example.com"}, expect=201)
        c2 = self.ok("post", "/api/v1/customers/", {"first_name": "Two", "email": "two@example.com"}, expect=201)

        # Keeping own email (different case) and updating fields succeeds
        patched = self.ok("patch", f"/api/v1/customers/{c1['id']}/", {
            "first_name": "OneUpdated",
            "email": "ONE@example.com",
            "email_subscription_status": "unsubscribed",
            "tax_exempt": True,
        })
        self.assertEqual(patched["first_name"], "OneUpdated")
        self.assertEqual(patched["email"], "one@example.com")
        self.assertEqual(patched["email_subscription_status"], "unsubscribed")
        self.assertTrue(patched["tax_exempt"])

        # PUT full update works
        put_res = self.ok("put", f"/api/v1/customers/{c1['id']}/", {
            "first_name": "OnePut",
            "last_name": "Last",
            "email": "one-new@example.com",
            "email_subscription_status": "subscribed",
            "city": "Pune",
            "state": "MH",
            "country": "IN",
            "tax_exempt": False,
        })
        self.assertEqual(put_res["name"], "OnePut Last")
        self.assertEqual(put_res["email"], "one-new@example.com")

        # Cannot update email to clash with c2's email
        self.ok("patch", f"/api/v1/customers/{c1['id']}/", {"email": "TWO@example.com"}, expect=400)
        self.assertEqual(Customer.objects.get(pk=c2["id"]).email, "two@example.com")

    def test_delete_customer_success_and_protected_error(self):
        clean_cust = self.ok("post", "/api/v1/customers/", {"first_name": "Temp"}, expect=201)
        self.ok("delete", f"/api/v1/customers/{clean_cust['id']}/", expect=204)
        self.assertFalse(Customer.objects.filter(pk=clean_cust["id"]).exists())

        # Customer with address cannot be deleted (ProtectedError -> 400)
        addr_cust = self.ok("post", "/api/v1/customers/", {"first_name": "WithAddr"}, expect=201)
        self.ok("post", "/api/v1/customers/addresses/", {
            "customer": addr_cust["id"], "address_type": "shipping",
            "first_name": "With", "last_name": "Addr", "address_line_1": "1 Rd",
            "city": "City", "state": "ST", "postal_code": "10001", "country": "US",
        }, expect=201)
        self.ok("delete", f"/api/v1/customers/{addr_cust['id']}/", expect=400)
        self.assertTrue(Customer.objects.filter(pk=addr_cust["id"]).exists())

        # Customer with order cannot be deleted (ProtectedError -> 400)
        ord_cust = self.ok("post", "/api/v1/customers/", {"first_name": "WithOrder"}, expect=201)
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Cap", "status": "active", "price": "20", "sku": "CAP-1",
        }, expect=201)
        self.ok("post", "/api/v1/orders/", {
            "customer": ord_cust["id"], "items": [{"product": product["id"], "quantity": 1}],
        }, expect=201)
        self.ok("delete", f"/api/v1/customers/{ord_cust['id']}/", expect=400)
        self.assertTrue(Customer.objects.filter(pk=ord_cust["id"]).exists())

    def test_customer_timeline_events_and_ordering(self):
        cust = self.ok("post", "/api/v1/customers/", {
            "first_name": "Time", "email": "time@example.com",
        }, expect=201)

        # Immediately after creation, no update event yet
        initial_events = self.ok("get", f"/api/v1/customers/{cust['id']}/timeline/")
        self.assertEqual([e["type"] for e in initial_events], ["customer_created"])

        # Backdate created_at > 60s and place an order
        Customer.objects.filter(pk=cust["id"]).update(created_at=timezone.now() - timedelta(minutes=5))
        product = self.ok("post", "/api/v1/catalog/products/", {
            "title": "Book", "status": "active", "price": "50", "sku": "BK-1",
        }, expect=201)
        order = self.ok("post", "/api/v1/orders/", {
            "customer": cust["id"], "items": [{"product": product["id"], "quantity": 1}],
        }, expect=201)

        events = self.ok("get", f"/api/v1/customers/{cust['id']}/timeline/")
        types = [e["type"] for e in events]
        self.assertIn("customer_created", types)
        self.assertIn("customer_updated", types)
        self.assertIn("order_placed", types)
        self.assertIn("order_email", types)
        self.assertEqual(events[-1]["type"], "customer_created")
        placed = next(e for e in events if e["type"] == "order_placed")
        self.assertEqual(placed["order_id"], order["id"])
        self.assertEqual(placed["order_number"], order["order_number"])

    def test_customer_input_validation(self):
        self.ok("post", "/api/v1/customers/", {"email": "dup@example.com"}, expect=201)
        for bad in (
            {"email": "not-an-email"},
            {"email": "DUP@example.com"},
            {"email_subscription_status": "pending"},
            {"first_name": "a" * 101},
        ):
            self.ok("post", "/api/v1/customers/", bad, expect=400)


class CustomerPermissionTests(RbacTestBase):
    def setUp(self):
        super().setUp()
        self.customer = self.ok("post", "/api/v1/customers/", {
            "first_name": "Target", "email": "target@example.com",
        }, expect=201)

    def _custom_role(self, name, permissions):
        self.as_owner()
        role = self.ok("post", "/api/v1/roles/", {"name": name, "permissions": permissions}, expect=201)
        self.roles[name] = role

    def test_customer_endpoints_require_auth_and_granular_rbac(self):
        list_url = "/api/v1/customers/"
        detail_url = f"/api/v1/customers/{self.customer['id']}/"
        timeline_url = f"{detail_url}timeline/"

        # Anonymous -> 401
        anon = APIClient()
        for method, url, body in (
            ("get", list_url, None),
            ("post", list_url, {"first_name": "X"}),
            ("get", detail_url, None),
            ("patch", detail_url, {"first_name": "X"}),
            ("put", detail_url, {"first_name": "X"}),
            ("delete", detail_url, None),
            ("get", timeline_url, None),
        ):
            resp = getattr(anon, method)(url, body, format="json", HTTP_X_STORE_ID=self.store_id)
            self.assertEqual(resp.status_code, 401)

        # Non-member -> 403
        outsider_token, _ = self.sign_up("cust-outsider@example.com", "Outsider")
        self.use(outsider_token, self.store_id)
        self.ok("get", list_url, expect=403)
        self.ok("post", list_url, {"first_name": "X"}, expect=403)

        # Staff with no roles -> 403
        self.staff("cust-none@example.com")
        self.ok("get", list_url, expect=403)
        self.ok("get", detail_url, expect=403)
        self.ok("get", timeline_url, expect=403)

        # customer_support (customers.view only) -> GET/timeline 200, POST/PATCH/PUT/DELETE 403
        self.staff("cust-support@example.com", "customer_support")
        self.ok("get", list_url)
        self.ok("get", detail_url)
        self.ok("get", timeline_url)
        self.ok("post", list_url, {"first_name": "No"}, expect=403)
        self.ok("patch", detail_url, {"first_name": "No"}, expect=403)
        self.ok("put", detail_url, {"first_name": "No"}, expect=403)
        self.ok("delete", detail_url, expect=403)

        # marketer (customers.view + customers.manage, NO customers.delete) -> create/edit OK, DELETE 403
        self.staff("cust-marketer@example.com", "marketer")
        created = self.ok("post", list_url, {"first_name": "MarketerMade"}, expect=201)
        self.ok("patch", f"/api/v1/customers/{created['id']}/", {"last_name": "Edited"})
        self.ok("delete", f"/api/v1/customers/{created['id']}/", expect=403)

        # Custom role with customers.delete -> DELETE 204
        self._custom_role("Customer Remover", ["customers.delete"])
        self.staff("cust-deleter@example.com", "Customer Remover")
        self.ok("delete", f"/api/v1/customers/{created['id']}/", expect=204)

    def test_api_key_customer_scopes(self):
        self.as_owner()
        view_key = self.ok("post", "/api/v1/api-keys/", {
            "name": "Cust Read", "scopes": ["customers.view"],
        }, expect=201)["key"]
        view_client = APIClient()
        view_client.credentials(HTTP_AUTHORIZATION=f"Bearer {view_key}")
        self.assertEqual(view_client.get("/api/v1/customers/").status_code, 200)
        self.assertEqual(view_client.get(f"/api/v1/customers/{self.customer['id']}/").status_code, 200)
        self.assertEqual(view_client.get(f"/api/v1/customers/{self.customer['id']}/timeline/").status_code, 200)
        self.assertEqual(view_client.post("/api/v1/customers/", {"first_name": "X"}, format="json").status_code, 403)
        self.assertEqual(view_client.patch(f"/api/v1/customers/{self.customer['id']}/", {"first_name": "X"}, format="json").status_code, 403)
        self.assertEqual(view_client.delete(f"/api/v1/customers/{self.customer['id']}/").status_code, 403)

        self.as_owner()
        manage_key = self.ok("post", "/api/v1/api-keys/", {
            "name": "Cust Manage", "scopes": ["customers.manage"],
        }, expect=201)["key"]
        manage_client = APIClient()
        manage_client.credentials(HTTP_X_API_KEY=manage_key)
        created = manage_client.post("/api/v1/customers/", {"first_name": "ViaKey"}, format="json")
        self.assertEqual(created.status_code, 201)
        cid = created.json()["id"]
        self.assertEqual(manage_client.patch(f"/api/v1/customers/{cid}/", {"last_name": "Updated"}, format="json").status_code, 200)
        self.assertEqual(manage_client.delete(f"/api/v1/customers/{cid}/").status_code, 403)

        self.as_owner()
        del_key = self.ok("post", "/api/v1/api-keys/", {
            "name": "Cust Delete", "scopes": ["customers.delete"],
        }, expect=201)["key"]
        del_client = APIClient()
        del_client.credentials(HTTP_AUTHORIZATION=f"Bearer {del_key}")
        self.assertEqual(del_client.delete(f"/api/v1/customers/{cid}/").status_code, 204)

        _, other_store = self.sign_up("cust-key-other@example.com", "Other Store")
        self.assertEqual(
            del_client.get("/api/v1/customers/", HTTP_X_STORE_ID=other_store["storeId"]).status_code,
            403,
        )


class CustomerAddressAdditionalTests(RbacTestBase):
    def setUp(self):
        super().setUp()
        self.alice_token = self._create_shopper("alice-extra@example.com", "Alice", "Extra", verified=True)
        self.bob_token = self._create_shopper("bob-extra@example.com", "Bob", "Extra", verified=True)
        self.unverified_token = self._create_shopper("unverified-extra@example.com", "Unv", "User", verified=False)

    def _create_shopper(self, email, first_name, last_name, verified=True):
        self.client.credentials()
        self.client.cookies.clear()
        r = self.client.post("/api/v1/auth/signup/", {
            "firstName": first_name,
            "lastName": last_name,
            "email": email,
            "password": "Sturdy-pass-123",
            "confirmPassword": "Sturdy-pass-123",
            "mobileNumber": "9876543210",
            "agreeTerms": True,
        }, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        if verified:
            User.objects.filter(email=email).update(email_verified_at=timezone.now())
        return r.json()["access"]

    def _addr_payload(self, **extra):
        return {
            "address_type": "shipping",
            "first_name": "Alice",
            "last_name": "Extra",
            "address_line_1": "10 Collins St",
            "city": "Melbourne",
            "state": "VIC",
            "postal_code": "3000",
            "country": "Australia",
            **extra,
        }

    def test_addresses_me_get_and_post(self):
        self.use(self.alice_token, self.store_id)
        self.assertEqual(self.ok("get", "/api/v1/customers/addresses/me/"), [])

        created = self.ok("post", "/api/v1/customers/addresses/me/", self._addr_payload(), expect=201)
        self.assertTrue(created["is_default"])

        listed = self.ok("get", "/api/v1/customers/addresses/me/")
        self.assertEqual([a["id"] for a in listed], [created["id"]])

    def test_set_default_patch_and_independent_shipping_billing_defaults(self):
        self.use(self.alice_token, self.store_id)
        ship1 = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(address_type="shipping"), expect=201)
        ship2 = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(address_type="shipping", is_default=False), expect=201)
        bill1 = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(address_type="billing"), expect=201)
        bill2 = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(address_type="billing", is_default=False), expect=201)

        self.assertTrue(ship1["is_default"])
        self.assertFalse(ship2["is_default"])
        self.assertTrue(bill1["is_default"])
        self.assertFalse(bill2["is_default"])

        # PATCH set-default on ship2 switches shipping default without disturbing billing default
        res = self.ok("patch", f"/api/v1/customers/addresses/{ship2['id']}/set-default/")
        self.assertTrue(res["is_default"])

        self.assertFalse(CustomerAddress.objects.get(pk=ship1["id"]).is_default)
        self.assertTrue(CustomerAddress.objects.get(pk=ship2["id"]).is_default)
        self.assertTrue(CustomerAddress.objects.get(pk=bill1["id"]).is_default)
        self.assertFalse(CustomerAddress.objects.get(pk=bill2["id"]).is_default)

        # POST set-default on bill2 switches billing default without disturbing shipping default
        self.ok("post", f"/api/v1/customers/addresses/{bill2['id']}/set-default/")
        self.assertTrue(CustomerAddress.objects.get(pk=ship2["id"]).is_default)
        self.assertFalse(CustomerAddress.objects.get(pk=bill1["id"]).is_default)
        self.assertTrue(CustomerAddress.objects.get(pk=bill2["id"]).is_default)

    def test_put_validation_and_whitespace_trimming(self):
        self.use(self.alice_token, self.store_id)
        addr = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(), expect=201)

        put_res = self.ok("put", f"/api/v1/customers/addresses/{addr['id']}/", {
            "address_type": "billing",
            "first_name": "  Alice  ",
            "last_name": "  Updated ",
            "company": "  Acme Pty  ",
            "address_line_1": "  22 Bourke St  ",
            "address_line_2": "  Level 3  ",
            "city": "  Sydney  ",
            "state": "  NSW  ",
            "postal_code": "  2000  ",
            "country": "  Australia  ",
            "phone": "  +61 400000000  ",
            "is_default": True,
        })
        self.assertEqual(put_res["address_type"], "billing")
        self.assertEqual(put_res["first_name"], "Alice")
        self.assertEqual(put_res["last_name"], "Updated")
        self.assertEqual(put_res["company"], "Acme Pty")
        self.assertEqual(put_res["address_line_1"], "22 Bourke St")
        self.assertEqual(put_res["address_line_2"], "Level 3")
        self.assertEqual(put_res["city"], "Sydney")
        self.assertEqual(put_res["state"], "NSW")
        self.assertEqual(put_res["postal_code"], "2000")
        self.assertEqual(put_res["country"], "Australia")
        self.assertEqual(put_res["phone"], "+61 400000000")

        self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(address_type="work"), expect=400)
        self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(postal_code="1" * 21), expect=400)

    def test_address_ownership_and_admin_edge_cases(self):
        # Anonymous gets 401
        anon = APIClient()
        for method, url, body in (
            ("get", "/api/v1/customers/addresses/", None),
            ("get", "/api/v1/customers/addresses/me/", None),
            ("post", "/api/v1/customers/addresses/me/", self._addr_payload()),
        ):
            resp = getattr(anon, method)(url, body, format="json", HTTP_X_STORE_ID=self.store_id)
            self.assertEqual(resp.status_code, 401)

        # Unverified shopper gets 403 on mutations
        self.use(self.unverified_token, self.store_id)
        self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(), expect=403)
        self.ok("post", "/api/v1/customers/addresses/me/", self._addr_payload(), expect=403)

        # Shopper creates own address, cannot create for or reassign to another customer
        self.use(self.alice_token, self.store_id)
        alice_addr = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(), expect=201)
        self.use(self.bob_token, self.store_id)
        bob_addr = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(), expect=201)

        self.use(self.alice_token, self.store_id)
        self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(customer=bob_addr["customer"]), expect=403)
        self.ok("patch", f"/api/v1/customers/addresses/{alice_addr['id']}/", {"customer": bob_addr["customer"]}, expect=403)

        # Admin without "customer" falls back to own verified customer record
        self.as_owner()
        User.objects.filter(email="owner@example.com").update(email_verified_at=timezone.now())
        owner_addr = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(), expect=201)
        self.assertEqual(
            Customer.objects.get(pk=owner_addr["customer"]).email,
            "owner@example.com",
        )

        # Admin can reassign within same store, but cross-store customer is rejected (400)
        reassigned = self.ok("patch", f"/api/v1/customers/addresses/{owner_addr['id']}/", {
            "customer": alice_addr["customer"],
        })
        self.assertEqual(reassigned["customer"], alice_addr["customer"])

        _, other_store = self.sign_up("other-addr@example.com", "Other Addr Shop")
        other_cust = self.ok("post", "/api/v1/customers/", {"first_name": "Other"}, expect=201)
        self.as_owner()
        self.ok("patch", f"/api/v1/customers/addresses/{owner_addr['id']}/", {
            "customer": other_cust["id"],
        }, expect=400)

    def test_staff_address_rbac_matrix(self):
        self.use(self.alice_token, self.store_id)
        alice_addr = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(), expect=201)

        # Staff with customers.view only (customer_support): can read Alice's address, cannot mutate Alice's address
        self.staff("addr-support@example.com", "customer_support")
        User.objects.filter(email="addr-support@example.com").update(email_verified_at=timezone.now())
        self.ok("get", f"/api/v1/customers/addresses/?customer={alice_addr['customer']}")
        self.ok("get", f"/api/v1/customers/addresses/{alice_addr['id']}/")
        self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(customer=alice_addr["customer"]), expect=403)
        self.ok("patch", f"/api/v1/customers/addresses/{alice_addr['id']}/", {"city": "Nope"}, expect=403)
        self.ok("post", f"/api/v1/customers/addresses/{alice_addr['id']}/set-default/", {}, expect=403)
        self.ok("delete", f"/api/v1/customers/addresses/{alice_addr['id']}/", expect=403)
        # Can still manage own address via /me/
        self.ok("post", "/api/v1/customers/addresses/me/", self._addr_payload(), expect=201)

        # Staff with customers.manage (marketer): can create, edit, set-default, and delete Alice's address
        self.staff("addr-marketer@example.com", "marketer")
        created = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(
            customer=alice_addr["customer"], address_type="billing",
        ), expect=201)
        self.ok("patch", f"/api/v1/customers/addresses/{created['id']}/", {"city": "Geelong"})
        self.ok("post", f"/api/v1/customers/addresses/{created['id']}/set-default/")
        self.ok("delete", f"/api/v1/customers/addresses/{created['id']}/", expect=204)


class CustomerAddressApiKeyIsolationTest(RbacTestBase):
    def setUp(self):
        super().setUp()
        # Store A setup via RbacTestBase (self.store_id / self.owner_token)
        self.as_owner()
        self.store_a = Store.objects.get(pk=self.store_id)
        User.objects.filter(email="owner@example.com").update(email_verified_at=timezone.now())

        self.customer_a = self.ok("post", "/api/v1/customers/", {
            "first_name": "Alice",
            "last_name": "StoreA",
            "email": "alice-a@example.com",
        }, expect=201)
        self.addr_a = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(
            customer=self.customer_a["id"],
            first_name="Alice",
        ), expect=201)

        # Store B setup (distinct store with its own customer and address)
        self.owner_b_token, self.store_b_info = self.sign_up("owner-b@example.com", "Store B")
        self.store_b_id = self.store_b_info["storeId"]
        self.store_b = Store.objects.get(pk=self.store_b_id)
        self.use(self.owner_b_token, self.store_b_id)
        self.customer_b = self.ok("post", "/api/v1/customers/", {
            "first_name": "Bob",
            "last_name": "StoreB",
            "email": "bob-b@example.com",
        }, expect=201)
        self.addr_b = self.ok("post", "/api/v1/customers/addresses/", self._addr_payload(
            customer=self.customer_b["id"],
            first_name="Bob",
            address_line_1="99 Store B Blvd",
        ), expect=201)

        # Also sign up an independent verified shopper on Store A for /me/ checks
        self.client.credentials()
        self.client.cookies.clear()
        r = self.client.post("/api/v1/auth/signup/", {
            "firstName": "Shopper",
            "lastName": "Verified",
            "email": "shopper-a@example.com",
            "password": "Sturdy-pass-123",
            "confirmPassword": "Sturdy-pass-123",
            "mobileNumber": "9876543211",
            "agreeTerms": True,
        }, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        User.objects.filter(email="shopper-a@example.com").update(email_verified_at=timezone.now())
        self.shopper_token = r.json()["access"]

    def _addr_payload(self, **extra):
        return {
            "address_type": "shipping",
            "first_name": "Test",
            "last_name": "User",
            "address_line_1": "10 Collins St",
            "city": "Melbourne",
            "state": "VIC",
            "postal_code": "3000",
            "country": "Australia",
            **extra,
        }

    def _make_key_client(self, scopes, name="Test Key", store_id=None, token=None):
        if token and store_id:
            self.use(token, store_id)
        else:
            self.as_owner()
        raw_key = self.ok("post", "/api/v1/api-keys/", {
            "name": name,
            "scopes": list(scopes),
        }, expect=201)["key"]
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw_key}")
        return client, raw_key

    def test_store_a_api_key_allowed_for_store_a_within_scope(self):
        view_client, _ = self._make_key_client(["customers.view"], name="View Key")

        # Without X-Store-Id -> defaults to Store A
        res = view_client.get("/api/v1/customers/addresses/")
        self.assertEqual(res.status_code, 200)
        ids = [a["id"] for a in res.json()]
        self.assertIn(self.addr_a["id"], ids)
        self.assertNotIn(self.addr_b["id"], ids)

        # With matching X-Store-Id: Store A
        detail = view_client.get(
            f"/api/v1/customers/addresses/{self.addr_a['id']}/",
            HTTP_X_STORE_ID=self.store_id,
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["id"], self.addr_a["id"])

        # Manage scope permits write operations on Store A addresses
        manage_client, _ = self._make_key_client(["customers.manage"], name="Manage Key")
        created = manage_client.post(
            "/api/v1/customers/addresses/",
            self._addr_payload(customer=self.customer_a["id"], address_type="billing"),
            format="json",
            HTTP_X_STORE_ID=self.store_id,
        )
        self.assertEqual(created.status_code, 201, created.content)
        created_id = created.json()["id"]

        patched = manage_client.patch(
            f"/api/v1/customers/addresses/{created_id}/",
            {"city": "Sydney"},
            format="json",
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.json()["city"], "Sydney")

        defaulted = manage_client.post(
            f"/api/v1/customers/addresses/{created_id}/set-default/",
            {},
            format="json",
        )
        self.assertEqual(defaulted.status_code, 200)
        self.assertTrue(defaulted.json()["is_default"])

        deleted = manage_client.delete(f"/api/v1/customers/addresses/{created_id}/")
        self.assertEqual(deleted.status_code, 204)

    def test_store_a_api_key_blocked_from_store_b_even_if_creator_owns_store_b(self):
        # Give Store A owner an active owner membership in Store B as well
        owner_a = User.objects.get(email="owner@example.com")
        StoreMembership.objects.create(
            user=owner_a,
            store=self.store_b,
            role="owner",
            status="active",
        )
        manage_client, _ = self._make_key_client(["customers.manage"], name="Cross Store Key")

        # X-Store-Id pointing to Store B -> 403 on all methods
        self.assertEqual(
            manage_client.get("/api/v1/customers/addresses/", HTTP_X_STORE_ID=self.store_b_id).status_code,
            403,
        )
        self.assertEqual(
            manage_client.get(
                f"/api/v1/customers/addresses/{self.addr_b['id']}/",
                HTTP_X_STORE_ID=self.store_b_id,
            ).status_code,
            403,
        )
        self.assertEqual(
            manage_client.post(
                "/api/v1/customers/addresses/",
                self._addr_payload(customer=self.customer_b["id"]),
                format="json",
                HTTP_X_STORE_ID=self.store_b_id,
            ).status_code,
            403,
        )
        self.assertEqual(
            manage_client.patch(
                f"/api/v1/customers/addresses/{self.addr_b['id']}/",
                {"city": "Hacked"},
                format="json",
                HTTP_X_STORE_ID=self.store_b_id,
            ).status_code,
            403,
        )
        self.assertEqual(
            manage_client.post(
                f"/api/v1/customers/addresses/{self.addr_b['id']}/set-default/",
                {},
                format="json",
                HTTP_X_STORE_ID=self.store_b_id,
            ).status_code,
            403,
        )
        self.assertEqual(
            manage_client.delete(
                f"/api/v1/customers/addresses/{self.addr_b['id']}/",
                HTTP_X_STORE_ID=self.store_b_id,
            ).status_code,
            403,
        )
        # Even without X-Store-Id, Store B's record is never reachable by Store A's key
        self.assertEqual(
            manage_client.get(f"/api/v1/customers/addresses/{self.addr_b['id']}/").status_code,
            404,
        )

    def test_missing_store_header_stays_bound_to_key_store_not_earliest_membership(self):
        # Owner of Store B (created first) is later added to Store A and mints a Store A key
        shared_user = User.objects.get(email="owner-b@example.com")
        User.objects.filter(pk=shared_user.pk).update(email_verified_at=timezone.now())
        StoreMembership.objects.create(
            user=shared_user,
            store=self.store_a,
            role="owner",
            status="active",
        )
        key_client, _ = self._make_key_client(
            ["customers.view"],
            name="Shared Owner Key",
            store_id=self.store_id,
            token=self.owner_b_token,
        )

        # Without X-Store-Id, must resolve to Store A (key's store), NOT Store B (earliest membership)
        res = key_client.get("/api/v1/customers/addresses/")
        self.assertEqual(res.status_code, 200)
        ids = [a["id"] for a in res.json()]
        self.assertIn(self.addr_a["id"], ids)
        self.assertNotIn(self.addr_b["id"], ids)
        self.assertEqual(
            key_client.get(f"/api/v1/customers/addresses/{self.addr_b['id']}/").status_code,
            404,
        )

    def test_api_key_insufficient_scope_returns_403_no_shopper_fallback(self):
        # Key with products.view only (no customers.* scope) must get 403 everywhere,
        # even though key.created_by is verified owner of Store A
        products_client, _ = self._make_key_client(["products.view"], name="Products Only")
        self.assertEqual(products_client.get("/api/v1/customers/addresses/").status_code, 403)
        self.assertEqual(products_client.get("/api/v1/customers/addresses/?customer=me").status_code, 403)
        self.assertEqual(products_client.get("/api/v1/customers/addresses/me/").status_code, 403)
        self.assertEqual(
            products_client.get(f"/api/v1/customers/addresses/{self.addr_a['id']}/").status_code,
            403,
        )
        self.assertEqual(
            products_client.post("/api/v1/customers/addresses/", self._addr_payload(), format="json").status_code,
            403,
        )
        self.assertEqual(
            products_client.post("/api/v1/customers/addresses/me/", self._addr_payload(), format="json").status_code,
            403,
        )

        # Key with customers.view only cannot perform write mutations
        view_client, _ = self._make_key_client(["customers.view"], name="View Only")
        self.assertEqual(
            view_client.post(
                "/api/v1/customers/addresses/",
                self._addr_payload(customer=self.customer_a["id"]),
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            view_client.patch(
                f"/api/v1/customers/addresses/{self.addr_a['id']}/",
                {"city": "Nope"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            view_client.post(
                f"/api/v1/customers/addresses/{self.addr_a['id']}/set-default/",
                {},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            view_client.delete(f"/api/v1/customers/addresses/{self.addr_a['id']}/").status_code,
            403,
        )

    def test_suspended_store_rejects_api_key(self):
        manage_client, raw_key = self._make_key_client(["customers.manage"], name="Suspended Store Key")
        key_obj = ApiKey.objects.get(name="Suspended Store Key", store=self.store_a)
        Store.objects.filter(pk=self.store_id).update(status="suspended")
        try:
            # Real API key auth request
            self.assertEqual(manage_client.get("/api/v1/customers/addresses/").status_code, 403)
            # Even if force_authenticate bypasses ApiKeyAuthentication, view resolves & rejects suspended store
            forced = APIClient()
            forced.force_authenticate(user=key_obj.created_by, token=key_obj)
            self.assertEqual(forced.get("/api/v1/customers/addresses/").status_code, 403)
        finally:
            Store.objects.filter(pk=self.store_id).update(status="active")

    def test_normal_user_and_shopper_me_preserved(self):
        # Verified shopper retains /me/ GET and POST on active Store A
        self.use(self.shopper_token, self.store_id)
        self.assertEqual(self.ok("get", "/api/v1/customers/addresses/me/"), [])
        created = self.ok("post", "/api/v1/customers/addresses/me/", self._addr_payload(), expect=201)
        self.assertEqual([a["id"] for a in self.ok("get", "/api/v1/customers/addresses/me/")], [created["id"]])

        # Normal Store A owner JWT still manages Store A addresses
        self.as_owner()
        owner_list = self.ok("get", "/api/v1/customers/addresses/")
        self.assertTrue(any(a["id"] == self.addr_a["id"] for a in owner_list))

    def test_api_keys_blocked_from_shopper_me_endpoints_and_require_customer(self):
        # Ensure key.created_by is email-verified and has NO Customer record in Store A yet
        self.assertFalse(
            Customer.objects.filter(store=self.store_a, email__iexact="owner@example.com").exists()
        )
        initial_customer_count = Customer.objects.count()
        initial_address_count = CustomerAddress.objects.count()

        view_client, _ = self._make_key_client(["customers.view"], name="Me View Key")
        manage_client, _ = self._make_key_client(["customers.manage"], name="Me Manage Key")

        # customers.view key -> /me/ and ?customer=me rejected with 403
        self.assertEqual(view_client.get("/api/v1/customers/addresses/me/").status_code, 403)
        self.assertEqual(view_client.post("/api/v1/customers/addresses/me/", self._addr_payload(), format="json").status_code, 403)
        self.assertEqual(view_client.get("/api/v1/customers/addresses/?customer=me").status_code, 403)

        # customers.manage key -> /me/ and ?customer=me rejected with 403
        self.assertEqual(manage_client.get("/api/v1/customers/addresses/me/").status_code, 403)
        self.assertEqual(manage_client.post("/api/v1/customers/addresses/me/", self._addr_payload(), format="json").status_code, 403)
        self.assertEqual(manage_client.get("/api/v1/customers/addresses/?customer=me").status_code, 403)

        # customers.manage key creating an address without explicit customer ID -> 400 validation error
        missing_cust = manage_client.post(
            "/api/v1/customers/addresses/",
            self._addr_payload(),
            format="json",
        )
        self.assertEqual(missing_cust.status_code, 400)
        self.assertIn("customer", missing_cust.json())

        null_cust = manage_client.post(
            "/api/v1/customers/addresses/",
            self._addr_payload(customer=None),
            format="json",
        )
        self.assertEqual(null_cust.status_code, 400)
        self.assertIn("customer", null_cust.json())

        # Verify rejected API-key calls created zero Customer or CustomerAddress rows
        self.assertEqual(Customer.objects.count(), initial_customer_count)
        self.assertEqual(CustomerAddress.objects.count(), initial_address_count)
        self.assertFalse(
            Customer.objects.filter(store=self.store_a, email__iexact="owner@example.com").exists()
        )

        # Explicit same-store customer ID still succeeds with customers.manage key
        created = manage_client.post(
            "/api/v1/customers/addresses/",
            self._addr_payload(customer=self.customer_a["id"], address_type="billing"),
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.assertEqual(created.json()["customer"], self.customer_a["id"])
        self.assertEqual(Customer.objects.count(), initial_customer_count)
        self.assertEqual(CustomerAddress.objects.count(), initial_address_count + 1)

        # Normal JWT shopper /me/ continues to work and creates shopper's own Customer + Address
        self.use(self.shopper_token, self.store_id)
        shopper_addr = self.ok("post", "/api/v1/customers/addresses/me/", self._addr_payload(), expect=201)
        self.assertEqual(
            [a["id"] for a in self.ok("get", "/api/v1/customers/addresses/me/")],
            [shopper_addr["id"]],
        )
        self.assertTrue(
            Customer.objects.filter(store=self.store_a, email__iexact="shopper-a@example.com").exists()
        )

