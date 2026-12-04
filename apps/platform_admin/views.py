"""
Store-facing endpoints:

    /api/v1/api-keys/        the store's API keys (api_keys.view / api_keys.manage, feature flag "api_keys")
    /api/v1/feature-flags/   which feature flags are on for this store (any member)
    /api/v1/apps/            the installable apps catalog (any member to view, settings.manage to install/uninstall)
"""
import secrets

from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit import services as audit
from apps.catalog.models import Product
from apps.core.permissions import HasStorePermission, IsStoreMember
from apps.core.viewsets import StoreScopedViewSet
from apps.wishlist.models import Wishlist, WishlistItem

from . import app_catalog, flags, scopes
from .authentication import KEY_PREFIX, hash_secret
from .models import ApiKey, FeatureFlag, FeatureFlagOverride
from .permissions import feature_required
from .serializers import MAX_ACTIVE_KEYS, ApiKeySerializer


def new_secret():
    """(prefix, full key). The full key is shown to the person once and never stored."""
    prefix = secrets.token_hex(4)
    return prefix, f"{KEY_PREFIX}{prefix}_{secrets.token_urlsafe(32)}"


class ApiKeyViewSet(StoreScopedViewSet):
    """
    GET    /api/v1/api-keys/              the store's keys (never their secrets)
    POST   /api/v1/api-keys/              {name, scopes, expiresAt?}: make a key; the response holds "key", shown once
    GET    /api/v1/api-keys/scopes/       what a key can be given, grouped
    PATCH  /api/v1/api-keys/<id>/         rename, change scopes or expiry
    POST   /api/v1/api-keys/<id>/rotate/  a new secret for the same key; the old one stops working at once
    POST   /api/v1/api-keys/<id>/revoke/  stop the key for good (the row stays for the record)
    DELETE /api/v1/api-keys/<id>/         remove the key's row

    Send a key as "Authorization: Bearer tssk_..." or "X-Api-Key: tssk_...".
    """

    queryset = ApiKey.objects.select_related("store", "created_by")
    serializer_class = ApiKeySerializer
    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission, feature_required("api_keys")]
    permission_resource = "api_keys"
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def _with_secret(self, key, secret, status=200):
        return Response({**self.get_serializer(key).data, "key": secret}, status=status)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if self.get_queryset().filter(revoked_at__isnull=True).count() >= MAX_ACTIVE_KEYS:
            raise ValidationError({"detail": f"A store can have at most {MAX_ACTIVE_KEYS} API keys. Revoke one first."})

        for _ in range(5):  # the prefix is unique; a clash is a one-in-4-billion event
            prefix, secret = new_secret()
            try:
                with transaction.atomic():
                    key = serializer.save(
                        store=request.store, created_by=request.user, prefix=prefix, secret_hash=hash_secret(secret),
                    )
                break
            except IntegrityError:
                continue
        else:
            raise ValidationError({"detail": "Could not generate a key. Try again."})
        return self._with_secret(key, secret, status=201)

    def update(self, request, *args, **kwargs):
        key = self.get_object()
        if key.revoked_at:
            raise ValidationError({"detail": "A revoked key can't be changed."})
        return super().update(request, *args, **kwargs)

    @action(detail=False, methods=["get"], url_path="scopes", action_permissions={"GET": "api_keys.manage"})
    def scope_list(self, request):
        return Response(scopes.catalog())

    @action(detail=True, methods=["post"])
    def rotate(self, request, pk=None):
        key = self.get_object()
        if key.status != "active":
            raise ValidationError({"detail": f"A {key.status} key can't be rotated. Make a new one."})
        prefix, secret = new_secret()
        key.prefix, key.secret_hash = prefix, hash_secret(secret)
        key.save(update_fields=["prefix", "secret_hash", "updated_at"])
        return self._with_secret(key, secret)

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        key = self.get_object()
        if not key.revoked_at:
            key.revoked_at = timezone.now()
            key.save(update_fields=["revoked_at", "updated_at"])
        return Response(self.get_serializer(key).data)


class StoreFeatureFlagsView(APIView):
    """GET /api/v1/feature-flags/  {"flags": {"api_keys": true, ...}} for the current store (any member)"""

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "settings"
    action_permissions = {"GET": None}

    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response({"flags": flags.flags_for_store(request.store)})


def _app_or_404(key):
    if key not in app_catalog.CATALOG:
        raise NotFound("App not found.")


class AppsListView(APIView):
    """GET /api/v1/apps/  the installable apps catalog, with install status for the current store (any member)."""

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "settings"
    action_permissions = {"GET": None}

    def get(self, request):
        return Response(app_catalog.list_for_store(request.store))


class AppInstallView(APIView):
    """POST /api/v1/apps/<key>/install/  turn an app on for this store only (settings.manage)."""

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "settings"

    def post(self, request, key):
        _app_or_404(key)
        flag = FeatureFlag.objects.filter(key=key).first()
        if flag is None:
            raise NotFound("App not found.")
        FeatureFlagOverride.objects.update_or_create(flag=flag, store=request.store, defaults={"enabled": True})
        audit.record(
            "app.installed", request=request, store=request.store, user=request.user,
            resource="apps", object_id=key, object_repr=app_catalog.CATALOG[key]["name"], status_code=200,
        )
        return Response(app_catalog.entry_for_store(key, request.store))


class AppUninstallView(APIView):
    """
    POST /api/v1/apps/<key>/uninstall/  turn an app off for this store only (settings.manage).
    By default never deletes the app's own data (e.g. a customer's saved wishlist rows) - only
    the override. {"delete_data": true} also deletes that data, for apps in
    app_catalog.DELETABLE_DATA_APPS only; a store's data is never touched for any other store.
    """

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "settings"

    def post(self, request, key):
        _app_or_404(key)
        delete_data = bool(request.data.get("delete_data", False))
        if delete_data and key not in app_catalog.DELETABLE_DATA_APPS:
            raise ValidationError({"delete_data": f'Deleting data isn\'t supported for "{key}".'})

        flag = FeatureFlag.objects.filter(key=key).first()
        deleted_wishlists = deleted_items = 0
        with transaction.atomic():
            if delete_data and key == "wishlist":
                deleted_items, _ = WishlistItem.objects.filter(wishlist__store=request.store).delete()
                deleted_wishlists, _ = Wishlist.objects.filter(store=request.store).delete()
            if flag is not None:
                FeatureFlagOverride.objects.filter(flag=flag, store=request.store).delete()

        audit.record(
            "app.uninstalled", request=request, store=request.store, user=request.user,
            resource="apps", object_id=key, object_repr=app_catalog.CATALOG[key]["name"], status_code=200,
            metadata={
                "delete_data": delete_data,
                "deleted_wishlists": deleted_wishlists,
                "deleted_items": deleted_items,
            },
        )
        return Response(app_catalog.entry_for_store(key, request.store))


class AppWishlistStatsView(APIView):
    """
    GET /api/v1/apps/wishlist/stats/  usage numbers for the Wishlist app, for the current store
    (any member). Refuses (403) while the app isn't installed for this store. Read-only: never
    writes, never used to gate the storefront (see apps/themes for that).
    """

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission, feature_required("wishlist")]
    permission_resource = "settings"
    action_permissions = {"GET": None}

    def get(self, request):
        items = WishlistItem.objects.filter(wishlist__store=request.store)
        top = (
            items.values("product_id")
            .annotate(shoppers=Count("wishlist__customer_id", distinct=True))
            .order_by("-shoppers", "product_id")[:5]
        )
        products = {
            p.id: p
            for p in Product.objects.filter(
                id__in=[row["product_id"] for row in top],
            ).prefetch_related("images")
        }
        top_products = []
        for row in top:
            product = products.get(row["product_id"])
            if product is None:
                continue
            image = min(product.images.all(), key=lambda i: i.position, default=None)
            top_products.append({
                "productId": str(product.id),
                "title": product.title,
                "image": image.url if image else None,
                "shoppers": row["shoppers"],
            })

        return Response({
            "savedItems": items.count(),
            "shoppersUsingWishlist": items.values("wishlist_id").distinct().count(),
            "productsSaved": items.values("product_id").distinct().count(),
            "topProducts": top_products,
        })
