import re
import threading
from decimal import Decimal, InvalidOperation

from django.db import connection, transaction
from django.db.models import Exists, OuterRef, PROTECT, ProtectedError, Q, Sum
from django.db.models.functions import Coalesce
from rest_framework.exceptions import ValidationError

from apps.audit.services import note_created, note_deleted
from apps.inventory.services import default_location, import_stock, set_available

from .models import (
    EXTRA_FIELDS,
    Category,
    Collection,
    CollectionSalesChannel,
    Product,
    ProductCollection,
    ProductImage,
    ProductSalesChannel,
    ProductTag,
    ProductVariant,
    SalesChannel,
    Tag,
    unique_handle,
)

ACTIVE = "active"
DRAFT = "draft"
ARCHIVED = "archived"
STATUSES = (ACTIVE, DRAFT, ARCHIVED)

# Product page templates a theme can render (Product.theme_template)
THEME_TEMPLATES = ("default", "featured", "minimal")

# Every store sells through these unless it adds its own
ONLINE = "online"
POS = "pos"
SHOP = "shop"
DEFAULT_CHANNELS = (("Online Store", ONLINE), ("Point of Sale", POS), ("Shop", SHOP))


def sales_channels_for(store):
    """The store's sales channels, creating the default ones the first time."""
    channels = list(SalesChannel.objects.filter(store=store).order_by("created_at"))
    if not channels:
        SalesChannel.objects.bulk_create(
            [SalesChannel(store=store, name=name, type=kind) for name, kind in DEFAULT_CHANNELS],
            ignore_conflicts=True,  # a concurrent request may have just created them
        )
        return SalesChannel.objects.filter(store=store).order_by("created_at")

    # If any default channels are missing, create them
    existing_types = {c.type for c in channels}
    missing = [
        SalesChannel(store=store, name=name, type=kind)
        for name, kind in DEFAULT_CHANNELS
        if kind not in existing_types
    ]
    if missing:
        SalesChannel.objects.bulk_create(missing, ignore_conflicts=True)
        channels = list(SalesChannel.objects.filter(store=store).order_by("created_at"))

    # Return only unique channels by (name, type)
    seen = set()
    unique = []
    for c in channels:
        key = (c.name, c.type)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


class ProductInUse(Exception):
    """The product, or one of its variants, is referenced by orders or inventory."""


class StockConfirmationRequired(ProductInUse):
    """Some of the products to delete have stock, and the caller did not confirm that it goes with them."""

    def __init__(self, count):
        self.count = count
        super().__init__(f"{count} product(s) have stock")


NO_PRICE_MESSAGE = "Enter a price for every option before making this product active."


def _price_missing(product, data, creating, was_active):
    """
    True when saving `data` would leave an option of an Active product with no price. A typed 0 is a price;
    an empty one is not. An option the form did not send a price for keeps the price it has. Making a product
    Active (it was not before) also counts an option saved at 0.00 as empty, as a saved 0.00 can't tell a typed 0
    from an empty price: type the 0 in the form to sell it for free.
    """
    existing = [] if creating else list(product.variants.order_by("created_at"))
    if not ("variants" in data or "price" in data or "weight" in data or not existing):
        # nothing about prices was sent: only making the product Active needs a look
        return (not was_active) and any(v.price == 0 for v in existing)

    rows = data.get("variants") or [{"price": data["price"]} if "price" in data else {}]
    default = data.get("price")
    by_id = {str(v.id): v for v in existing}
    by_position = not any(row.get("id") for row in rows)
    for index, row in enumerate(rows):
        if row.get("price") is not None or default is not None:
            continue  # a price was typed (0 included)
        if "price" in row or "price" in data:
            return True  # the price was sent, and empty
        variant = (existing[index] if index < len(existing) else None) if by_position else by_id.get(str(row.get("id")))
        if variant is None:
            return True  # a new option with no price
        if not was_active and variant.price == 0:
            return True  # being made Active, and the saved price may be an empty one
    return False


MAX_OPTIONS = 3


def clean_options(value):
    """
    Product.options as sent by the admin: at most 3 options, each with a name and its values in display order.
    Names and values are trimmed; blanks and case-insensitive duplicates are refused.
    """
    if not isinstance(value, list):
        raise ValidationError("Send a list of options.")
    if len(value) > MAX_OPTIONS:
        raise ValidationError(f"A product can have at most {MAX_OPTIONS} options.")
    cleaned, names = [], set()
    for option in value:
        if not isinstance(option, dict) or not isinstance(option.get("values"), list):
            raise ValidationError("Each option needs a name and a list of values.")
        name = str(option.get("name") or "").strip()
        if not name:
            raise ValidationError("Option names can't be blank.")
        if name.lower() in names:
            raise ValidationError(f'There are two options called "{name}".')
        names.add(name.lower())
        values, seen = [], set()
        for raw in option["values"]:
            text = str(raw if raw is not None else "").strip()
            if not text:
                raise ValidationError(f"{name} has a blank value.")
            if text.lower() in seen:
                raise ValidationError(f'{name} has "{text}" more than once.')
            seen.add(text.lower())
            values.append(text)
        if not values:
            raise ValidationError(f"{name} needs at least one value.")
        cleaned.append({"name": name, "values": values})
    return cleaned


def variant_options(variant):
    return (variant.metadata or {}).get("options") or {}


def variant_cost_per_item(variant):
    cost = (variant.metadata or {}).get("cost_per_item")
    return str(cost) if cost is not None else ""


def check_variant_options(product):
    """Every variant has one listed value per option of the product, and no two variants share a combination."""
    options = product.options or []
    names = [o["name"] for o in options]
    seen = set()
    for variant in product.variants.order_by("created_at"):
        chosen = variant_options(variant)
        label = variant.sku or "A variant"
        if not options:
            if chosen:
                raise ValidationError({"variants": f"{label} has option values, but the product has no options."})
            continue
        if set(chosen) != set(names):
            raise ValidationError({"variants": f"{label} needs one value for each option: {', '.join(names)}."})
        for option in options:
            value = chosen[option["name"]]
            if not value:
                raise ValidationError({"variants": f"{label} has a blank value for {option['name']}."})
            if value not in option["values"]:
                raise ValidationError({"variants": f'{label}: "{value}" isn\'t a value of {option["name"]}.'})
        combination = tuple(chosen[n].lower() for n in names)
        if combination in seen:
            raise ValidationError(
                {"variants": f"Two variants have the same options: {' / '.join(chosen[n] for n in names)}."}
            )
        seen.add(combination)


def _price(value):
    try:
        return Decimal(str(value or "0")).quantize(Decimal("0.01"))
    except InvalidOperation:
        return Decimal("0.00")


def check_skus(store, skus, exclude_product=None, exclude_variant=None, allowed_skus=None):
    """Raise a ValidationError naming any SKU that repeats in `skus` or is already used in the store."""
    skus = [s for s in skus if s]
    repeated = sorted({s for s in skus if skus.count(s) > 1})
    if repeated:
        raise ValidationError({"variants": f"SKU {', '.join(repeated)} is used more than once."})

    skus_to_check = skus
    if allowed_skus:
        skus_to_check = [s for s in skus if s not in allowed_skus]
    elif exclude_variant is not None and getattr(exclude_variant, "sku", None):
        skus_to_check = [s for s in skus if s != exclude_variant.sku]

    if not skus_to_check:
        return

    taken = ProductVariant.objects.filter(product__store=store, sku__in=skus_to_check)
    if exclude_product is not None:
        taken = taken.exclude(product=exclude_product)
    if exclude_variant is not None:
        taken = taken.exclude(pk=exclude_variant.pk)
    used = sorted(set(taken.values_list("sku", flat=True)))
    if used:
        raise ValidationError({"sku": f"SKU {', '.join(used)} is already used by another variant."})


def _named(model, store, name, field="name"):
    # Collection names may repeat (their handles are unique): use the first one
    obj = model.objects.filter(store=store, **{field: name}).order_by("pk").first()
    if obj is None:
        obj = model.objects.create(store=store, **{field: name})
        if model is Collection:
            _put_on_online_store([obj])
    return obj


def _put_on_online_store(collections):
    """New collections made from the product form or an import show on the store, like products do."""
    online = online_channels(collections[0].store) if collections else []
    CollectionSalesChannel.objects.bulk_create(
        [CollectionSalesChannel(collection=c, sales_channel=ch) for c in collections for ch in online],
        ignore_conflicts=True,
    )


# ---------------------------------------------------------------------------
# Collections. A manual collection holds the products picked for it; an
# automated one holds every product matching its rules, refreshed whenever a
# product, variant, tag or stock level changes (see signals.py). Both keep
# their products in collection_products (ProductCollection), so the store and
# the product form read them the same way.
# ---------------------------------------------------------------------------

# field: (kind, label). Text rules ignore upper/lower case.
RULE_FIELDS = {
    "product_category": ("text", "Product category"),
    "tag": ("text", "Tag"),
    "vendor": ("text", "Vendor"),
    "product_type": ("text", "Product type"),
    "price": ("number", "Price"),
    "inventory_stock": ("number", "Inventory stock"),
    "status": ("text", "Status"),
}
RULE_OPERATORS = {
    "text": ("equals", "not_equals", "contains"),
    "number": ("equals", "not_equals", "greater_than", "less_than"),
}
_TEXT_PATHS = {
    "product_category": "category__name",
    "tag": "product_tags__tag__name",
    "vendor": "vendor",
    "product_type": "product_type",
    "status": "status",
}
_NUMBER_LOOKUPS = {"equals": "exact", "greater_than": "gt", "less_than": "lt"}


def _rule_q(store, field, operator, value):
    """Q for one rule. Each rule is its own subquery, so "tag = A and tag = B" means both tags."""
    base = Product.objects.filter(store=store)
    negate = operator == "not_equals"
    if negate:
        operator = "equals"

    if field in _TEXT_PATHS:
        lookup = "icontains" if operator == "contains" else "iexact"
        matching = base.filter(**{f"{_TEXT_PATHS[field]}__{lookup}": value.strip()})
    else:
        number = Decimal(str(value))
        lookup = _NUMBER_LOOKUPS[operator]
        if field == "price":
            matching = base.filter(**{f"variants__price__{lookup}": number})
        else:  # inventory_stock: available over every variant and location
            matching = base.annotate(
                stock=Coalesce(Sum("variants__inventory_items__available"), 0)
            ).filter(**{f"stock__{lookup}": number})

    q = Q(pk__in=matching.values("pk"))
    return ~q if negate else q


def matching_products(store, rules, match="all", excluded=()):
    """The store's products matching `rules` ([{field, operator, value}]); none when there are no rules."""
    if not rules:
        return Product.objects.none()
    combined = None
    for rule in rules:
        q = _rule_q(store, rule["field"], rule["operator"], rule["value"])
        combined = q if combined is None else (combined | q if match == "any" else combined & q)
    return Product.objects.filter(store=store).filter(combined).exclude(pk__in=list(excluded))


def _rules_of(collection):
    return [{"field": r.field, "operator": r.operator, "value": r.value} for r in collection.rules.all()]


def sync_collection(collection, product_ids=None):
    """Make an automated collection's products match its rules (only `product_ids`, when given)."""
    if collection.type != Collection.AUTOMATED:
        return
    wanted = matching_products(collection.store_id, _rules_of(collection), collection.match, collection.excluded_products)
    current = ProductCollection.objects.filter(collection=collection)
    if product_ids is not None:
        wanted = wanted.filter(pk__in=product_ids)
        current = current.filter(product_id__in=product_ids)
    wanted = set(wanted.values_list("pk", flat=True))
    have = set(current.values_list("product_id", flat=True))

    if have - wanted:
        ProductCollection.objects.filter(collection=collection, product_id__in=have - wanted).delete()
    ProductCollection.objects.bulk_create(
        [ProductCollection(collection=collection, product_id=pk) for pk in wanted - have], ignore_conflicts=True,
    )


def refresh_automated_collections(store, product_ids=None):
    """Re-check the store's automated collections, for `product_ids` only when given."""
    for collection in Collection.objects.filter(store=store, type=Collection.AUTOMATED).prefetch_related("rules"):
        sync_collection(collection, product_ids)


def set_manual_products(collection, product_ids):
    """A manual collection's products: exactly `product_ids` (the store's own products only)."""
    keep = set(
        Product.objects.filter(store=collection.store_id, pk__in=product_ids).values_list("pk", flat=True)
    )
    ProductCollection.objects.filter(collection=collection).exclude(product_id__in=keep).delete()
    ProductCollection.objects.bulk_create(
        [ProductCollection(collection=collection, product_id=pk) for pk in keep], ignore_conflicts=True,
    )


# How many levels of "includes" are followed (Red Wine -> Shiraz -> Barossa Shiraz is 2)
MAX_INCLUDE_DEPTH = 10


def direct_included_ids(collection):
    """Ids of the collections ticked on `collection` itself that still exist in its store (deleted ones are skipped)."""
    wanted = {str(pk) for pk in collection.include_collections or []} - {str(collection.pk)}
    if not wanted:
        return []
    return list(Collection.objects.filter(store=collection.store_id, pk__in=wanted).values_list("pk", flat=True))


def collection_source_ids(collection):
    """
    The collections whose products show in `collection`: itself, the ones it includes, the ones those include, and
    so on down to MAX_INCLUDE_DEPTH levels. Deleted ids are skipped, each collection is listed once (so a product is
    never counted twice and a loop can't repeat). One query for the store's collections, then kept on `collection`.
    """
    cached = collection.__dict__.get("_source_ids")
    if cached is not None:
        return cached

    sources = [collection.pk]
    if collection.include_collections:
        sources += walk_included(collection.pk, collection.include_collections, include_graph(collection.store_id))
    collection.__dict__["_source_ids"] = sources
    return sources


def include_graph(store_id):
    """{collection id: ids it ticked} for every collection of the store (one query); ids are strings."""
    return {
        str(pk): [str(i) for i in included or []]
        for pk, included in Collection.objects.filter(store=store_id).values_list("pk", "include_collections")
    }


def walk_included(root, ticked, graph):
    """
    The collections reached from `ticked` through `graph`, nearest first, each once and never `root` itself.
    Deleted ids (not in `graph`) are skipped; at most MAX_INCLUDE_DEPTH levels are followed.
    """
    seen, found, level = {str(root)}, [], [str(pk) for pk in ticked]
    for _ in range(MAX_INCLUDE_DEPTH):
        following = []
        for pk in level:
            if pk in seen or pk not in graph:
                continue
            seen.add(pk)
            found.append(pk)
            following.extend(graph[pk])
        level = following
        if not level:
            break
    return found


def included_product_sources(store, ticked, exclude=()):
    """
    Products that come from the collections `ticked` (nested ones too), for the collection page's item grid.
    Returns ({product id: id of the ticked collection it comes through}, {ticked id: name}). A product shows once,
    under the first ticked collection that reaches it, and never when its id is in `exclude` (the collection's own).
    Unknown or deleted ids are skipped.
    """
    graph = include_graph(store.pk)
    ticked = [pk for pk in dict.fromkeys(str(pk) for pk in ticked) if pk in graph]
    if not ticked:
        return {}, {}
    names = {str(pk): name for pk, name in Collection.objects.filter(store=store, pk__in=ticked).values_list("pk", "name")}
    routes = {pk: [pk, *walk_included(pk, graph[pk], graph)] for pk in ticked}

    products_of = {}
    for collection_id, product_id in ProductCollection.objects.filter(
        collection_id__in={c for route in routes.values() for c in route}
    ).values_list("collection_id", "product_id"):
        products_of.setdefault(str(collection_id), []).append(str(product_id))

    taken, found = {str(pk) for pk in exclude}, {}
    for pk in ticked:
        for collection_id in routes[pk]:
            for product_id in products_of.get(collection_id, ()):
                if product_id not in taken:
                    taken.add(product_id)
                    found[product_id] = pk
    return found, names


def included_collection_ids(collection):
    """Every collection included in `collection`, nested ones too (not itself)."""
    return collection_source_ids(collection)[1:]


def collection_product_ids(collection):
    """
    Subquery of the product ids in `collection`: its own products plus those of the collections it includes, except
    the ones listed in its `excluded_products` (hidden from this collection only; the source collection keeps them).
    """
    sources = collection_source_ids(collection)
    rows = ProductCollection.objects.filter(collection_id__in=sources)
    if collection.excluded_products and len(sources) > 1:
        rows = rows.exclude(collection_id__in=sources[1:], product_id__in=list(collection.excluded_products))
    return rows.values("product_id")


def check_included_collections(store, ids, collection=None):
    """
    Raise a ValidationError unless `ids` can be ticked on `collection` (None: a collection not saved yet):
    each must be another collection of this store, and none may lead back to `collection`.
    """
    # Raised from the serializer's field check, which files the message under "include_collections"
    ids = [str(pk) for pk in dict.fromkeys(ids)]
    if collection is not None and str(collection.pk) in ids:
        raise ValidationError("A collection can't include itself.")

    names = {str(pk): name for pk, name in Collection.objects.filter(store=store, pk__in=ids).values_list("pk", "name")}
    if len(names) != len(ids):
        raise ValidationError("One or more of these collections don't exist in this store.")
    if collection is None:
        return

    # Follow the chain from every ticked collection: reaching `collection` again would be a loop
    graph = {
        str(pk): [str(i) for i in included or []]
        for pk, included in Collection.objects.filter(store=store).exclude(include_collections=[]).values_list("pk", "include_collections")
    }
    for start in ids:
        seen, todo = set(), [start]
        while todo:
            current = todo.pop()
            if current in seen:
                continue
            seen.add(current)
            if current == str(collection.pk):
                if str(collection.pk) in graph.get(start, []):
                    raise ValidationError(f"{collection.name} and {names[start]} can't include each other.")
                raise ValidationError(
                    f"{names[start]} already includes {collection.name} through other collections, "
                    f"so {collection.name} and {names[start]} can't include each other."
                )
            todo.extend(graph.get(current, []))


def forget_included_collection(collection):
    """A deleted collection is taken off every list that ticked it."""
    for other in Collection.objects.filter(store=collection.store_id).exclude(include_collections=[]):
        kept = [pk for pk in other.include_collections if str(pk) != str(collection.pk)]
        if kept != other.include_collections:
            Collection.objects.filter(pk=other.pk).update(include_collections=kept)


def published_collections(store):
    """Collections a shopper may see: Active and on the Online Store. Drafts stay hidden."""
    on_online_store = CollectionSalesChannel.objects.filter(collection=OuterRef("pk"), sales_channel__type=ONLINE)
    return (
        Collection.objects.filter(store=store, status=Collection.ACTIVE)
        .filter(Exists(on_online_store))
        .order_by("name")
    )


def published_products(store):
    """
    Products a shopper may see on the storefront: the store's Active products
    with the Online Store channel ticked. Draft and Archived stay hidden.
    """
    on_online_store = ProductSalesChannel.objects.filter(product=OuterRef("pk"), sales_channel__type=ONLINE)
    return (
        Product.objects.filter(store=store, status=ACTIVE)
        .filter(Exists(on_online_store))
        .prefetch_related("images", "variants__inventory_items")
        .order_by("-created_at")
    )


def online_channels(store):
    return [c for c in sales_channels_for(store) if c.type == ONLINE]


@transaction.atomic
def link_active_products_to_online_store(store=None):
    """
    One-time fix for products imported before imports set a channel: Active
    products with no sales channel at all are put on the Online Store.
    Products with any channel ticked are left as the owner set them.
    Returns how many products were linked.
    """
    unlisted = Product.objects.filter(status=ACTIVE, product_sales_channels__isnull=True)
    if store is not None:
        unlisted = unlisted.filter(store=store)
    links, channels = [], {}
    for product in unlisted.select_related("store"):
        if product.store_id not in channels:
            channels[product.store_id] = online_channels(product.store)
        links += [ProductSalesChannel(product=product, sales_channel=c) for c in channels[product.store_id]]
    ProductSalesChannel.objects.bulk_create(links)
    return len({link.product_id for link in links})


@transaction.atomic
def save_product(store, data, product=None, user=None):
    """
    Create or update a product from the admin form, including its
    category, collections, tags and variants, as one unit.
    """
    creating = product is None
    product = product or Product(store=store)

    for field in ("title", "description", "product_type", "vendor", "seo_title", "seo_description", "theme_template", "is_taxable", *EXTRA_FIELDS):
        if field in data:
            value = data[field]
            # Extra fields are free text: blank means "not set"
            if field in EXTRA_FIELDS:
                value = (value or "").strip() or None
            setattr(product, field, value)

    was_active = (not creating) and product.status == ACTIVE
    product.status = data.get("status", product.status or DRAFT)
    if product.status == ACTIVE and _price_missing(product, data, creating, was_active):
        raise ValidationError({"price": NO_PRICE_MESSAGE})

    # category_id: picked from the store's categories; category: a name (older clients)
    if "category_id" in data:
        product.category = data["category_id"]
    elif "category" in data:
        name = (data["category"] or "").strip()
        product.category = _named(Category, store, name) if name else None

    product.save()

    if "collections" in data:
        # Only manual collections are picked here; automated ones follow their rules
        ProductCollection.objects.filter(product=product, collection__type=Collection.MANUAL).delete()
        for name in {n.strip() for n in data["collections"] if n.strip()}:
            collection = _named(Collection, store, name)
            if collection.type == Collection.MANUAL:
                ProductCollection.objects.get_or_create(product=product, collection=collection)

    if "tags" in data:
        ProductTag.objects.filter(product=product).delete()
        for name in {n.strip() for n in data["tags"] if n.strip()}:
            ProductTag.objects.create(product=product, tag=_named(Tag, store, name))

    if "images" in data:
        # The list order is the display order; the first image is the main one
        product.images.all().delete()
        ProductImage.objects.bulk_create(
            [ProductImage(product=product, url=url, position=i) for i, url in enumerate(data["images"])]
        )

    if "sales_channels" in data:
        ProductSalesChannel.objects.filter(product=product).delete()
        ProductSalesChannel.objects.bulk_create(
            [ProductSalesChannel(product=product, sales_channel=c) for c in dict.fromkeys(data["sales_channels"])]
        )
    elif creating:
        # Like the Add product page: new products go on the Online Store unless channels are given
        ProductSalesChannel.objects.bulk_create(
            [ProductSalesChannel(product=product, sales_channel=c) for c in online_channels(store)]
        )

    # An Active product shows in the store: with no sales channel at all (e.g. imported as Draft,
    # then made Active), it goes on the Online Store. To hide a product, set it to Draft.
    if product.status == ACTIVE and not ProductSalesChannel.objects.filter(product=product).exists():
        ProductSalesChannel.objects.bulk_create(
            [ProductSalesChannel(product=product, sales_channel=c) for c in online_channels(store)]
        )

    if "variants" in data or "price" in data or "weight" in data or not product.variants.exists():
        original_skus = set(product.variants.values_list("sku", flat=True)) if product.pk else set()
        try:
            _replace_variants(product, data)
        except ProtectedError:
            raise ProductInUse("A variant that is used by orders or inventory can't be removed.")
        skus = list(product.variants.values_list("sku", flat=True))
        if not all(skus):
            raise ValidationError({"sku": "Every product needs a SKU."})
        check_skus(store, skus, exclude_product=product, allowed_skus=original_skus)

    if "options" in data:
        product.options = data["options"]
        product.save(update_fields=["options", "updated_at"])
    if "options" in data or "variants" in data:
        check_variant_options(product)  # inside the save's transaction: a mismatch saves nothing

    # "Continue selling when out of stock" on its own (no variant list): applies to every variant
    if "continue_selling" in data and "variants" not in data:
        product.variants.update(continue_selling=bool(data["continue_selling"]))

    # Opening stock for the chosen location, on the product's first variant
    if data.get("location") is not None and data.get("quantity") is not None:
        set_available(
            product.variants.order_by("created_at").first(), data["location"], data["quantity"],
            user_id=getattr(user, "pk", None), source="product_page", reason="product_edit",
            reference_id=product.pk,
        )

    return product


_UPLOAD_ADDRESS = re.compile(r"/s/_img/([0-9a-fA-F-]{36})$")


def _delete_unused_uploads(store_id, urls):
    """
    The pictures a product form uploaded (ThemeImage) at these addresses are deleted with their product, unless another
    product still shows the same one. Pictures from the media library are never touched. Call it after the product's
    own picture rows are gone, inside the transaction that deleted them.
    """
    from urllib.parse import urlsplit
    from uuid import UUID

    from django.core.cache import cache
    from django.db.models import Q

    from apps.themes.models import ThemeImage

    ids = set()
    for url in urls:
        try:
            found = _UPLOAD_ADDRESS.search(urlsplit(url).path)
            if found:
                ids.add(UUID(found.group(1)))
        except ValueError:
            continue
    if not ids:
        return
    shown = Q()
    for image_id in ids:
        shown |= Q(url__endswith=f"/s/_img/{image_id}")
    still_used = {
        UUID(_UPLOAD_ADDRESS.search(url.split("?")[0]).group(1))
        for url in ProductImage.objects.filter(shown).values_list("url", flat=True)
        if _UPLOAD_ADDRESS.search(url.split("?")[0])
    }
    gone = ids - still_used
    ThemeImage.objects.filter(store_id=store_id, pk__in=gone).delete()
    for image_id in gone:
        cache.delete(f"theme-image:{image_id}")  # a deleted picture is no longer served


def delete_product(product, confirm_stock=False):
    """Delete a product and everything hanging off it, or raise ProductInUse / StockConfirmationRequired."""
    try:
        with transaction.atomic():
            if _protected_product_ids([product.pk], ignore=STOCK_MODELS):
                raise ProductInUse("This product is used by orders or inventory. Set it to Draft instead.")
            if _products_with_stock([product.pk]) and not confirm_stock:
                raise StockConfirmationRequired(1)
            _clear_stock_for_products([product.pk])
            urls = list(product.images.values_list("url", flat=True))
            product.product_collections.all().delete()
            product.product_tags.all().delete()
            product.product_sales_channels.all().delete()
            product.images.all().delete()
            product.variants.all().delete()
            product.delete()
            _delete_unused_uploads(product.store_id, urls)
    except ProtectedError:
        raise ProductInUse("This product is used by orders or inventory. Set it to Draft instead.")


# The only PROTECT references a delete may clear on its own: a product's stock levels and stock history
STOCK_MODELS = frozenset({"InventoryItem", "InventoryHistory"})
# References that mean the product is part of someone's order, cart, wishlist or discount
IN_USE_MODELS = frozenset({"OrderItem", "CartItem", "CheckoutItem", "WishlistItem", "DiscountProduct", "DraftOrderDetail"})


def _protected_product_ids(ids, ignore=(), only=None):
    """
    Ids among `ids` whose product, or one of its variants, a PROTECT foreign key still points at.
    `ignore` / `only` are sets of referencing model names to leave out / to look at exclusively.
    """
    children = (ProductCollection, ProductTag, ProductSalesChannel, ProductImage, ProductVariant)

    def counts(model):
        name = model.__name__
        return name not in ignore and (only is None or name in only)

    blocked = set()
    for rel in Product._meta.related_objects:
        if rel.on_delete is PROTECT and rel.related_model not in children and counts(rel.related_model):
            blocked.update(rel.related_model.objects.filter(**{f"{rel.field.name}__in": ids})
                           .values_list(rel.field.name, flat=True))
    for rel in ProductVariant._meta.related_objects:
        if rel.on_delete is PROTECT and counts(rel.related_model):
            blocked.update(rel.related_model.objects.filter(**{f"{rel.field.name}__product__in": ids})
                           .values_list(f"{rel.field.name}__product_id", flat=True))
    return blocked


def _products_with_stock(product_ids):
    """Ids among `product_ids` with non-zero stock levels or stock history on one of their variants."""
    from apps.inventory.models import InventoryHistory, InventoryItem

    found = set(
        InventoryItem.objects.filter(variant__product__in=product_ids)
        .exclude(Q(available=0) & Q(committed=0) & Q(unavailable=0) & Q(on_hand=0) & Q(incoming=0))
        .values_list("variant__product_id", flat=True)
        .distinct()
    )
    found.update(
        InventoryHistory.objects.filter(variant__product__in=product_ids)
        .values_list("variant__product_id", flat=True)
        .distinct()
    )
    return found


def _clear_stock_for_products(product_ids):
    """
    Delete the stock levels and stock history of exactly these products' variants (nothing else).
    inventory_history is append-only: its trigger allows the delete only while inventory.allow_history_delete
    is on, which is switched on for this transaction and off again right after.
    Returns the number of rows removed. Call it inside a transaction.
    """
    from apps.inventory.models import InventoryHistory, InventoryItem

    product_ids = list(product_ids)
    if not product_ids:
        return 0

    def set_history_delete(flag):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('inventory.allow_history_delete', %s, true)", [flag])

    with transaction.atomic():
        set_history_delete("on")
        history = InventoryHistory.objects.filter(variant__product__in=product_ids)
        removed = history._raw_delete(history.db)  # no signals: it is the table's own rows only
        set_history_delete("off")
        removed += InventoryItem.objects.filter(variant__product__in=product_ids).delete()[0]
    return removed


def delete_products(store, ids, confirm_stock=True, stats=None):
    """
    Delete the store's products with these ids in a handful of queries, all or nothing.
    A product used by orders, carts, wishlists, discounts or anything else besides its own stock is left alone.
    A product whose only blockers are stock levels / stock history is deleted along with them, but only once
    the caller confirmed that (confirm_stock), otherwise StockConfirmationRequired is raised and nothing changes.
    Returns (deleted count, titles of those kept). `stats`, when given, is filled with stock_rows (removed),
    blocked_in_use and blocked_other (the kept titles by reason).
    """
    with transaction.atomic():
        found = list(Product.objects.filter(store=store, pk__in=ids))
        products = {p.pk: p.title for p in found}
        blocked = _protected_product_ids(list(products), ignore=STOCK_MODELS)
        free = [pk for pk in products if pk not in blocked]
        stock_rows = 0
        if free:
            with_stock = _products_with_stock(free)
            if with_stock and not confirm_stock:
                raise StockConfirmationRequired(len(with_stock))
            note_deleted([p for p in found if p.pk in set(free)])
            stock_rows = _clear_stock_for_products(free)
            urls = list(ProductImage.objects.filter(product__in=free).values_list("url", flat=True))
            for model in (ProductCollection, ProductTag, ProductSalesChannel, ProductImage, ProductVariant):
                model.objects.filter(product__in=free).delete()
            Product.objects.filter(pk__in=free).delete()
            _delete_unused_uploads(store.pk, urls)
    if stats is not None:
        in_use = _protected_product_ids(list(blocked), only=IN_USE_MODELS) if blocked else set()
        stats.update(
            stock_rows=stock_rows,
            blocked_in_use=sorted(products[pk] for pk in blocked if pk in in_use),
            blocked_other=sorted(products[pk] for pk in blocked if pk not in in_use),
        )
    return len(free), sorted(products[pk] for pk in blocked)


def delete_all_products(store):
    """
    Delete every product in the store, active or draft, plus the carts, wishlists, discount links,
    stock rows/history, transfers, purchase lines and drafts that point at them.
    Products on placed orders are kept (deleting them would corrupt the order); their titles are returned.
    """
    from apps.orders.models import OrderItem

    ids = list(Product.objects.filter(store=store).values_list("pk", flat=True))
    if not ids:
        return 0, []
    children = (ProductCollection, ProductTag, ProductSalesChannel, ProductImage, ProductVariant)
    with transaction.atomic():
        for rel in Product._meta.related_objects:
            if rel.on_delete is PROTECT and rel.related_model not in children:
                rel.related_model.objects.filter(**{f"{rel.field.name}__in": ids}).delete()
        _clear_stock_for_products(ids)
        for rel in ProductVariant._meta.related_objects:
            if rel.on_delete is not PROTECT or rel.related_model is OrderItem:
                continue
            if rel.related_model.__name__ in STOCK_MODELS:
                continue  # cleared just above
            rel.related_model.objects.filter(**{f"{rel.field.name}__product__in": ids}).delete()
        return delete_products(store, ids)


def _apply_variant(variant, row, default_price=None):
    if row.get("price") is not None:
        variant.price = _price(row["price"])  # a typed 0 is a price: it is not replaced by the default
    elif default_price is not None:
        variant.price = _price(default_price)
    elif "price" in row or variant._state.adding:
        variant.price = _price(None)  # sent empty (a Draft may keep it) or a new option: 0.00
    # else: no price was sent for this option: it keeps the one it has
    if "compare_at_price" in row:
        variant.compare_at_price = row["compare_at_price"]
    if "continue_selling" in row:
        variant.continue_selling = bool(row["continue_selling"])
    if row.get("weight") is not None:
        variant.weight = row["weight"]
    if "sku" in row:
        variant.sku = (row["sku"] or "").strip() or None
    if "cost_per_item" in row:
        meta = dict(variant.metadata or {})
        if row["cost_per_item"] is None:
            meta.pop("cost_per_item", None)
        else:
            meta["cost_per_item"] = str(_price(row["cost_per_item"]))
        variant.metadata = meta
    if "options" in row:
        # Merged in: any other metadata keys stay as they are
        chosen = {str(k).strip(): str(v if v is not None else "").strip() for k, v in (row["options"] or {}).items()}
        variant.metadata = {**(variant.metadata or {}), "options": chosen}
    variant.save()
    return variant


def _replace_variants(product, data):
    """
    Sync the product's variants with the submitted rows.

    If any row carries an `id`, variants are matched by id: rows without one
    are created, and variants not listed are deleted. If no row has an id
    (a plain price/sku, or an older client), rows are matched by position.
    Either way, variants referenced by orders or inventory keep their ids.
    """
    rows = data.get("variants") or [
        {
            **({"price": data["price"]} if "price" in data else {}),
            **({"compare_at_price": data["compare_at_price"]} if "compare_at_price" in data else {}),
            **({"cost_per_item": data["cost_per_item"]} if "cost_per_item" in data else {}),
            **({"sku": data["sku"]} if "sku" in data else {}),
            **({"weight": data["weight"]} if "weight" in data else {}),
            **({"continue_selling": data["continue_selling"]} if "continue_selling" in data else {}),
        }
    ]
    existing = list(product.variants.order_by("created_at"))
    default_price = data.get("price")

    if any(row.get("id") for row in rows):
        by_id = {str(v.id): v for v in existing}
        keep = set()
        for row in rows:
            key = str(row["id"]) if row.get("id") else None
            if key and key not in by_id:
                raise ValidationError({"variants": f"Variant {key} doesn't belong to this product."})
            if key in keep:
                raise ValidationError({"variants": f"Variant {key} is listed twice."})
            variant = by_id[key] if key else ProductVariant(product=product)
            _apply_variant(variant, row, default_price)
            keep.add(str(variant.id))
        for variant in existing:
            if str(variant.id) not in keep:
                variant.delete()
        return

    for i, row in enumerate(rows):
        variant = existing[i] if i < len(existing) else ProductVariant(product=product)
        _apply_variant(variant, row, default_price)

    for variant in existing[len(rows):]:
        variant.delete()


@transaction.atomic
def create_variant(product, data):
    variant = _apply_variant(ProductVariant(product=product), data)
    check_variant_options(product)
    return variant


@transaction.atomic
def update_variant(variant, data):
    """Changes only the fields sent; never touches the product's other variants."""
    row = {"price": data.get("price", variant.price), "sku": data.get("sku", variant.sku),
           "weight": data.get("weight", variant.weight)}
    for key in ("compare_at_price", "cost_per_item", "continue_selling", "options"):
        if key in data:
            row[key] = data[key]
    _apply_variant(variant, row)
    check_variant_options(variant.product)
    return variant


def delete_variant(variant):
    """Delete one variant, unless it is the product's last or is in use."""
    if variant.product.variants.count() <= 1:
        raise ProductInUse("A product needs at least one variant.")
    try:
        variant.delete()
    except ProtectedError:
        raise ProductInUse("This variant is used by orders or inventory, so it can't be deleted.")


def _name_map(model, store, names):
    """Existing and newly created rows for `names`, in two queries."""
    found = {o.name: o for o in model.objects.filter(store=store, name__in=names).order_by("-pk")}
    missing = [model(store=store, name=n) for n in names if n not in found]
    if model is Collection:
        # bulk_create skips Collection.save(), which gives a handle
        taken = set()
        for c in missing:
            c.handle = unique_handle(store, c.name, taken=taken)
            taken.add(c.handle)
    model.objects.bulk_create(missing)
    if model is Collection:
        _put_on_online_store(missing)
    found.update({o.name: o for o in missing})
    return found


@transaction.atomic
def import_products(store, rows, user=None):
    """
    Create many products at once from validated rows (see ProductInputSerializer).

    Rows whose SKU, or title when there is no SKU, already exist in the store
    (or earlier in `rows`) are not created again, so importing the same file twice is safe.
    A row for an existing SKU that has a quantity sets that variant's stock to it, so
    re-uploading a sheet updates quantities.
    Every product gets a price (0.00 when the file has none) and a stock record
    at the row's location or the store's first one (quantity 0 when the file has
    none). Active products are put on the Online Store channel, as in Shopify.
    Returns (created, skipped, stock_updated).
    """
    skus = {(r.get("sku") or "").strip() for r in rows} - {""}
    titles = {r["title"] for r in rows}
    existing_variants = {
        v.sku: v
        for v in ProductVariant.objects.filter(product__store=store, sku__in=skus).select_related("product")
    }
    seen_skus = set(existing_variants)
    seen_titles = set(
        Product.objects.filter(store=store, title__in=titles).values_list("title", flat=True)
    )

    fresh = []
    restock = {}  # existing variant -> (location, quantity); the last row for a SKU wins
    for row in rows:
        sku = (row.get("sku") or "").strip()
        if sku and sku in seen_skus:
            variant = existing_variants.get(sku)
            if variant is not None and row.get("quantity") is not None:
                restock[variant] = (row.get("location"), int(row["quantity"]))
            continue
        if not sku and row["title"] in seen_titles:
            continue
        if sku:
            seen_skus.add(sku)
        else:
            seen_titles.add(row["title"])
        fresh.append((row, sku))

    stock_updated = 0
    if restock:
        from apps.inventory.models import InventoryItem

        fallback = default_location(store)
        stocked = {}
        for item in InventoryItem.objects.filter(variant__in=list(restock)).order_by("created_at"):
            stocked.setdefault(item.variant_id, []).append(item.location)
        for variant, (location, quantity) in restock.items():
            # No location in the file: update where the variant is already stocked (when that is one place)
            places = stocked.get(variant.pk, [])
            where = location or (places[0] if len(places) == 1 else fallback)
            set_available(
                variant, where, quantity,
                user_id=getattr(user, "pk", None), source="import", reason="import",
            )
            stock_updated += 1

    if not fresh:
        return 0, len(rows), stock_updated

    def names(key):
        return {n.strip() for row, _ in fresh for n in row.get(key) or [] if n.strip()}

    categories = _name_map(
        Category, store, {(row.get("category") or "").strip() for row, _ in fresh} - {""}
    )
    collections = _name_map(Collection, store, names("collections"))
    tags = _name_map(Tag, store, names("tags"))

    products, variants, product_collections, product_tags, product_images = [], [], [], [], []
    for row, sku in fresh:
        product = Product(
            store=store,
            title=row["title"],
            status=row.get("status") or DRAFT,
            description=row.get("description", ""),
            product_type=row.get("product_type", ""),
            vendor=row.get("vendor", ""),
            seo_title=row.get("seo_title", ""),
            seo_description=row.get("seo_description", ""),
            category=categories.get((row.get("category") or "").strip()),
            **{f: (row.get(f) or "").strip() or None for f in EXTRA_FIELDS},
        )
        products.append(product)
        variants.append(
            ProductVariant(product=product, sku=sku or None, price=_price(row.get("price")))
        )
        for name in {n.strip() for n in row.get("collections") or [] if n.strip()}:
            if collections[name].type == Collection.MANUAL:
                product_collections.append(ProductCollection(product=product, collection=collections[name]))
        for name in {n.strip() for n in row.get("tags") or [] if n.strip()}:
            product_tags.append(ProductTag(product=product, tag=tags[name]))
        for position, url in enumerate(dict.fromkeys(row.get("images") or [])):
            product_images.append(ProductImage(product=product, url=url, position=position))

    Product.objects.bulk_create(products)
    note_created(products)
    ProductVariant.objects.bulk_create(variants)
    ProductImage.objects.bulk_create(product_images)
    ProductCollection.objects.bulk_create(product_collections)
    ProductTag.objects.bulk_create(product_tags)

    # Every imported product is on the Online Store (as in Shopify); its status decides whether
    # shoppers see it, so a Draft import shows up as soon as it is made Active
    online = online_channels(store)
    ProductSalesChannel.objects.bulk_create(
        [ProductSalesChannel(product=p, sales_channel=c) for p in products for c in online]
    )

    fallback = default_location(store)
    import_stock(
        [(variant, row.get("location") or fallback, row.get("quantity") or 0)
         for variant, (row, _) in zip(variants, fresh)],
        user_id=getattr(user, "pk", None),
    )

    # bulk_create sends no signals: put the new products in the automated collections they match
    refresh_automated_collections(store, [p.pk for p in products])

    return len(products), len(rows) - len(products), stock_updated


# ---------------------------------------------------------------------------
# Automated collections follow their rules: when a product, its variants
# (price), tags or stock change, the products touched are re-checked once the
# change is committed. Changes inside one transaction (a product form save) are
# checked together, once. Connected in CatalogConfig.ready().
# bulk_create sends no signals: import_products refreshes on its own.
# ---------------------------------------------------------------------------

_pending_refresh = threading.local()


def _flush_refresh():
    pending, _pending_refresh.ids = getattr(_pending_refresh, "ids", set()), set()
    by_store = {}
    for store_id, pk in Product.objects.filter(pk__in=pending).values_list("store_id", "pk"):
        by_store.setdefault(store_id, []).append(pk)
    for store_id, ids in by_store.items():
        refresh_automated_collections(store_id, ids)


def queue_collection_refresh(product_id):
    if product_id is None:
        return
    # One check per transaction (scheduled again when a rollback dropped the earlier one)
    if not any(item[1] is _flush_refresh for item in connection.run_on_commit):
        _pending_refresh.ids = {product_id}
        transaction.on_commit(_flush_refresh)
    else:
        _pending_refresh.ids.add(product_id)


def _product_saved(sender, instance, raw=False, **kwargs):
    if not raw:
        queue_collection_refresh(instance.pk)


def _product_part_changed(sender, instance, raw=False, **kwargs):
    if not raw:
        queue_collection_refresh(instance.product_id)


def _stock_changed(sender, instance, raw=False, **kwargs):
    if not raw:
        queue_collection_refresh(
            ProductVariant.objects.filter(pk=instance.variant_id).values_list("product_id", flat=True).first()
        )


def connect_collection_signals():
    from django.db.models.signals import post_delete, post_save

    from apps.inventory.models import InventoryItem

    post_save.connect(_product_saved, sender=Product, dispatch_uid="collections-product")
    for model in (ProductVariant, ProductTag):
        post_save.connect(_product_part_changed, sender=model, dispatch_uid=f"collections-{model.__name__}-save")
        post_delete.connect(_product_part_changed, sender=model, dispatch_uid=f"collections-{model.__name__}-delete")
    post_save.connect(_stock_changed, sender=InventoryItem, dispatch_uid="collections-stock")
