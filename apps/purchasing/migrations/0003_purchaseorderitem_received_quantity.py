import django.db.models.expressions
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('purchasing', '0002_po_destination_location_unit_cost'),
    ]

    operations = [
        migrations.AddField(
            model_name='purchaseorderitem',
            name='received_quantity',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddConstraint(
            model_name='purchaseorderitem',
            constraint=models.CheckConstraint(
                condition=models.Q(received_quantity__gte=0),
                name='ck_purchase_order_item_received_not_negative',
            ),
        ),
        migrations.AddConstraint(
            model_name='purchaseorderitem',
            constraint=models.CheckConstraint(
                condition=models.Q(received_quantity__lte=django.db.models.expressions.F('quantity')),
                name='ck_purchase_order_item_received_le_quantity',
            ),
        ),
    ]
