from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("discounts", "0001_initial_squashed_0004_remove_discountcode_uq_discount_code_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="discount",
            name="buy_quantity",
            field=models.IntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="discount",
            name="get_quantity",
            field=models.IntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="discountproduct",
            name="role",
            field=models.CharField(default="buy", db_default="buy", max_length=10),
        ),
        migrations.RemoveConstraint(
            model_name="discount",
            name="ck_disc_type_valid",
        ),
        migrations.AddConstraint(
            model_name="discount",
            constraint=models.CheckConstraint(
                condition=models.Q(("discount_type__in", ["percentage", "fixed_amount", "buy_x_get_y"])),
                name="ck_disc_type_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="discount",
            constraint=models.CheckConstraint(
                condition=models.Q(("buy_quantity__isnull", True), ("buy_quantity__gte", 1), _connector="OR"),
                name="ck_disc_buy_qty_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="discount",
            constraint=models.CheckConstraint(
                condition=models.Q(("get_quantity__isnull", True), ("get_quantity__gte", 1), _connector="OR"),
                name="ck_disc_get_qty_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="discount",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("discount_type", "buy_x_get_y"), _negated=True),
                    models.Q(("buy_quantity__isnull", False), ("get_quantity__isnull", False)),
                    _connector="OR",
                ),
                name="ck_disc_bxgy_qty_required",
            ),
        ),
        migrations.AddConstraint(
            model_name="discountproduct",
            constraint=models.CheckConstraint(
                condition=models.Q(("role__in", ["buy", "get"])),
                name="ck_discount_product_role_valid",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="discountproduct",
            name="uq_discount_product",
        ),
        migrations.AddConstraint(
            model_name="discountproduct",
            constraint=models.UniqueConstraint(
                fields=("discount", "product", "role"),
                name="uq_discount_product",
            ),
        ),
    ]
