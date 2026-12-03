from rest_framework.test import APIClient, APITestCase

from apps.catalog.models import Brand, Collection, Product, ProductVariant
from apps.core.tests.test_flow import StoreClientMixin
from apps.core.tests.test_rbac import RbacTestBase
from apps.metafields.models import (
    Metafield, MetafieldDefinition, Metaobject, MetaobjectDefinition,
)

DEFS = "/api/v1/metafields/definitions/"
VALUES = "/api/v1/metafields/values/"
MO_DEFS = "/api/v1/metafields/metaobject-definitions/"
MOS = "/api/v1/metafields/metaobjects/"


class MetafieldTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("mf@example.com", "Meta Shop")
        self.product = Product.objects.create(store_id=self.store["storeId"], title="Tea", status="active")

    def definition(self, **extra):
        body = {"owner_type": "product", "key": "brew_time", "name": "Brew time", "type": "integer",
                "validations": {"min": 1, "max": 10}, **extra}
        return self.ok("post", DEFS, body, 201)

    def test_set_and_replace_a_value(self):
        d = self.definition()
        body = {"definition": d["id"], "owner_id": str(self.product.pk), "value": 4}
        first = self.ok("post", VALUES, body, 201)
        self.assertEqual(first["namespace"], "custom")
        again = self.ok("post", VALUES, {**body, "value": 5}, 200)
        self.assertEqual(again["id"], first["id"])
        rows = self.ok("get", f"{VALUES}?owner_id={self.product.pk}")
        self.assertEqual([r["value"] for r in rows], [5])

    def test_value_is_checked_against_the_definition(self):
        d = self.definition()
        r = self.client.post(VALUES, {"definition": d["id"], "owner_id": str(self.product.pk), "value": 99}, format="json")
        self.assertEqual(r.status_code, 400, r.content)
        r = self.client.post(VALUES, {"definition": d["id"], "owner_id": str(self.product.pk), "value": "x"}, format="json")
        self.assertEqual(r.status_code, 400, r.content)

    def test_owner_must_exist_in_this_store(self):
        d = self.definition()
        r = self.client.post(VALUES, {"definition": d["id"], "owner_id": "00000000-0000-0000-0000-000000000001", "value": 3}, format="json")
        self.assertEqual(r.status_code, 400, r.content)

    def test_duplicate_definition_refused_and_type_locked(self):
        d = self.definition()
        r = self.client.post(DEFS, {"owner_type": "product", "key": "brew_time", "name": "x", "type": "integer"}, format="json")
        self.assertEqual(r.status_code, 400, r.content)
        r = self.client.patch(f"{DEFS}{d['id']}/", {"type": "boolean"}, format="json")
        self.assertEqual(r.status_code, 400, r.content)

    def test_another_store_cannot_see_definitions(self):
        self.definition()
        self.sign_up("other@example.com", "Other Shop")
        data = self.ok("get", DEFS)
        results = data["results"] if isinstance(data, dict) else data
        self.assertEqual(results, [])


class MetaobjectTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("mo@example.com", "Object Shop")
        self.defn = self.ok("post", MO_DEFS, {
            "type": "author", "name": "Author",
            "fields": [
                {"key": "name", "name": "Name", "type": "single_line_text", "required": True},
                {"key": "born", "type": "date"},
            ],
        }, 201)

    def test_create_entry_and_validate_fields(self):
        e = self.ok("post", MOS, {"definition": self.defn["id"], "handle": "jane", "values": {"name": "Jane", "born": "1990-02-03"}}, 201)
        self.assertEqual(e["type"], "author")
        for values in ({"born": "1990-02-03"}, {"name": "J", "extra": 1}, {"name": "J", "born": "nope"}):
            r = self.client.post(MOS, {"definition": self.defn["id"], "handle": "bad", "values": values}, format="json")
            self.assertEqual(r.status_code, 400, r.content)

    def test_handle_unique_per_type(self):
        body = {"definition": self.defn["id"], "handle": "jane", "values": {"name": "Jane"}}
        self.ok("post", MOS, body, 201)
        self.assertEqual(self.client.post(MOS, body, format="json").status_code, 400)

    def test_metaobject_reference_metafield(self):
        entry = self.ok("post", MOS, {"definition": self.defn["id"], "handle": "jane", "values": {"name": "Jane"}}, 201)
        product = Product.objects.create(store_id=self.store["storeId"], title="Book", status="active")
        d = self.ok("post", DEFS, {"owner_type": "product", "key": "author", "name": "Author",
                                   "type": "metaobject_reference", "validations": {"metaobject_type": "author"}}, 201)
        self.ok("post", VALUES, {"definition": d["id"], "owner_id": str(product.pk), "value": entry["id"]}, 201)
        r = self.client.post(VALUES, {"definition": d["id"], "owner_id": str(product.pk),
                                      "value": "00000000-0000-0000-0000-000000000001"}, format="json")
        self.assertEqual(r.status_code, 400, r.content)


class MetafieldCrudAndFilterTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("mf-crud@example.com", "Meta CRUD Shop")
        self.store_id = self.store["storeId"]
        self.product = Product.objects.create(store_id=self.store_id, title="Shirt", status="active")
        self.variant = ProductVariant.objects.create(product=self.product, sku="SH-1", price="50")
        self.collection = Collection.objects.create(store_id=self.store_id, name="Summer")
        self.brand = Brand.objects.create(store_id=self.store_id, name="AcmeBrand")

    def _def(self, **extra):
        body = {
            "owner_type": "product",
            "namespace": "custom",
            "key": "material",
            "name": "Material",
            "type": "single_line_text",
            **extra,
        }
        return self.ok("post", DEFS, body, 201)

    def test_all_owner_types_and_custom_namespaces(self):
        owners = {
            "product": str(self.product.pk),
            "variant": str(self.variant.pk),
            "collection": str(self.collection.pk),
            "brand": str(self.brand.pk),
        }
        for owner_type, owner_id in owners.items():
            defn = self._def(owner_type=owner_type, namespace="specs", key="note", name=f"{owner_type} note")
            val = self.ok("post", VALUES, {"definition": defn["id"], "owner_id": owner_id, "value": f"ok-{owner_type}"}, 201)
            self.assertEqual(val["owner_type"], owner_type)
            self.assertEqual(val["namespace"], "specs")

        # Same key allowed under a different namespace for the same owner_type
        other_ns = self._def(owner_type="product", namespace="shipping", key="note", name="Shipping note")
        self.assertEqual(other_ns["namespace"], "shipping")

    def test_update_definition_allowed_and_locked_fields(self):
        d = self._def(type="integer", key="count", validations={"min": 1, "max": 10})
        updated = self.ok("patch", f"{DEFS}{d['id']}/", {
            "name": "Item count",
            "description": "Updated help",
            "validations": {"min": 2, "max": 20},
        })
        self.assertEqual(updated["name"], "Item count")
        self.assertEqual(updated["description"], "Updated help")
        self.assertEqual(updated["validations"], {"min": 2, "max": 20})

        # PUT keeping immutable fields identical succeeds
        put_res = self.ok("put", f"{DEFS}{d['id']}/", {
            "owner_type": "product",
            "namespace": "custom",
            "key": "count",
            "name": "Count PUT",
            "description": "",
            "type": "integer",
            "validations": {"min": 0},
        })
        self.assertEqual(put_res["name"], "Count PUT")

        # Changing any locked field is refused
        for field, bad_val in (
            ("owner_type", "variant"),
            ("namespace", "other"),
            ("key", "other_key"),
            ("type", "single_line_text"),
        ):
            r = self.client.patch(f"{DEFS}{d['id']}/", {field: bad_val}, format="json")
            self.assertEqual(r.status_code, 400, field)

    def test_update_and_clear_metafield_value_and_immutability(self):
        d = self._def(type="integer", key="score", validations={"min": 0, "max": 100})
        d2 = self._def(type="integer", key="other_score")
        val = self.ok("post", VALUES, {"definition": d["id"], "owner_id": str(self.product.pk), "value": 10}, 201)

        patched = self.ok("patch", f"{VALUES}{val['id']}/", {"value": 42})
        self.assertEqual(patched["value"], 42)

        # Invalid value rejected on PATCH
        self.ok("patch", f"{VALUES}{val['id']}/", {"value": 999}, expect=400)

        # PUT keeping same definition & owner_id and clearing value to null succeeds
        cleared = self.ok("put", f"{VALUES}{val['id']}/", {
            "definition": d["id"], "owner_id": str(self.product.pk), "value": None,
        })
        self.assertIsNone(cleared["value"])

        # Changing definition or owner_id on an existing metafield is refused
        other_prod = Product.objects.create(store_id=self.store_id, title="Pants", status="active")
        self.ok("patch", f"{VALUES}{val['id']}/", {"definition": d2["id"]}, expect=400)
        self.ok("patch", f"{VALUES}{val['id']}/", {"owner_id": str(other_prod.pk)}, expect=400)

    def test_delete_definition_cascades_and_delete_value(self):
        d1 = self._def(key="tag_a")
        d2 = self._def(key="tag_b")
        v1 = self.ok("post", VALUES, {"definition": d1["id"], "owner_id": str(self.product.pk), "value": "A"}, 201)
        v2 = self.ok("post", VALUES, {"definition": d2["id"], "owner_id": str(self.product.pk), "value": "B"}, 201)

        # Delete single value leaves definition intact
        self.ok("delete", f"{VALUES}{v2['id']}/", expect=204)
        self.assertFalse(Metafield.objects.filter(pk=v2["id"]).exists())
        self.assertTrue(MetafieldDefinition.objects.filter(pk=d2["id"]).exists())

        # Delete definition cascades to its values
        self.ok("delete", f"{DEFS}{d1['id']}/", expect=204)
        self.assertFalse(MetafieldDefinition.objects.filter(pk=d1["id"]).exists())
        self.assertFalse(Metafield.objects.filter(pk=v1["id"]).exists())

    def test_query_filters_and_cross_store_isolation(self):
        d_prod = self._def(owner_type="product", key="p_key")
        d_var = self._def(owner_type="variant", key="v_key")
        self.ok("post", VALUES, {"definition": d_prod["id"], "owner_id": str(self.product.pk), "value": "p"}, 201)
        self.ok("post", VALUES, {"definition": d_var["id"], "owner_id": str(self.variant.pk), "value": "v"}, 201)

        defs_var = self.ok("get", f"{DEFS}?owner_type=variant")
        self.assertEqual([d["id"] for d in defs_var], [d_var["id"]])

        vals_prod = self.ok("get", f"{VALUES}?owner_type=product")
        self.assertEqual([v["definition"] for v in vals_prod], [d_prod["id"]])
        vals_owner = self.ok("get", f"{VALUES}?owner_id={self.variant.pk}")
        self.assertEqual([v["definition"] for v in vals_owner], [d_var["id"]])
        vals_def = self.ok("get", f"{VALUES}?definition={d_prod['id']}")
        self.assertEqual([v["owner_id"] for v in vals_def], [str(self.product.pk)])

        # Cross-store references & filters on Store B
        _, store_b = self.sign_up("mf-other@example.com", "Other Meta Shop")
        prod_b = Product.objects.create(store_id=store_b["storeId"], title="B Item", status="active")
        d_b = self._def(owner_type="product", key="b_key")

        # Store B cannot attach Store A's definition or Store A's product
        self.ok("post", VALUES, {"definition": d_prod["id"], "owner_id": str(prod_b.pk), "value": "x"}, expect=400)
        self.ok("post", VALUES, {"definition": d_b["id"], "owner_id": str(self.product.pk), "value": "x"}, expect=400)

        # Store B filters with Store A's ids return empty
        self.assertEqual(self.ok("get", f"{VALUES}?owner_id={self.product.pk}"), [])
        self.assertEqual(self.ok("get", f"{VALUES}?definition={d_prod['id']}"), [])


class MetafieldTypeValidationTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("mf-types@example.com", "Meta Types Shop")
        self.product = Product.objects.create(store_id=self.store["storeId"], title="Item", status="active")

    def _check_type(self, key, type_, validations, valid_cases, invalid_cases):
        defn = self.ok("post", DEFS, {
            "owner_type": "product",
            "key": key,
            "name": key,
            "type": type_,
            "validations": validations,
        }, 201)
        for sent, expected in valid_cases:
            res = self.client.post(
                VALUES, {"definition": defn["id"], "owner_id": str(self.product.pk), "value": sent}, format="json",
            )
            self.assertIn(res.status_code, (200, 201), (key, sent, res.content))
            self.assertEqual(res.json()["value"], expected, (key, sent))
        for bad in invalid_cases:
            r = self.client.post(
                VALUES, {"definition": defn["id"], "owner_id": str(self.product.pk), "value": bad}, format="json",
            )
            self.assertEqual(r.status_code, 400, (key, bad, r.content))

    def test_all_ten_value_types_validation_and_normalization(self):
        self._check_type(
            "t_single", "single_line_text", {"max_length": 5, "choices": ["S", "M", "XL"]},
            [("S", "S"), ("XL", "XL")],
            [123, "a\nb", "TOOLONG", "L"],
        )
        self._check_type(
            "t_multi", "multi_line_text", {"max_length": 10},
            [("hi\nthere", "hi\nthere")],
            [42, "01234567890"],
        )
        self._check_type(
            "t_int", "integer", {"min": 1, "max": 5},
            [(1, 1), (5, 5)],
            [True, False, 1.5, "3", 0, 6],
        )
        self._check_type(
            "t_dec", "decimal", {"min": 0, "max": 10},
            [("2.50", "2.50"), (10, "10")],
            [True, "abc", "NaN", "Infinity", "-0.01", "10.01"],
        )
        self._check_type(
            "t_bool", "boolean", {},
            [(True, True), (False, False)],
            ["true", 1, 0],
        )
        self._check_type(
            "t_date", "date", {},
            [("2026-01-31", "2026-01-31")],
            ["2026-02-30", "31-01-2026", 20260131],
        )
        self._check_type(
            "t_url", "url", {},
            [("https://example.com/path", "https://example.com/path"), ("http://example.com", "http://example.com")],
            ["ftp://example.com", "not-a-url", 123],
        )
        self._check_type(
            "t_color", "color", {},
            [("#AbC", "#abc"), ("#1A2B3C", "#1a2b3c")],
            ["red", "#12345", "#gggggg", 123],
        )
        self._check_type(
            "t_json", "json", {},
            [({"a": [1, True]}, {"a": [1, True]}), ([1, 2], [1, 2])],
            [],
        )

        # metaobject_reference: valid target, wrong metaobject_type, non-UUID
        author_def = self.ok("post", MO_DEFS, {
            "type": "author", "name": "Author", "fields": [{"key": "name", "type": "single_line_text"}],
        }, 201)
        publisher_def = self.ok("post", MO_DEFS, {
            "type": "publisher", "name": "Publisher", "fields": [{"key": "name", "type": "single_line_text"}],
        }, 201)
        author = self.ok("post", MOS, {
            "definition": author_def["id"], "handle": "a1", "values": {"name": "Alice"},
        }, 201)
        publisher = self.ok("post", MOS, {
            "definition": publisher_def["id"], "handle": "p1", "values": {"name": "Press"},
        }, 201)
        self._check_type(
            "t_ref", "metaobject_reference", {"metaobject_type": "author"},
            [(author["id"], author["id"])],
            ["not-a-uuid", publisher["id"]],
        )

    def test_definition_slug_and_validations_schema_errors(self):
        for bad_body in (
            {"owner_type": "product", "namespace": "BadNs", "key": "ok", "name": "X", "type": "integer"},
            {"owner_type": "product", "namespace": "ok", "key": "bad-key", "name": "X", "type": "integer"},
            {"owner_type": "product", "namespace": "ok", "key": "ok_2", "name": "X", "type": "integer", "validations": []},
            {"owner_type": "unknown", "key": "ok", "name": "X", "type": "integer"},
            {"owner_type": "product", "key": "ok", "name": "X", "type": "unknown"},
        ):
            self.ok("post", DEFS, bad_body, expect=400)


class MetaobjectCrudAndValidationTests(StoreClientMixin, APITestCase):
    def setUp(self):
        self.token, self.store = self.sign_up("mo-crud@example.com", "MO CRUD Shop")
        self.defn = self.ok("post", MO_DEFS, {
            "type": "designer",
            "name": "Designer",
            "fields": [
                {"key": "name", "name": "Name", "type": "single_line_text", "required": True},
                {"key": "bio", "type": "multi_line_text"},
            ],
        }, 201)

    def test_metaobject_definition_update_delete_cascade_and_entry_count(self):
        # Duplicate type in same store refused
        self.ok("post", MO_DEFS, {
            "type": "designer", "name": "Dup", "fields": [{"key": "a", "type": "boolean"}],
        }, expect=400)

        # Create entries -> entry_count updates
        e1 = self.ok("post", MOS, {
            "definition": self.defn["id"], "handle": "ada", "status": "active", "values": {"name": "Ada"},
        }, 201)
        e2 = self.ok("post", MOS, {
            "definition": self.defn["id"], "handle": "bob", "status": "draft", "values": {"name": "Bob"},
        }, 201)
        self.assertEqual(self.ok("get", f"{MO_DEFS}{self.defn['id']}/")["entry_count"], 2)

        # Update metaobject definition allowed fields; changing type refused
        updated_def = self.ok("patch", f"{MO_DEFS}{self.defn['id']}/", {
            "name": "Lead Designer",
            "description": "Updated",
            "fields": [
                {"key": "name", "name": "Full Name", "type": "single_line_text", "required": True},
                {"key": "bio", "type": "multi_line_text"},
                {"key": "active", "type": "boolean"},
            ],
        })
        self.assertEqual(updated_def["name"], "Lead Designer")
        self.assertEqual(len(updated_def["fields"]), 3)
        self.ok("patch", f"{MO_DEFS}{self.defn['id']}/", {"type": "artist"}, expect=400)

        # Delete one entry decrements entry_count
        self.ok("delete", f"{MOS}{e2['id']}/", expect=204)
        self.assertFalse(Metaobject.objects.filter(pk=e2["id"]).exists())
        self.assertEqual(self.ok("get", f"{MO_DEFS}{self.defn['id']}/")["entry_count"], 1)

        # Delete metaobject definition cascades to remaining entries
        self.ok("delete", f"{MO_DEFS}{self.defn['id']}/", expect=204)
        self.assertFalse(MetaobjectDefinition.objects.filter(pk=self.defn["id"]).exists())
        self.assertFalse(Metaobject.objects.filter(pk=e1["id"]).exists())

    def test_metaobject_definition_field_list_validation_errors(self):
        bad_field_lists = [
            [],
            "not-a-list",
            ["not-a-dict"],
            [{"key": "Bad-Key", "type": "single_line_text"}],
            [{"key": "dup", "type": "single_line_text"}, {"key": "dup", "type": "integer"}],
            [{"key": "valid", "type": "made_up_type"}],
            [{"key": "valid", "type": "integer", "validations": ["bad"]}],
        ]
        for fields in bad_field_lists:
            self.ok("post", MO_DEFS, {"type": "t_bad", "name": "Bad", "fields": fields}, expect=400)

    def test_metaobject_update_filters_and_definition_lock(self):
        other_def = self.ok("post", MO_DEFS, {
            "type": "studio", "name": "Studio", "fields": [{"key": "title", "type": "single_line_text"}],
        }, 201)
        e1 = self.ok("post", MOS, {
            "definition": self.defn["id"], "handle": "d-one", "status": "active", "values": {"name": "One"},
        }, 201)
        e2 = self.ok("post", MOS, {
            "definition": self.defn["id"], "handle": "d-two", "status": "draft", "values": {"name": "Two"},
        }, 201)
        self.ok("post", MOS, {
            "definition": other_def["id"], "handle": "s-one", "status": "active", "values": {"title": "S1"},
        }, 201)

        # Filters: ?definition=, ?type=, ?status=
        self.assertEqual(len(self.ok("get", f"{MOS}?definition={self.defn['id']}")), 2)
        self.assertEqual(len(self.ok("get", f"{MOS}?type=studio")), 1)
        self.assertEqual([e["id"] for e in self.ok("get", f"{MOS}?status=draft")], [e2["id"]])

        # PATCH/PUT entry updates handle, status, values
        patched = self.ok("patch", f"{MOS}{e1['id']}/", {
            "handle": "d-one-new",
            "status": "draft",
            "values": {"name": "One Updated", "bio": "Line 1\nLine 2"},
        })
        self.assertEqual(patched["handle"], "d-one-new")
        self.assertEqual(patched["status"], "draft")
        self.assertEqual(patched["values"]["bio"], "Line 1\nLine 2")

        # Duplicate handle on update refused; changing definition refused; non-dict values refused
        self.ok("patch", f"{MOS}{e1['id']}/", {"handle": "d-two"}, expect=400)
        self.ok("patch", f"{MOS}{e1['id']}/", {"definition": other_def["id"]}, expect=400)
        self.ok("patch", f"{MOS}{e1['id']}/", {"values": ["bad"]}, expect=400)

    def test_cross_store_metaobject_isolation_and_reference_rejected(self):
        store_a_entry = self.ok("post", MOS, {
            "definition": self.defn["id"], "handle": "ada", "values": {"name": "Ada"},
        }, 201)

        _, store_b = self.sign_up("mo-other@example.com", "MO Other Shop")
        # Same type is allowed in Store B
        self.ok("post", MO_DEFS, {
            "type": "designer", "name": "Designer", "fields": [{"key": "name", "type": "single_line_text"}],
        }, 201)
        # Store B cannot create an entry under Store A's definition
        self.ok("post", MOS, {
            "definition": self.defn["id"], "handle": "ada", "values": {"name": "Ada"},
        }, expect=400)
        # Store B cannot reference Store A's metaobject in a metaobject_reference metafield
        prod_b = Product.objects.create(store_id=store_b["storeId"], title="B Prod", status="active")
        ref_def_b = self.ok("post", DEFS, {
            "owner_type": "product", "key": "designer", "name": "Designer", "type": "metaobject_reference",
        }, 201)
        self.ok("post", VALUES, {
            "definition": ref_def_b["id"], "owner_id": str(prod_b.pk), "value": store_a_entry["id"],
        }, expect=400)
        self.assertEqual(self.ok("get", f"{MOS}?definition={self.defn['id']}"), [])


class MetafieldPermissionTests(RbacTestBase):
    def setUp(self):
        super().setUp()
        self.product = Product.objects.create(store_id=self.store_id, title="Ring", status="active")
        self.defn = self.ok("post", DEFS, {
            "owner_type": "product", "key": "metal", "name": "Metal", "type": "single_line_text",
        }, 201)
        self.val = self.ok("post", VALUES, {
            "definition": self.defn["id"], "owner_id": str(self.product.pk), "value": "Gold",
        }, 201)
        self.mo_def = self.ok("post", MO_DEFS, {
            "type": "material", "name": "Material", "fields": [{"key": "label", "type": "single_line_text"}],
        }, 201)
        self.mo = self.ok("post", MOS, {
            "definition": self.mo_def["id"], "handle": "gold", "values": {"label": "Gold"},
        }, 201)

    def _custom_role(self, name, permissions):
        self.as_owner()
        role = self.ok("post", "/api/v1/roles/", {"name": name, "permissions": permissions}, expect=201)
        self.roles[name] = role

    def test_anonymous_and_non_member_rejected_across_all_endpoints(self):
        endpoints = (
            DEFS, f"{DEFS}{self.defn['id']}/",
            VALUES, f"{VALUES}{self.val['id']}/",
            MO_DEFS, f"{MO_DEFS}{self.mo_def['id']}/",
            MOS, f"{MOS}{self.mo['id']}/",
        )
        anon = APIClient()
        for url in endpoints:
            self.assertEqual(anon.get(url, HTTP_X_STORE_ID=self.store_id).status_code, 401)
            self.assertEqual(anon.post(url, {}, format="json", HTTP_X_STORE_ID=self.store_id).status_code, 401)

        outsider_token, _ = self.sign_up("mf-outsider@example.com", "Outsider")
        self.use(outsider_token, self.store_id)
        for url in endpoints:
            self.ok("get", url, expect=403)
            self.ok("post", url, {}, expect=403)

    def test_products_view_manage_and_delete_permissions(self):
        # No products permissions (marketer) -> 403 everywhere
        self.staff("mf-marketer@example.com", "marketer")
        for url in (DEFS, VALUES, MO_DEFS, MOS):
            self.ok("get", url, expect=403)
            self.ok("post", url, {}, expect=403)

        # products.view only (customer_support) -> GET 200, writes & delete 403
        self.staff("mf-support@example.com", "customer_support")
        for list_url, detail_url in (
            (DEFS, f"{DEFS}{self.defn['id']}/"),
            (VALUES, f"{VALUES}{self.val['id']}/"),
            (MO_DEFS, f"{MO_DEFS}{self.mo_def['id']}/"),
            (MOS, f"{MOS}{self.mo['id']}/"),
        ):
            self.ok("get", list_url, expect=200)
            self.ok("get", detail_url, expect=200)
            self.ok("post", list_url, {}, expect=403)
            self.ok("patch", detail_url, {}, expect=403)
            self.ok("delete", detail_url, expect=403)

        # products.manage (without products.delete) -> create/update OK, DELETE 403
        self._custom_role("Meta Editor", ["products.view", "products.manage"])
        self.staff("mf-editor@example.com", "Meta Editor")
        d_new = self.ok("post", DEFS, {
            "owner_type": "product", "key": "finish", "name": "Finish", "type": "single_line_text",
        }, 201)
        self.ok("patch", f"{DEFS}{d_new['id']}/", {"name": "Finish Updated"})
        v_new = self.ok("post", VALUES, {
            "definition": d_new["id"], "owner_id": str(self.product.pk), "value": "Matte",
        }, 201)
        self.ok("patch", f"{VALUES}{v_new['id']}/", {"value": "Gloss"})
        md_new = self.ok("post", MO_DEFS, {
            "type": "finish_opt", "name": "Finish Opt", "fields": [{"key": "title", "type": "single_line_text"}],
        }, 201)
        self.ok("patch", f"{MO_DEFS}{md_new['id']}/", {"name": "Finish Option"})
        m_new = self.ok("post", MOS, {
            "definition": md_new["id"], "handle": "matte", "values": {"title": "Matte"},
        }, 201)
        self.ok("patch", f"{MOS}{m_new['id']}/", {"status": "draft"})

        for detail_url in (
            f"{DEFS}{d_new['id']}/",
            f"{VALUES}{v_new['id']}/",
            f"{MO_DEFS}{md_new['id']}/",
            f"{MOS}{m_new['id']}/",
        ):
            self.ok("delete", detail_url, expect=403)

        # products.delete (merchandiser) -> DELETE 204
        self.staff("mf-merch@example.com", "merchandiser")
        self.ok("delete", f"{MOS}{m_new['id']}/", expect=204)
        self.ok("delete", f"{MO_DEFS}{md_new['id']}/", expect=204)
        self.ok("delete", f"{VALUES}{v_new['id']}/", expect=204)
        self.ok("delete", f"{DEFS}{d_new['id']}/", expect=204)

    def test_api_keys_are_rejected_on_metafields_endpoints(self):
        self.as_owner()
        key = self.ok("post", "/api/v1/api-keys/", {
            "name": "Product Key", "scopes": ["products.manage", "products.delete"],
        }, expect=201)["key"]

        for hdr in ({"HTTP_AUTHORIZATION": f"Bearer {key}"}, {"HTTP_X_API_KEY": key}):
            client = APIClient()
            client.credentials(**hdr)
            for url in (DEFS, VALUES, MO_DEFS, MOS):
                self.assertEqual(client.get(url).status_code, 403)
                self.assertEqual(client.post(url, {}, format="json").status_code, 403)

