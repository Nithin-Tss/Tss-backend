import django.db.models.expressions
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0001_initial_squashed_0007_history_delete_all_products'),
    ]

    operations = [
        migrations.AddField(
            model_name='transferitem',
            name='received_quantity',
            field=models.IntegerField(default=0),
        ),
        migrations.AddConstraint(
            model_name='transferitem',
            constraint=models.CheckConstraint(
                condition=models.Q(received_quantity__gte=0),
                name='ck_transfer_item_received_not_negative',
            ),
        ),
        migrations.AddConstraint(
            model_name='transferitem',
            constraint=models.CheckConstraint(
                condition=models.Q(received_quantity__lte=django.db.models.expressions.F('quantity')),
                name='ck_transfer_item_received_le_quantity',
            ),
        ),
    ]
