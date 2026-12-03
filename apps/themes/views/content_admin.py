import re
import time
import uuid

from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import slugify

from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from ..models import BlogPost, StorePage
from ..rendering import shop_url
from ..services import create_template_for_page, get_store_theme, page_template_keys, reserved_policy_handles
from .base import StoreThemeView


def _unique_post_handle(store, title, exclude_pk=None):
    """slugify(title), with -2, -3, ... added while another post of the store uses it."""
    base = slugify(title or "")[:200].strip("-") or "post"
    used = set(BlogPost.objects.filter(store=store, handle__startswith=base)
               .exclude(pk=exclude_pk).values_list("handle", flat=True))
    handle, n = base, 2
    while handle in used:
        handle, n = f"{base}-{n}", n + 1
    return handle


class BlogPostSerializer(serializers.ModelSerializer):
    """A blog post as the admin edits it. handle: typed, or made from the title; unique in the store."""

    title = serializers.CharField(max_length=255)
    handle = serializers.CharField(max_length=255, required=False, allow_blank=True)
    body = serializers.CharField(required=False, allow_blank=True, max_length=200000)
    excerpt = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    cover_image = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    tags = serializers.ListField(child=serializers.CharField(max_length=60), required=False, max_length=20)
    url = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)
    updatedAt = serializers.DateTimeField(source="updated_at", read_only=True)

    class Meta:
        model = BlogPost
        fields = [
            "id", "title", "handle", "excerpt", "body", "cover_image", "author", "category", "tags",
            "status", "published_at", "url", "createdAt", "updatedAt",
        ]
        read_only_fields = ["published_at"]

    def get_url(self, post):
        request = self.context["request"]
        return request.build_absolute_uri(f"{shop_url(post.store)}/blog/{post.handle}")

    def validate_title(self, value):
        if not value.strip():
            raise serializers.ValidationError("Title is required.")
        return value.strip()

    def validate_handle(self, value):
        return slugify(value)[:255].strip("-")

    def validate_cover_image(self, value):
        value = value.strip()
        if value and not re.match(r"^(https?://|/(?!/))", value):
            raise serializers.ValidationError("Use an uploaded image or a link starting with https://.")
        return value

    def validate_tags(self, value):
        return list(dict.fromkeys(t.strip() for t in value if t.strip()))

    def validate(self, attrs):
        store = self.context["request"].store
        current = self.instance
        if attrs.get("handle"):
            taken = BlogPost.objects.filter(store=store, handle=attrs["handle"])
            if current is not None:
                taken = taken.exclude(pk=current.pk)
            if taken.exists():
                raise serializers.ValidationError({"handle": "Another post already uses this URL handle."})
        elif "handle" in attrs or current is None:
            title = attrs.get("title") or (current.title if current else "")
            attrs["handle"] = _unique_post_handle(store, title, exclude_pk=current.pk if current else None)
        # Published for the first time: that is the post's date
        published = attrs.get("status", current.status if current else BlogPost.DRAFT) == BlogPost.PUBLISHED
        if published and not (current and current.published_at):
            attrs["published_at"] = timezone.now()
        return attrs

    def create(self, validated_data):
        return BlogPost.objects.create(store=self.context["request"].store, **validated_data)


class BlogPostsView(StoreThemeView):
    """
    GET  /api/v1/themes/posts/   the store's posts, newest first (drafts too)
    POST /api/v1/themes/posts/   create {title, handle?, excerpt, body, cover_image, author, category, tags, status}
    """

    def get(self, request):
        posts = BlogPost.objects.filter(store=request.store).select_related("store").order_by(
            F("published_at").desc(nulls_first=True), "-created_at"
        )
        return Response(BlogPostSerializer(posts, many=True, context={"request": request}).data)

    def post(self, request):
        serializer = BlogPostSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class BlogPostView(StoreThemeView):
    """GET / PATCH / DELETE /api/v1/themes/posts/<id>/"""

    def get_post(self, post_id):
        return get_object_or_404(BlogPost.objects.select_related("store"), store=self.request.store, pk=post_id)

    def get(self, request, post_id):
        return Response(BlogPostSerializer(self.get_post(post_id), context={"request": request}).data)

    def patch(self, request, post_id):
        serializer = BlogPostSerializer(self.get_post(post_id), data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request, post_id):
        self.get_post(post_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------- pages


def _unique_page_handle(store, title, exclude_pk=None):
    """slugify(title), with -2, -3, ... added while another page of the store uses it."""
    base = slugify(title or "")[:200].strip("-") or "page"
    used = set(StorePage.objects.filter(store=store, handle__startswith=base)
               .exclude(pk=exclude_pk).values_list("handle", flat=True))
    own = StorePage.objects.filter(pk=exclude_pk).values_list("handle", flat=True).first() if exclude_pk else None
    reserved = reserved_policy_handles() - {own}
    handle, n = base, 2
    while handle in used or handle in reserved:
        handle, n = f"{base}-{n}", n + 1
    return handle


class StorePageSerializer(serializers.ModelSerializer):
    """A page as the admin edits it. handle: typed, or made from the title; unique in the store."""

    title = serializers.CharField(max_length=255)
    handle = serializers.CharField(max_length=255, required=False, allow_blank=True)
    body = serializers.CharField(required=False, allow_blank=True, max_length=200000)
    seo_title = serializers.CharField(required=False, allow_blank=True, max_length=255)
    seo_description = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    template = serializers.CharField(required=False, allow_blank=True, max_length=60)
    url = serializers.SerializerMethodField()
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)
    updatedAt = serializers.DateTimeField(source="updated_at", read_only=True)

    class Meta:
        model = StorePage
        fields = [
            "id", "title", "handle", "body", "status", "template", "seo_title", "seo_description",
            "published_at", "url", "createdAt", "updatedAt",
        ]
        read_only_fields = ["published_at"]

    def get_url(self, page):
        request = self.context["request"]
        return request.build_absolute_uri(f"{shop_url(page.store)}/pages/{page.handle}")

    def validate_template(self, value):
        """Empty (the base Page template) or a page template the store has."""
        value = (value or "").strip()
        if value in ("", "page"):
            return ""
        if value not in page_template_keys(get_store_theme(self.context["request"].store).custom_data):
            raise serializers.ValidationError("Choose one of the store's page templates.")
        return value

    def validate_title(self, value):
        if not value.strip():
            raise serializers.ValidationError("Title is required.")
        return value.strip()

    def validate_handle(self, value):
        return slugify(value)[:255].strip("-")

    def validate(self, attrs):
        store = self.context["request"].store
        current = self.instance
        if attrs.get("handle"):
            # Policy addresses (and their other spellings) belong to Settings > Policies; the policy's own
            # page keeps its handle
            if attrs["handle"] in reserved_policy_handles() and not (current and current.handle == attrs["handle"]):
                raise serializers.ValidationError(
                    {"handle": "This URL handle is used by a store policy. Write the policy in Settings > Policies."})
            taken = StorePage.objects.filter(store=store, handle=attrs["handle"])
            if current is not None:
                taken = taken.exclude(pk=current.pk)
            if taken.exists():
                raise serializers.ValidationError({"handle": "Another page already uses this URL handle."})
        elif "handle" in attrs or current is None:
            title = attrs.get("title") or (current.title if current else "")
            attrs["handle"] = _unique_page_handle(store, title, exclude_pk=current.pk if current else None)
        # Visible for the first time: that is the page's publish date
        visible = attrs.get("status", current.status if current else StorePage.VISIBLE) == StorePage.VISIBLE
        if visible and not (current and current.published_at):
            attrs["published_at"] = timezone.now()
        return attrs

    def create(self, validated_data):
        return StorePage.objects.create(store=self.context["request"].store, **validated_data)


class StorePagesView(StoreThemeView):
    """
    GET  /api/v1/themes/pages/   the store's pages, newest first (hidden ones too)
    POST /api/v1/themes/pages/   create {title, handle?, body, status, seo_title, seo_description}
    """

    def get(self, request):
        pages = StorePage.objects.filter(store=request.store).select_related("store").order_by("-created_at")
        return Response(StorePageSerializer(pages, many=True, context={"request": request}).data)

    def post(self, request):
        serializer = StorePageSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        page = serializer.save()
        if not page.template:
            # Every new page gets its own template in the code editor: templates/page.<handle>.liquid
            page.template = create_template_for_page(self.store_theme(), page)
            page.save(update_fields=["template"])
        return Response(StorePageSerializer(page, context={"request": request}).data, status=status.HTTP_201_CREATED)


class StorePageView(StoreThemeView):
    """GET / PATCH / DELETE /api/v1/themes/pages/<id>/"""

    def get_page(self, page_id):
        return get_object_or_404(StorePage.objects.select_related("store"), store=self.request.store, pk=page_id)

    def get(self, request, page_id):
        return Response(StorePageSerializer(self.get_page(page_id), context={"request": request}).data)

    def patch(self, request, page_id):
        serializer = StorePageSerializer(self.get_page(page_id), data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request, page_id):
        self.get_page(page_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class StorePagesBulkView(StoreThemeView):
    """
    POST /api/v1/themes/pages/bulk/  {ids: [...], action: "visible" | "hidden" | "delete"}

    Same permission as editing a page (themes.manage) and only the current store's pages: an id of another
    store, or one that no longer exists, is skipped. Each page goes through the same steps as the single
    save / delete (the publish date on first visible; Model.delete()). -> {action, count, skipped}
    """

    MAX_IDS = 200

    def post(self, request):
        action = request.data.get("action")
        if action not in ("visible", "hidden", "delete"):
            raise ValidationError({"action": "Use visible, hidden or delete."})
        raw_ids = request.data.get("ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValidationError({"ids": "Choose at least one page."})
        if len(raw_ids) > self.MAX_IDS:
            raise ValidationError({"ids": f"Choose at most {self.MAX_IDS} pages at a time."})
        ids = set()
        for raw in raw_ids:
            try:
                ids.add(uuid.UUID(str(raw)))
            except ValueError:
                raise ValidationError({"ids": "Each id must be a page id."})

        count = 0
        with transaction.atomic():
            pages = StorePage.objects.select_for_update().filter(store=request.store, pk__in=ids)
            for page in pages:
                if action == "delete":
                    page.delete()
                elif page.status != action:
                    page.status = action
                    update_fields = ["status", "updated_at"]
                    if action == StorePage.VISIBLE and not page.published_at:
                        page.published_at = timezone.now()
                        update_fields.append("published_at")
                    page.save(update_fields=update_fields)
                count += 1
        return Response({"action": action, "count": count, "skipped": len(ids) - count})


# ---------------------------------------------------------------- menus & redirects

