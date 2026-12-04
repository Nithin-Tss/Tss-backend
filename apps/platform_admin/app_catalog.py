"""
The merchant-facing "Apps" catalog (GET /api/v1/apps/): apps a store can install or uninstall for
itself from Admin > Apps. Each app is backed by a feature flag of the same key (see flags.py) -
installing it writes a FeatureFlagOverride(enabled=True) for that store only, uninstalling
deletes it. Neither ever touches the app's own data (see views.AppInstallView/AppUninstallView).
"""
# Apps whose uninstall endpoint accepts delete_data=true (see views.AppUninstallView). An app
# not listed here keeps its data on uninstall no matter what the request sends.
DELETABLE_DATA_APPS = {"wishlist"}

CATALOG = {
    "wishlist": {
        "name": "Wishlist",
        "price": "Free",
        "tagline": "Let shoppers save products for later.",
        "description": (
            "Adds a heart to product cards and the product page, a wishlist icon in the header, "
            "and a wishlist page. Shoppers can save products without an account; signed-in "
            "customers keep their list across visits and devices."
        ),
    },
}


def _installed_at(key, store):
    from .models import FeatureFlagOverride

    store_id = getattr(store, "pk", store)
    if store_id is None:
        return None
    override = FeatureFlagOverride.objects.filter(
        flag__key=key, store_id=store_id, enabled=True,
    ).first()
    return override.created_at if override else None


def _entry(key, store):
    from . import flags

    installed = flags.is_enabled(key, store)
    return {
        "key": key,
        "installed": installed,
        "installedAt": _installed_at(key, store) if installed else None,
        **CATALOG[key],
    }


def list_for_store(store):
    """Every app in the catalog, with its install status for `store`."""
    return [_entry(key, store) for key in sorted(CATALOG)]


def entry_for_store(key, store):
    """One app's catalog entry, with its install status for `store`. `key` must be in CATALOG."""
    return _entry(key, store)
