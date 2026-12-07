import unittest
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase

from apps.catalog.models import Product
from apps.core.tests.test_flow import StoreClientMixin
from apps.customers.models import Customer
from apps.orders.models import Order
from apps.tenancy.models import Store

from . import services
from .models import Discount, DiscountCode, OrderDiscount

URL = "/api/v1/discounts/"


class DiscountValidationApiTests(StoreClientMixin, APITestCase):
    def setUp(self):
        _, store = self.sign_up("discounts@example.com", "Discount Store")
        self.store = Store.objects.get(pk=store["storeId"])

    def payload(self, **extra):
        return {"name": "Ten off", "discount_type": "percentage", "value": "10", **extra}

    def refused(self, field, **extra):
        r = self.client.post(URL, self.payload(**extra), format="json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn(field, r.data)
        self.assertEqual(Discount.objects.count(), 0)

    def test_negative_value_is_refused(self):
        self.refused("value", value="-1")
        self.refused("value", discount_type="fixed_amount", value="-0.01")

    def test_negative_optional_amounts_are_refused(self):
        self.refused("minimum_order_amount", minimum_order_amount="-1")
        self.refused("maximum_discount_amount", maximum_discount_amount="-5")

    def test_usage_limits_below_one_are_refused(self):
        for bad in (0, -1):
            self.refused("usage_limit", usage_limit=bad)
            self.refused("per_customer_limit", per_customer_limit=bad)

    def test_percentage_above_100_is_still_refused(self):
        self.refused("value", value="101")

    def test_zero_and_positive_values_are_accepted(self):
        d = self.ok("post", URL, self.payload(
            value="0", minimum_order_amount="0", maximum_discount_amount="0",
        ), expect=201)
        self.assertEqual((d["value"], d["minimum_order_amount"], d["maximum_discount_amount"]), ("0.00", "0.00", "0.00"))

        d = self.ok("post", URL, self.payload(
            name="Fixed off", discount_type="fixed_amount", value="150", minimum_order_amount="500",
            maximum_discount_amount="100", usage_limit=1, per_customer_limit=1,
        ), expect=201)
        self.assertEqual((d["usage_limit"], d["per_customer_limit"]), (1, 1))

    def test_optional_fields_accept_null(self):
        d = self.ok("post", URL, self.payload(
            minimum_order_amount=None, maximum_discount_amount=None, usage_limit=None, per_customer_limit=None,
        ), expect=201)
        for field in ("minimum_order_amount", "maximum_discount_amount", "usage_limit", "per_customer_limit"):
            self.assertIsNone(d[field], field)

    def test_update_with_negative_values_is_refused(self):
        d = self.ok("post", URL, self.payload(), expect=201)
        for field, bad in (("value", "-1"), ("minimum_order_amount", "-1"),
                           ("maximum_discount_amount", "-1"), ("usage_limit", 0), ("per_customer_limit", 0)):
            r = self.client.patch(f"{URL}{d['id']}/", {field: bad}, format="json")
            self.assertEqual(r.status_code, 400, field)
            self.assertIn(field, r.data)
        self.assertEqual(Discount.objects.get(pk=d["id"]).value, Decimal("10.00"))


class DiscountConstraintTests(StoreClientMixin, APITestCase):
    """The database refuses bad values even when the API is bypassed."""

    def setUp(self):
        _, store = self.sign_up("constraints@example.com", "Constraint Store")
        self.store = Store.objects.get(pk=store["storeId"])

    def make(self, **extra):
        fields = dict(
            store=self.store, name="X", discount_type="fixed_amount", value=Decimal("5"),
            starts_at=timezone.now() - timedelta(days=1), is_active=True, is_deleted=False,
        )
        fields.update(extra)
        return Discount.objects.create(**fields)

    def test_invalid_values_violate_check_constraints(self):
        for bad in (
            {"discount_type": "invalid"},
            {"discount_type": "percentage", "value": Decimal("100.01")},
            {"ends_at": timezone.now() - timedelta(days=2)},
            {"value": Decimal("-1")},
            {"minimum_order_amount": Decimal("-1")},
            {"maximum_discount_amount": Decimal("-1")},
            {"usage_limit": 0},
            {"per_customer_limit": 0},
        ):
            with self.subTest(bad=bad), self.assertRaises(IntegrityError), transaction.atomic():
                self.make(**bad)
        self.assertEqual(Discount.objects.count(), 0)

    def test_null_zero_and_minimum_values_satisfy_constraints(self):
        self.make(name="Baseline")
        self.make(name="Y", value=Decimal("0"), minimum_order_amount=Decimal("0"), maximum_discount_amount=Decimal("0"),
                  usage_limit=1, per_customer_limit=1)
        self.assertEqual(Discount.objects.count(), 2)


class AmountForRoundingTests(SimpleTestCase):
    def test_percentage_rounds_half_up_like_tax(self):
        discount = Discount(discount_type="percentage", value=Decimal("5"))
        self.assertEqual(services.amount_for(discount, "0.50"), Decimal("0.03"))
        self.assertEqual(services.amount_for(discount, "0.30"), Decimal("0.02"))


class AllDiscountTypesAmountForTests(SimpleTestCase):
    """percentage and fixed_amount (order-level) need no saved row; buy_x_get_y
    and its product roles are covered in BuyXGetYTests, which needs real products."""

    def test_percentage_off_the_order(self):
        discount = Discount(discount_type="percentage", value=Decimal("20"))
        self.assertEqual(services.amount_for(discount, "250.00"), Decimal("50.00"))

    def test_fixed_amount_off_the_order(self):
        discount = Discount(discount_type="fixed_amount", value=Decimal("30"))
        self.assertEqual(services.amount_for(discount, "100.00"), Decimal("30.00"))

    def test_fixed_amount_off_the_order_cannot_exceed_the_subtotal(self):
        discount = Discount(discount_type="fixed_amount", value=Decimal("500"))
        self.assertEqual(services.amount_for(discount, "100.00"), Decimal("100.00"))

    def test_maximum_discount_amount_caps_a_percentage_discount(self):
        discount = Discount(discount_type="percentage", value=Decimal("50"), maximum_discount_amount=Decimal("20"))
        self.assertEqual(services.amount_for(discount, "100.00"), Decimal("20.00"))

    def test_free_shipping_is_a_fixed_amount_discount_of_zero(self):
        discount = Discount(discount_type="fixed_amount", value=Decimal("0"))
        self.assertTrue(services.is_free_shipping(discount))
        self.assertEqual(services.amount_for(discount, "500.00"), Decimal("0.00"))

    def test_is_free_shipping_needs_both_fixed_type_and_zero_value(self):
        self.assertFalse(services.is_free_shipping(Discount(discount_type="percentage", value=Decimal("0"))))
        self.assertFalse(services.is_free_shipping(Discount(discount_type="fixed_amount", value=Decimal("5"))))


class MinimumOrderAmountTests(SimpleTestCase):
    def test_just_below_the_minimum_is_refused(self):
        discount = Discount(discount_type="fixed_amount", value=Decimal("10"), minimum_order_amount=Decimal("100"))
        with self.assertRaises(ValidationError):
            services.amount_for(discount, "99.99")

    def test_exactly_at_the_minimum_is_accepted(self):
        discount = Discount(discount_type="fixed_amount", value=Decimal("10"), minimum_order_amount=Decimal("100"))
        self.assertEqual(services.amount_for(discount, "100.00"), Decimal("10.00"))


class BuyXGetYTests(StoreClientMixin, APITestCase):
    """buy_quantity/get_quantity and the buy/get product roles from migration 0005."""

    def setUp(self):
        _, store = self.sign_up("bxgy@example.com", "BXGY Shop")
        self.store = Store.objects.get(pk=store["storeId"])
        self.buy = self._product("Buy shirt", "BUY-1", "300")
        self.cheap = self._product("Cheap sock", "GET-1", "50")
        self.pricey = self._product("Pricey sock", "GET-2", "80")
        self.discount = self._bxgy_discount(buy_quantity=2, get_quantity=1)

    def _product(self, title, sku, price):
        data = self.ok("post", "/api/v1/catalog/products/", {"title": title, "sku": sku, "price": price}, expect=201)
        return Product.objects.get(pk=data["id"])

    def _bxgy_discount(self, buy_quantity, get_quantity):
        data = self.ok("post", URL, {
            "name": "B2G1", "discount_type": "buy_x_get_y", "value": "0",
            "buy_quantity": buy_quantity, "get_quantity": get_quantity,
            "buy_products": [str(self.buy.pk)],
            "get_products": [str(self.cheap.pk), str(self.pricey.pk)],
        }, expect=201)
        return Discount.objects.get(pk=data["id"])

    def _item(self, product, quantity, unit_price):
        return {"product_id": product.pk, "quantity": quantity, "unit_price": Decimal(unit_price)}

    def test_cheapest_eligible_item_is_given_free(self):
        items = [self._item(self.buy, 2, "300"), self._item(self.cheap, 1, "50"), self._item(self.pricey, 1, "80")]
        amount = services.amount_for(self.discount, "730.00", items=items)
        self.assertEqual(amount, Decimal("50.00"))  # the cheaper of the two "get" items

    def test_buy_quantity_just_below_and_exactly_at_the_minimum(self):
        with self.assertRaises(ValidationError):
            services.amount_for(self.discount, "350.00", items=[
                self._item(self.buy, 1, "300"), self._item(self.cheap, 1, "50"),
            ])
        amount = services.amount_for(self.discount, "650.00", items=[
            self._item(self.buy, 2, "300"), self._item(self.cheap, 1, "50"),
        ])
        self.assertEqual(amount, Decimal("50.00"))

    def test_get_quantity_caps_the_free_units_to_the_cheapest(self):
        items = [self._item(self.buy, 2, "300"), self._item(self.cheap, 3, "50")]
        amount = services.amount_for(self.discount, "750.00", items=items)
        self.assertEqual(amount, Decimal("50.00"))  # 1 free unit (get_quantity), not all 3

    def test_no_eligible_get_item_in_cart_is_refused(self):
        with self.assertRaises(ValidationError):
            services.amount_for(self.discount, "600.00", items=[self._item(self.buy, 2, "300")])

    def test_items_are_required_for_buy_x_get_y(self):
        with self.assertRaises(ValidationError):
            services.amount_for(self.discount, "600.00")

    def test_buy_and_get_roles_are_kept_separate(self):
        data = self.ok("get", f"{URL}{self.discount.pk}/")
        self.assertEqual(data["buy_products"], [str(self.buy.pk)])
        self.assertEqual(set(data["get_products"]), {str(self.cheap.pk), str(self.pricey.pk)})


class DateWindowTests(StoreClientMixin, APITestCase):
    def setUp(self):
        _, store = self.sign_up("window@example.com", "Window Shop")
        self.store = Store.objects.get(pk=store["storeId"])

    def _create(self, **extra):
        payload = {"name": "Window", "discount_type": "percentage", "value": "10", "codes": ["WINDOW"]}
        payload.update(extra)
        self.ok("post", URL, payload, expect=201)

    def _check(self, expect):
        return self.ok("post", f"{URL}check/", {"code": "WINDOW", "subtotal": "100"}, expect=expect)

    def test_discount_not_started_yet_is_refused(self):
        self._create(starts_at=(timezone.now() + timedelta(days=2)).isoformat())
        self.assertIn("code", self._check(expect=400))

    def test_discount_within_its_window_is_accepted(self):
        self._create(
            starts_at=(timezone.now() - timedelta(days=1)).isoformat(),
            ends_at=(timezone.now() + timedelta(days=1)).isoformat(),
        )
        self.assertEqual(self._check(expect=200)["amount"], "10.00")

    def test_discount_past_its_end_date_is_refused(self):
        self._create(
            starts_at=(timezone.now() - timedelta(days=2)).isoformat(),
            ends_at=(timezone.now() - timedelta(days=1)).isoformat(),
        )
        self.assertIn("code", self._check(expect=400))

    def test_discount_with_no_end_date_never_expires(self):
        self._create(starts_at=(timezone.now() - timedelta(days=365)).isoformat())
        self.assertEqual(self._check(expect=200)["amount"], "10.00")


class UsageLimitTests(StoreClientMixin, APITestCase):
    def setUp(self):
        _, store = self.sign_up("limits@example.com", "Limits Shop")
        self.store = Store.objects.get(pk=store["storeId"])
        self._n = 0

    def _discount(self, **extra):
        fields = dict(
            store=self.store, name=extra.pop("name", "D"), discount_type="percentage", value=Decimal("10"),
            starts_at=timezone.now() - timedelta(days=1), is_active=True, is_deleted=False,
        )
        fields.update(extra)
        return Discount.objects.create(**fields)

    def _code(self, discount, code):
        return DiscountCode.objects.create(discount=discount, code=code, is_active=True, is_deleted=False)

    def _order(self, customer=None):
        self._n += 1
        return Order.objects.create(
            store=self.store, order_number=str(self._n), currency_code="INR", subtotal="100.00",
            discount_amount="10.00", tax_amount="0.00", shipping_amount="0.00", total="90.00",
            status="open", fulfillment_status="unfulfilled", customer=customer,
        )

    def _use(self, discount, customer=None, code=None):
        return OrderDiscount.objects.create(
            order=self._order(customer=customer), discount=discount, discount_code=code,
            discount_amount=Decimal("10.00"), is_deleted=False,
        )

    def test_total_usage_limit_is_enforced_once_reached(self):
        discount = self._discount(usage_limit=1)
        code = self._code(discount, "ONLYONE")
        services.find_code(self.store, "ONLYONE")  # not used yet: fine
        self._use(discount, code=code)
        with self.assertRaises(ValidationError):
            services.find_code(self.store, "ONLYONE")

    def test_total_usage_limit_not_yet_reached_is_fine(self):
        discount = self._discount(usage_limit=2)
        code = self._code(discount, "TWOUSES")
        self._use(discount, code=code)
        services.find_code(self.store, "TWOUSES")  # one used, one left

    def test_per_customer_limit_is_enforced_once_reached(self):
        discount = self._discount(per_customer_limit=1)
        customer = Customer.objects.create(store=self.store, email_subscription_status="not_subscribed")
        self._use(discount, customer=customer)
        with self.assertRaises(ValidationError):
            services.check_customer_limit(discount, customer)

    def test_per_customer_limit_does_not_count_other_customers(self):
        discount = self._discount(per_customer_limit=1)
        a = Customer.objects.create(store=self.store, email_subscription_status="not_subscribed")
        b = Customer.objects.create(store=self.store, email_subscription_status="not_subscribed")
        self._use(discount, customer=a)
        services.check_customer_limit(discount, b)  # b hasn't used it: no raise

    def test_per_customer_limit_is_skipped_for_anonymous_checkouts(self):
        discount = self._discount(per_customer_limit=1)
        a = Customer.objects.create(store=self.store, email_subscription_status="not_subscribed")
        self._use(discount, customer=a)
        self._use(discount, customer=a)  # well past the limit
        services.check_customer_limit(discount, None)  # no customer to check against: no raise

    def test_times_used_ignores_soft_deleted_order_discounts(self):
        discount = self._discount(usage_limit=1)
        code = self._code(discount, "SOFTDEL")
        use = self._use(discount, code=code)
        use.is_deleted = True
        use.save(update_fields=["is_deleted"])
        self.assertEqual(services.times_used(discount), 0)
        services.find_code(self.store, "SOFTDEL")  # no longer counted: still usable


class CombinationTests(StoreClientMixin, APITestCase):
    """The discounts app places no limit here on how many discounts could be
    combined on one order - OrderDiscount has no constraint tying it to a
    single discount per order. Checkout only ever applies one discount code at
    a time (apps.commerce.services keeps a single "discount_code" slot and a
    new code replaces the old one), but that is a commerce-layer choice, not
    something this app enforces."""

    def setUp(self):
        _, store = self.sign_up("combine@example.com", "Combine Shop")
        self.store = Store.objects.get(pk=store["storeId"])
        self._n = 0

    def _discount(self, **extra):
        fields = dict(
            store=self.store, name=extra.pop("name", "Combo"), discount_type="percentage", value=Decimal("10"),
            starts_at=timezone.now() - timedelta(days=1), is_active=True, is_deleted=False,
        )
        fields.update(extra)
        return Discount.objects.create(**fields)

    def _order(self):
        self._n += 1
        return Order.objects.create(
            store=self.store, order_number=str(self._n), currency_code="INR", subtotal="100.00",
            discount_amount="10.00", tax_amount="0.00", shipping_amount="0.00", total="90.00",
            status="open", fulfillment_status="unfulfilled",
        )

    def test_two_codes_for_the_same_discount_share_one_usage_limit(self):
        discount = self._discount(usage_limit=1)
        DiscountCode.objects.create(discount=discount, code="ALPHA", is_active=True, is_deleted=False)
        beta = DiscountCode.objects.create(discount=discount, code="BETA", is_active=True, is_deleted=False)
        OrderDiscount.objects.create(
            order=self._order(), discount=discount, discount_code=beta,
            discount_amount=Decimal("10.00"), is_deleted=False,
        )
        # BETA itself was never used, but it's an alias for the same discount as ALPHA
        with self.assertRaises(ValidationError):
            services.find_code(self.store, "ALPHA")

    def test_usage_counts_are_independent_between_different_discounts(self):
        used_up = self._discount(name="Used up", usage_limit=1)
        DiscountCode.objects.create(discount=used_up, code="USEDUP", is_active=True, is_deleted=False)
        OrderDiscount.objects.create(
            order=self._order(), discount=used_up, discount_amount=Decimal("10.00"), is_deleted=False,
        )
        fresh = self._discount(name="Fresh", usage_limit=1)
        DiscountCode.objects.create(discount=fresh, code="FRESH", is_active=True, is_deleted=False)
        services.find_code(self.store, "FRESH")  # unaffected by the other discount's usage

    def test_nothing_here_stops_two_different_discounts_applying_to_one_order(self):
        order = self._order()
        ten_off = self._discount(name="Ten off", value=Decimal("10"))
        fixed_off = self._discount(name="Fixed off", discount_type="fixed_amount", value=Decimal("5"))
        OrderDiscount.objects.create(order=order, discount=ten_off, discount_amount=Decimal("10.00"), is_deleted=False)
        OrderDiscount.objects.create(order=order, discount=fixed_off, discount_amount=Decimal("5.00"), is_deleted=False)
        self.assertEqual(OrderDiscount.objects.filter(order=order, is_deleted=False).count(), 2)


class ValidationExtraTests(StoreClientMixin, APITestCase):
    def setUp(self):
        _, store = self.sign_up("validate2@example.com", "Validate Shop")
        self.store = Store.objects.get(pk=store["storeId"])

    def payload(self, **extra):
        return {"name": "Extra", "discount_type": "percentage", "value": "10", **extra}

    def test_end_before_start_is_refused(self):
        now = timezone.now()
        r = self.client.post(URL, self.payload(
            starts_at=now.isoformat(), ends_at=(now - timedelta(hours=1)).isoformat(),
        ), format="json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("ends_at", r.data)

    def test_end_equal_to_start_is_refused(self):
        now = timezone.now()
        r = self.client.post(URL, self.payload(starts_at=now.isoformat(), ends_at=now.isoformat()), format="json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("ends_at", r.data)

    def test_buy_x_get_y_requires_its_own_quantities(self):
        base = {"name": "Needs fields", "discount_type": "buy_x_get_y", "value": "0"}
        for missing, extra in (("buy_quantity", {"get_quantity": 1}), ("get_quantity", {"buy_quantity": 1})):
            r = self.client.post(URL, {**base, **extra}, format="json")
            self.assertEqual(r.status_code, 400, extra)
            self.assertIn(missing, r.data)

    def test_buy_x_get_y_requires_buy_and_get_products(self):
        product = self.ok("post", "/api/v1/catalog/products/", {"title": "P", "sku": "P-1", "price": "10"}, expect=201)
        base = {
            "name": "Needs products", "discount_type": "buy_x_get_y", "value": "0",
            "buy_quantity": 1, "get_quantity": 1,
        }
        r = self.client.post(URL, base, format="json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("buy_products", r.data)

        r = self.client.post(URL, {**base, "buy_products": [product["id"]]}, format="json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("get_products", r.data)

    def test_code_from_another_store_is_rejected(self):
        self.ok("post", URL, self.payload(codes=["OTHERSTORE"]), expect=201)
        self.sign_up("other-store@example.com", "Other Store")  # switches the active store
        r = self.ok("post", f"{URL}check/", {"code": "OTHERSTORE", "subtotal": "10"}, expect=400)
        self.assertIn("code", r)

    def test_products_field_is_scoped_to_the_store(self):
        foreign_product = self.ok(
            "post", "/api/v1/catalog/products/", {"title": "Mine", "sku": "MINE-1", "price": "10"}, expect=201,
        )
        self.sign_up("other-store2@example.com", "Other Store 2")  # switches the active store
        r = self.client.post(URL, self.payload(products=[foreign_product["id"]]), format="json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("products", r.data)


class ProductScopedDiscountBugTest(StoreClientMixin, APITestCase):
    """Known gap, not fixed here: DiscountSerializer's `products` field is
    documented as "Limit the discount to these products (empty = whole
    order)" (see serializers.py), but services.amount_for() never reads
    discount.products for percentage/fixed discounts - it always discounts
    whatever subtotal it is given. A discount meant for a single product ends
    up discounting the whole cart."""

    def setUp(self):
        _, store = self.sign_up("scopedbug@example.com", "Scoped Bug Shop")
        self.store = Store.objects.get(pk=store["storeId"])
        p1 = self.ok("post", "/api/v1/catalog/products/", {"title": "P1", "sku": "P1-1", "price": "100"}, expect=201)
        data = self.ok("post", URL, {
            "name": "20% off P1 only", "discount_type": "percentage", "value": "20", "products": [p1["id"]],
        }, expect=201)
        self.discount = Discount.objects.get(pk=data["id"])

    @unittest.expectedFailure
    def test_discount_scoped_to_one_product_should_not_discount_the_rest_of_the_cart(self):
        # Cart: the discounted product (100) plus an unrelated product (100) = 200 subtotal.
        # Intended: 20% of just P1's own line (100) = 20.00.
        amount = services.amount_for(self.discount, "200.00")
        self.assertEqual(amount, Decimal("20.00"))  # actual result today is 40.00 (20% of the whole cart)


class StaffPermissionTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.owner_token, store = self.sign_up("discperm@example.com", "Disc Perm Shop")
        self.store_id = store["storeId"]

    def _roles(self):
        return {r["key"] or r["name"]: r for r in self.ok("get", "/api/v1/roles/")}

    def _staff(self, email, *role_keys):
        token, _ = self.sign_up(email, f"{email} own store")
        self.use(self.owner_token, self.store_id)
        roles = self._roles()
        self.ok("post", "/api/v1/members/", {
            "email": email, "roleIds": [roles[k]["id"] for k in role_keys],
        }, expect=201)
        self.use(token, self.store_id)
        return token

    def test_staff_without_any_role_cannot_see_or_write_discounts(self):
        self._staff("norole@example.com")
        self.ok("get", URL, expect=403)
        self.ok("post", URL, {"name": "X", "discount_type": "percentage", "value": "1"}, expect=403)

    def test_view_only_role_can_read_but_not_write(self):
        self.use(self.owner_token, self.store_id)
        self.ok("post", "/api/v1/roles/", {"name": "Discount viewer", "permissions": ["discounts.view"]}, expect=201)
        self._staff("viewer@example.com", "Discount viewer")
        self.ok("get", URL)
        self.ok("post", URL, {"name": "X", "discount_type": "percentage", "value": "1"}, expect=403)

    def test_manage_role_can_create_update_and_delete(self):
        self._staff("marketer@example.com", "marketer")
        created = self.ok("post", URL, {"name": "M", "discount_type": "percentage", "value": "10"}, expect=201)
        self.ok("patch", f"{URL}{created['id']}/", {"value": "15"})
        self.ok("delete", f"{URL}{created['id']}/", expect=204)

    def test_check_action_only_needs_discounts_view(self):
        self.use(self.owner_token, self.store_id)
        self.ok("post", URL, {
            "name": "Staff check", "discount_type": "percentage", "value": "10", "codes": ["STAFFCHK"],
        }, expect=201)

        self._staff("norole2@example.com")
        self.ok("post", f"{URL}check/", {"code": "STAFFCHK", "subtotal": "50"}, expect=403)

        self.use(self.owner_token, self.store_id)
        self.ok("post", "/api/v1/roles/", {"name": "Viewer2", "permissions": ["discounts.view"]}, expect=201)
        self._staff("viewer2@example.com", "Viewer2")
        data = self.ok("post", f"{URL}check/", {"code": "STAFFCHK", "subtotal": "50"})
        self.assertEqual(data["amount"], "5.00")


class DiscountProductTenantIsolationTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token_a, store_a = self.sign_up("disc-a@example.com", "Store A")
        self.store_a_id = store_a["storeId"]
        self.store_a_prod_buy = self.ok(
            "post",
            "/api/v1/catalog/products/",
            {"title": "Store A Shirt", "sku": "A-SHIRT", "price": "200.00"},
            expect=201,
        )
        self.store_a_prod_get = self.ok(
            "post",
            "/api/v1/catalog/products/",
            {"title": "Store A Cap", "sku": "A-CAP", "price": "50.00"},
            expect=201,
        )
        self.disc_pct_a = self.ok(
            "post",
            URL,
            {
                "name": "Store A 10%",
                "discount_type": "percentage",
                "value": "10",
                "codes": ["SAVE10A"],
                "products": [self.store_a_prod_buy["id"]],
            },
            expect=201,
        )
        self.disc_bxgy_a = self.ok(
            "post",
            URL,
            {
                "name": "Store A BXGY",
                "discount_type": "buy_x_get_y",
                "value": "0",
                "buy_quantity": 1,
                "get_quantity": 1,
                "buy_products": [self.store_a_prod_buy["id"]],
                "get_products": [self.store_a_prod_get["id"]],
                "codes": ["BXGYA"],
            },
            expect=201,
        )

        self.token_b, store_b = self.sign_up("disc-b@example.com", "Store B")
        self.store_b_id = store_b["storeId"]
        self.store_b_prod = self.ok(
            "post",
            "/api/v1/catalog/products/",
            {"title": "Secret Store B Watch", "sku": "B-WATCH", "price": "999.00"},
            expect=201,
        )
        self.disc_b = self.ok(
            "post",
            URL,
            {
                "name": "Store B 20%",
                "discount_type": "percentage",
                "value": "20",
                "codes": ["SAVE20B"],
                "products": [self.store_b_prod["id"]],
            },
            expect=201,
        )
        self.use(self.token_a, self.store_a_id)

    def test_valid_same_store_products_work_for_check_create_and_update(self):
        # Percentage check with valid same-store item
        res = self.ok("post", f"{URL}check/", {
            "code": "SAVE10A",
            "subtotal": "200.00",
            "items": [{"product_id": self.store_a_prod_buy["id"], "quantity": 1}],
        })
        self.assertEqual(res["amount"], "20.00")

        # Buy X Get Y check computes amount using Store A's product variant price (50.00)
        bxgy_res = self.ok("post", f"{URL}check/", {
            "code": "BXGYA",
            "subtotal": "250.00",
            "items": [
                {"product_id": self.store_a_prod_buy["id"], "quantity": 1},
                {"product_id": self.store_a_prod_get["id"], "quantity": 1},
            ],
        })
        self.assertEqual(bxgy_res["amount"], "50.00")

        # Update Store A discount with Store A's product
        updated = self.ok("patch", f"{URL}{self.disc_pct_a['id']}/", {
            "products": [self.store_a_prod_buy["id"], self.store_a_prod_get["id"]],
        })
        self.assertEqual(
            set(updated["products"]),
            {self.store_a_prod_buy["id"], self.store_a_prod_get["id"]},
        )

    def test_check_rejects_store_b_product_id_without_exposing_existence_or_price(self):
        import uuid

        missing_uuid = str(uuid.uuid4())
        # Both Store B's real product ID and a nonexistent UUID must return the exact same 400 error,
        # whether the discount code is valid or invalid (prevents product enumeration oracle).
        for code in ("SAVE10A", "BXGYA", "NOPE999"):
            foreign_resp = self.client.post(f"{URL}check/", {
                "code": code,
                "subtotal": "500.00",
                "items": [{"product_id": self.store_b_prod["id"], "quantity": 1}],
            }, format="json")
            missing_resp = self.client.post(f"{URL}check/", {
                "code": code,
                "subtotal": "500.00",
                "items": [{"product_id": missing_uuid, "quantity": 1}],
            }, format="json")

            self.assertEqual(foreign_resp.status_code, 400, foreign_resp.content)
            self.assertEqual(missing_resp.status_code, 400, missing_resp.content)
            self.assertIn("items", foreign_resp.data)
            self.assertEqual(
                str(foreign_resp.data).replace(self.store_b_prod["id"], "<id>"),
                str(missing_resp.data).replace(missing_uuid, "<id>"),
            )
            self.assertNotIn("Secret Store B Watch", foreign_resp.content.decode())
            self.assertNotIn("999", foreign_resp.content.decode())

    def test_check_rejects_invalid_and_malformed_product_ids(self):
        for bad_id in ("not-a-uuid", "", None):
            r = self.client.post(f"{URL}check/", {
                "code": "SAVE10A",
                "subtotal": "100.00",
                "items": [{"product_id": bad_id, "quantity": 1}],
            }, format="json")
            self.assertEqual(r.status_code, 400, r.content)
            self.assertIn("items", r.data)

    def test_create_and_update_reject_store_b_products_across_all_product_fields(self):
        # Create percentage discount with Store B product
        r_pct = self.client.post(URL, {
            "name": "Cross Pct",
            "discount_type": "percentage",
            "value": "10",
            "products": [self.store_b_prod["id"]],
        }, format="json")
        self.assertEqual(r_pct.status_code, 400)
        self.assertIn("products", r_pct.data)

        # Create buy_x_get_y with Store B buy_products or get_products
        r_buy = self.client.post(URL, {
            "name": "Cross Buy",
            "discount_type": "buy_x_get_y",
            "value": "0",
            "buy_quantity": 1,
            "get_quantity": 1,
            "buy_products": [self.store_b_prod["id"]],
            "get_products": [self.store_a_prod_get["id"]],
        }, format="json")
        self.assertEqual(r_buy.status_code, 400)
        self.assertIn("buy_products", r_buy.data)

        r_get = self.client.post(URL, {
            "name": "Cross Get",
            "discount_type": "buy_x_get_y",
            "value": "0",
            "buy_quantity": 1,
            "get_quantity": 1,
            "buy_products": [self.store_a_prod_buy["id"]],
            "get_products": [self.store_b_prod["id"]],
        }, format="json")
        self.assertEqual(r_get.status_code, 400)
        self.assertIn("get_products", r_get.data)

        # Update Store A discounts with Store B product IDs
        u_pct = self.client.patch(f"{URL}{self.disc_pct_a['id']}/", {
            "products": [self.store_b_prod["id"]],
        }, format="json")
        self.assertEqual(u_pct.status_code, 400)
        self.assertIn("products", u_pct.data)

        u_buy = self.client.patch(f"{URL}{self.disc_bxgy_a['id']}/", {
            "buy_products": [self.store_b_prod["id"]],
        }, format="json")
        self.assertEqual(u_buy.status_code, 400)
        self.assertIn("buy_products", u_buy.data)

        u_get = self.client.patch(f"{URL}{self.disc_bxgy_a['id']}/", {
            "get_products": [self.store_b_prod["id"]],
        }, format="json")
        self.assertEqual(u_get.status_code, 400)
        self.assertIn("get_products", u_get.data)

        # Store A cannot retrieve or update Store B's discount directly
        self.assertEqual(self.client.get(f"{URL}{self.disc_b['id']}/").status_code, 404)
        self.assertEqual(self.client.patch(f"{URL}{self.disc_b['id']}/", {"value": "50"}, format="json").status_code, 404)

    def test_role_without_products_view_cannot_probe_products_via_discount_check(self):
        # Staff with discounts.view only (no products.view)
        staff_token, _ = self.sign_up("disc-viewer-only@example.com", "Viewer Only Own")
        self.use(self.token_a, self.store_a_id)
        role = self.ok("post", "/api/v1/roles/", {
            "name": "Discount Check Only",
            "permissions": ["discounts.view"],
        }, expect=201)
        self.ok("post", "/api/v1/members/", {
            "email": "disc-viewer-only@example.com",
            "roleIds": [role["id"]],
        }, expect=201)
        self.use(staff_token, self.store_a_id)

        # Without items works cleanly
        ok_resp = self.ok("post", f"{URL}check/", {"code": "SAVE10A", "subtotal": "100.00"})
        self.assertEqual(ok_resp["amount"], "10.00")

        # Referencing products requires products.view; both Store A and Store B products fail identically
        for pid in (self.store_a_prod_buy["id"], self.store_b_prod["id"]):
            r = self.client.post(f"{URL}check/", {
                "code": "SAVE10A",
                "subtotal": "100.00",
                "items": [{"product_id": pid, "quantity": 1}],
            }, format="json")
            self.assertEqual(r.status_code, 400)
            self.assertIn("items", r.data)
