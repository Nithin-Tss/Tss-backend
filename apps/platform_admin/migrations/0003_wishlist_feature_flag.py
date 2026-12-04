"""
Data migration only: creates the "wishlist" FeatureFlag row that the Apps catalog's install/
uninstall endpoints need (FeatureFlagOverride.flag is a required FK, so a store can't get its
own override until the flag row exists). No schema change.

enabled=False, rollout_percent=0: the flag is off for every store except one that has installed
the app, which gets its own FeatureFlagOverride(enabled=True) - see app_catalog.py and
platform_views's FeatureFlagOverrideDetailView for the equivalent platform-admin path.
"""
from django.db import migrations


def create_wishlist_flag(apps, schema_editor):
    FeatureFlag = apps.get_model("platform_admin", "FeatureFlag")
    FeatureFlag.objects.get_or_create(
        key="wishlist",
        defaults={
            "name": "Wishlist",
            "description": "Free app: lets shoppers save products to a wishlist on the storefront.",
            "enabled": False,
            "rollout_percent": 0,
        },
    )


def delete_wishlist_flag(apps, schema_editor):
    FeatureFlag = apps.get_model("platform_admin", "FeatureFlag")
    FeatureFlag.objects.filter(key="wishlist").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("platform_admin", "0002_platformblogpost"),
    ]

    operations = [
        migrations.RunPython(create_wishlist_flag, delete_wishlist_flag),
    ]
