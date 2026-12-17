import uuid

from django.db import models

from apps.catalog.models import Product
from apps.customers.models import Customer
from apps.orders.models import Order
from apps.tenancy.models import Store


class Discount(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    store = models.ForeignKey(
        Store,
        on_delete=models.PROTECT,
        db_column="store_id",
        related_name="discounts",
    )
    name = models.CharField(max_length=150)
    discount_type = models.CharField(max_length=30)
    value = models.DecimalField(max_digits=12, decimal_places=2)
    minimum_order_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    maximum_discount_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    usage_limit = models.IntegerField(null=True, blank=True)
    per_customer_limit = models.IntegerField(null=True, blank=True)
    buy_quantity = models.IntegerField(null=True, blank=True)
    get_quantity = models.IntegerField(null=True, blank=True)
    is_active = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_deleted = models.BooleanField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"discounts"."discounts"'
        verbose_name = "Discount"
        verbose_name_plural = "Discounts"
        constraints = [
            models.UniqueConstraint(
                fields=["store", "name"],
                condition=models.Q(is_deleted=False),
                name="uq_disc_store_name_active",
            ),
            models.CheckConstraint(
                condition=models.Q(value__gte=0),
                name="ck_disc_value_nonneg",
            ),
            models.CheckConstraint(
                condition=models.Q(minimum_order_amount__isnull=True) | models.Q(minimum_order_amount__gte=0),
                name="ck_disc_min_order_nonneg",
            ),
            models.CheckConstraint(
                condition=models.Q(maximum_discount_amount__isnull=True) | models.Q(maximum_discount_amount__gte=0),
                name="ck_disc_max_discount_nonneg",
            ),
            models.CheckConstraint(
                condition=models.Q(usage_limit__isnull=True) | models.Q(usage_limit__gte=1),
                name="ck_disc_usage_limit_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(per_customer_limit__isnull=True) | models.Q(per_customer_limit__gte=1),
                name="ck_disc_per_customer_limit_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(discount_type__in=["percentage", "fixed_amount", "buy_x_get_y"]),
                name="ck_disc_type_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(buy_quantity__isnull=True) | models.Q(buy_quantity__gte=1),
                name="ck_disc_buy_qty_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(get_quantity__isnull=True) | models.Q(get_quantity__gte=1),
                name="ck_disc_get_qty_positive",
            ),
            models.CheckConstraint(
                condition=~models.Q(discount_type="buy_x_get_y")
                | (models.Q(buy_quantity__isnull=False) & models.Q(get_quantity__isnull=False)),
                name="ck_disc_bxgy_qty_required",
            ),
            models.CheckConstraint(
                condition=~models.Q(discount_type="percentage") | models.Q(value__lte=100),
                name="ck_disc_percentage_lte_100",
            ),
            models.CheckConstraint(
                condition=models.Q(ends_at__isnull=True) | models.Q(ends_at__gt=models.F("starts_at")),
                name="ck_disc_ends_after_starts",
            ),
        ]

    def __str__(self):
        return self.name


class DiscountProduct(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    discount = models.ForeignKey(
        Discount,
        on_delete=models.PROTECT,
        db_column="discount_id",
        related_name="products",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        db_column="product_id",
        related_name="discount_products",
    )
    role = models.CharField(max_length=10, default="buy", db_default="buy")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_deleted = models.BooleanField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"discounts"."discount_products"'
        verbose_name = "Discount Product"
        verbose_name_plural = "Discount Products"
        constraints = [
            models.UniqueConstraint(
                fields=["discount", "product", "role"],
                name="uq_discount_product",
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=["buy", "get"]),
                name="ck_discount_product_role_valid",
            ),
        ]

    def __str__(self):
        return f"{self.discount} - {self.product}"


class DiscountCustomer(models.Model):
    """A customer a discount is limited to. A discount with no live rows is open to everyone."""

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    discount = models.ForeignKey(
        Discount,
        on_delete=models.PROTECT,
        db_column="discount_id",
        related_name="customers",
    )
    customer = models.ForeignKey(
        Customer,
        on_delete=models.PROTECT,
        db_column="customer_id",
        related_name="discount_customers",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_deleted = models.BooleanField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"discounts"."discount_customers"'
        verbose_name = "Discount Customer"
        verbose_name_plural = "Discount Customers"
        constraints = [
            models.UniqueConstraint(
                fields=["discount", "customer"],
                name="uq_discount_customer",
            ),
        ]

    def __str__(self):
        return f"{self.discount} - {self.customer}"


class DiscountCode(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    discount = models.ForeignKey(
        Discount,
        on_delete=models.PROTECT,
        db_column="discount_id",
        related_name="codes",
    )
    code = models.CharField(max_length=50)
    is_active = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_deleted = models.BooleanField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"discounts"."discount_codes"'
        verbose_name = "Discount Code"
        verbose_name_plural = "Discount Codes"
        constraints = [
            models.UniqueConstraint(
                fields=["discount", "code"],
                condition=models.Q(is_deleted=False),
                name="uq_discount_code",
            ),
        ]

    def __str__(self):
        return self.code


class OrderDiscount(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    order = models.ForeignKey(
        Order,
        on_delete=models.PROTECT,
        db_column="order_id",
        related_name="discounts",
    )
    discount = models.ForeignKey(
        Discount,
        on_delete=models.PROTECT,
        db_column="discount_id",
        related_name="order_discounts",
    )
    discount_code = models.ForeignKey(
        DiscountCode,
        on_delete=models.PROTECT,
        db_column="discount_code_id",
        related_name="order_discounts",
        null=True,
        blank=True,
    )
    discount_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_deleted = models.BooleanField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"discounts"."order_discounts"'
        verbose_name = "Order Discount"
        verbose_name_plural = "Order Discounts"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(discount_amount__gte=0),
                name="ck_order_disc_amount_nonneg",
            ),
        ]

    def __str__(self):
        return f"{self.order} - {self.discount}"