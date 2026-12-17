import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("customers", "0002_customer_tags"),
        ("discounts", "0005_buy_x_get_y_support"),
    ]

    operations = [
        migrations.CreateModel(
            name="DiscountCustomer",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("is_deleted", models.BooleanField()),
                ("deleted_at", models.DateTimeField(blank=True, null=True)),
                ("customer", models.ForeignKey(db_column="customer_id", on_delete=django.db.models.deletion.PROTECT, related_name="discount_customers", to="customers.customer")),
                ("discount", models.ForeignKey(db_column="discount_id", on_delete=django.db.models.deletion.PROTECT, related_name="customers", to="discounts.discount")),
            ],
            options={
                "verbose_name": "Discount Customer",
                "verbose_name_plural": "Discount Customers",
                "db_table": '"discounts"."discount_customers"',
            },
        ),
        migrations.AddConstraint(
            model_name="discountcustomer",
            constraint=models.UniqueConstraint(fields=("discount", "customer"), name="uq_discount_customer"),
        ),
    ]
