from django.db import IntegrityError, transaction
from django.db.models.functions import Lower, Trim
from django.shortcuts import get_object_or_404
from django.utils.text import slugify

from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from .. import section_sync as sync
from ..models import Menu, MenuItem, UrlRedirect
from ..rendering import dead_menu_urls
from .base import StoreThemeView


class MenuItemSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(read_only=True)
    title = serializers.CharField(max_length=255)
    url = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    order = serializers.IntegerField(default=0)
    parent = serializers.PrimaryKeyRelatedField(queryset=MenuItem.objects.all(), required=False, allow_null=True)
    is_mega = serializers.BooleanField(required=False, default=False)
    badge = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    promo_image = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    promo_title = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    promo_subtitle = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    promo_url = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    children = serializers.SerializerMethodField()
    broken = serializers.SerializerMethodField()

    class Meta:
        model = MenuItem
        fields = [
            "id", "title", "url", "order", "parent",
            "is_mega", "badge", "promo_image", "promo_title", "promo_subtitle", "promo_url",
            "children", "broken",
        ]

    def get_broken(self, obj):
        """True when the link goes to a product or collection that shoppers can't open now (see dead_menu_urls)."""
        return obj.url in self.context.get("broken_urls", ())

    def get_children(self, obj):
        depth = self.context.get("_depth", None)
        if depth is None:
            depth = 1
            curr = obj
            while curr.parent_id is not None:
                depth += 1
                curr = curr.parent
                if depth >= 3:
                    break
        if depth >= 3:
            return []
        child_context = {**self.context, "_depth": depth + 1}
        children = sorted(obj.children.all(), key=lambda c: (c.order, c.created_at))
        return MenuItemSerializer(children, many=True, context=child_context).data


MAX_MENU_ITEMS = 100


def _clean_menu_link(raw, field):
    """One {title, url, order?, is_mega?, badge?, promo_image?, promo_title?, promo_subtitle?, promo_url?} entry as stored; None when it has no title (the admin drops blank rows)."""
    if not isinstance(raw, dict):
        raise ValidationError({field: "Each menu item must be an object."})
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    url = str(raw.get("url") or "").strip()
    if url and not sync._SAFE_URL.match(url):
        # javascript:, data: and other schemes never reach the storefront
        raise ValidationError({field: f'Link "{title}" must start with /, #, http(s)://, mailto: or tel:.'})
    if len(title) > 255 or len(url) > 500:
        raise ValidationError({field: f'Link "{title[:40]}" is too long.'})

    badge = str(raw.get("badge") or "").strip()
    if len(badge) > 30:
        raise ValidationError({field: f'Badge "{badge[:20]}" is too long (max 30 characters).'})

    promo_image = str(raw.get("promo_image") or "").strip()
    if promo_image:
        if not sync._SAFE_URL.match(promo_image):
            raise ValidationError({field: 'Promo image URL must start with /, #, or http(s)://.'})
        if len(promo_image) > 1000:
            raise ValidationError({field: "Promo image link is too long."})

    promo_title = str(raw.get("promo_title") or "").strip()
    if len(promo_title) > 255:
        raise ValidationError({field: "Promo title is too long."})

    promo_subtitle = str(raw.get("promo_subtitle") or "").strip()
    if len(promo_subtitle) > 255:
        raise ValidationError({field: "Promo subtitle is too long."})

    promo_url = str(raw.get("promo_url") or "").strip()
    if promo_url:
        if not sync._SAFE_URL.match(promo_url):
            raise ValidationError({field: 'Promo destination link must start with /, #, http(s)://, mailto: or tel:.'})
        if len(promo_url) > 500:
            raise ValidationError({field: "Promo link is too long."})

    return {
        "title": title,
        "url": url,
        "order": raw.get("order"),
        "is_mega": bool(raw.get("is_mega")),
        "badge": badge,
        "promo_image": promo_image,
        "promo_title": promo_title,
        "promo_subtitle": promo_subtitle,
        "promo_url": promo_url,
    }


def _clean_menu_items(items_data):
    """Validated [{title, url, order, children: [...]}] from the request; menus nest up to three levels deep."""
    if items_data is None:
        return []
    if not isinstance(items_data, list):
        raise ValidationError({"items": "Items must be a list."})
    cleaned, total = [], 0
    for item in items_data:
        link = _clean_menu_link(item, "items")
        if link is None:
            continue
        children = item.get("children") or []
        if not isinstance(children, list):
            raise ValidationError({"items": "Children must be a list."})

        cleaned_children = []
        for child in children:
            child_link = _clean_menu_link(child, "items")
            if child_link is None:
                continue
            subchildren = child.get("children") or []
            if not isinstance(subchildren, list):
                raise ValidationError({"items": "Children must be a list."})

            cleaned_subchildren = []
            for subchild in subchildren:
                sub_link = _clean_menu_link(subchild, "items")
                if sub_link is None:
                    continue
                level4 = subchild.get("children")
                if level4 is not None:
                    if not isinstance(level4, list):
                        raise ValidationError({"items": "Children must be a list."})
                    if len(level4) > 0:
                        raise ValidationError({"items": "Menu items cannot be nested more than 3 levels deep."})
                cleaned_subchildren.append(sub_link)

            child_link["children"] = cleaned_subchildren
            total += len(cleaned_subchildren)
            cleaned_children.append(child_link)

        link["children"] = cleaned_children
        total += 1 + len(cleaned_children)
        cleaned.append(link)

    if total > MAX_MENU_ITEMS:
        raise ValidationError({"items": f"A menu can have at most {MAX_MENU_ITEMS} items."})
    return cleaned


def _order(value, fallback):
    return value if isinstance(value, int) and value >= 0 else fallback


def _available_menu_handle(store, name, exclude_pk=None):
    base = slugify(name)[:255]
    if not base:
        return ""

    menus = Menu.objects.filter(store=store)
    if exclude_pk is not None:
        menus = menus.exclude(pk=exclude_pk)

    handle = base
    suffix = 2
    while menus.filter(handle=handle).exists():
        suffix_text = f"-{suffix}"
        handle = f"{base[:255 - len(suffix_text)].rstrip('-')}{suffix_text}"
        suffix += 1
    return handle


def _menu_uniqueness_conflict_field(error):
    cause = error.__cause__ or error
    constraint_name = getattr(getattr(cause, "diag", None), "constraint_name", None)
    if constraint_name == "uq_menu_store_name_ci":
        return "name"
    if constraint_name == "uq_menu_store_handle":
        return "handle"

    message = str(cause)
    if "uq_menu_store_name_ci" in message:
        return "name"
    if (
        "themes__menus.store_id" in message
        and "themes__menus.handle" in message
        and "UNIQUE constraint failed" in message
    ):
        return "handle"
    return None


def _sync_menu_items(menu, items):
    """Replaces the menu's items with the output of _clean_menu_items."""
    with transaction.atomic():
        menu.items.all().delete()
        for idx, item in enumerate(items):
            parent = MenuItem.objects.create(
                menu=menu,
                title=item["title"],
                url=item["url"],
                order=_order(item["order"], idx),
                is_mega=item.get("is_mega", False),
                badge=item.get("badge", ""),
                promo_image=item.get("promo_image", ""),
                promo_title=item.get("promo_title", ""),
                promo_subtitle=item.get("promo_subtitle", ""),
                promo_url=item.get("promo_url", ""),
            )
            for c_idx, child in enumerate(item.get("children", [])):
                col = MenuItem.objects.create(
                    menu=menu,
                    parent=parent,
                    title=child["title"],
                    url=child["url"],
                    order=_order(child["order"], c_idx),
                    is_mega=child.get("is_mega", False),
                    badge=child.get("badge", ""),
                    promo_image=child.get("promo_image", ""),
                    promo_title=child.get("promo_title", ""),
                    promo_subtitle=child.get("promo_subtitle", ""),
                    promo_url=child.get("promo_url", ""),
                )
                subchildren = child.get("children", [])
                if subchildren:
                    MenuItem.objects.bulk_create([
                        MenuItem(
                            menu=menu,
                            parent=col,
                            title=s["title"],
                            url=s["url"],
                            order=_order(s["order"], s_idx),
                            is_mega=s.get("is_mega", False),
                            badge=s.get("badge", ""),
                            promo_image=s.get("promo_image", ""),
                            promo_title=s.get("promo_title", ""),
                            promo_subtitle=s.get("promo_subtitle", ""),
                            promo_url=s.get("promo_url", ""),
                        )
                        for s_idx, s in enumerate(subchildren)
                    ])


class MenuSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(max_length=255)
    handle = serializers.SlugField(max_length=255, required=False, allow_blank=True, default="")
    items = serializers.SerializerMethodField()
    items_summary = serializers.SerializerMethodField()
    items_count = serializers.SerializerMethodField()

    class Meta:
        model = Menu
        fields = ["id", "name", "handle", "items", "items_summary", "items_count", "created_at", "updated_at"]

    def _top_items(self, obj):
        return sorted((i for i in obj.items.all() if i.parent_id is None), key=lambda i: (i.order, i.created_at))

    def get_items(self, obj):
        all_items = list(obj.items.all())
        by_parent = {}
        for item in all_items:
            by_parent.setdefault(item.parent_id, []).append(item)
        for item in all_items:
            if not hasattr(item, "_prefetched_objects_cache"):
                item._prefetched_objects_cache = {}
            item._prefetched_objects_cache["children"] = sorted(
                by_parent.get(item.id, []), key=lambda c: (c.order, c.created_at)
            )
        return MenuItemSerializer(self._top_items(obj), many=True, context=self.context).data

    def get_items_summary(self, obj):
        return ", ".join(i.title for i in self._top_items(obj))

    def get_items_count(self, obj):
        return len(obj.items.all())

    def validate_name(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError("Menu name is required.")
        return value.strip()

    def validate(self, attrs):
        store = self.context["request"].store
        others = Menu.objects.filter(store=store)
        if self.instance:
            others = others.exclude(pk=self.instance.pk)
        name = attrs.get("name")
        if name:
            duplicate_name = others.annotate(
                _normalized_name=Lower(Trim("name", characters=" \t\n\r\f\v"))
            ).filter(_normalized_name=name.strip().lower()).exists()
            if duplicate_name:
                raise serializers.ValidationError({"name": "A menu with this name already exists."})

        handle = attrs.get("handle")
        explicit_handle = "handle" in self.initial_data and bool(handle)
        if explicit_handle and others.filter(handle=handle).exists():
            raise serializers.ValidationError({"handle": "A menu with this handle already exists."})
        if not explicit_handle and (self.instance is None or name):
            self._generated_handle = _available_menu_handle(store, name or self.instance.name, self.instance.pk if self.instance else None)

        if "items" in self.context["request"].data:
            self._items = _clean_menu_items(self.context["request"].data.get("items"))
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        name = validated_data["name"].strip()
        handle = validated_data.get("handle") or getattr(self, "_generated_handle", "")
        try:
            menu = Menu.objects.create(store=self.context["request"].store, name=name, handle=handle)
        except IntegrityError as error:
            field = _menu_uniqueness_conflict_field(error)
            if field is None:
                raise
            raise serializers.ValidationError(
                {field: f"A menu with this {field} already exists."}
            ) from error
        _sync_menu_items(menu, getattr(self, "_items", []))
        return menu

    @transaction.atomic
    def update(self, instance, validated_data):
        instance.name = validated_data.get("name", instance.name).strip()
        if validated_data.get("handle"):
            instance.handle = validated_data["handle"]
        elif "name" in validated_data:
            instance.handle = getattr(self, "_generated_handle", "")
        try:
            instance.save()
        except IntegrityError as error:
            field = _menu_uniqueness_conflict_field(error)
            if field is None:
                raise
            raise serializers.ValidationError(
                {field: f"A menu with this {field} already exists."}
            ) from error
        if hasattr(self, "_items"):
            _sync_menu_items(instance, self._items)
        return instance


def _menu_context(request, menus):
    """What the menu serializers need to mark broken links: every link of these menus checked together."""
    urls = [item.url for menu in menus for item in menu.items.all() if item.url]
    return {"request": request, "broken_urls": dead_menu_urls(request.store, urls)}


def _menu_data(request, menu):
    """One menu as the admin sees it, read fresh after a save, with its broken links marked."""
    menu = Menu.objects.prefetch_related("items__children").get(pk=menu.pk)
    return MenuSerializer(menu, context=_menu_context(request, [menu])).data


class MenusView(StoreThemeView):
    """
    GET  /api/v1/themes/menus/    list all menus for store
    POST /api/v1/themes/menus/    create menu { name, handle?, items?: [...] }
    """

    def get(self, request):
        menus = list(Menu.objects.filter(store=request.store).prefetch_related("items__children").order_by("created_at"))
        return Response(MenuSerializer(menus, many=True, context=_menu_context(request, menus)).data)

    def post(self, request):
        serializer = MenuSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(_menu_data(request, serializer.instance), status=status.HTTP_201_CREATED)


class MenuView(StoreThemeView):
    """GET / PUT / PATCH / DELETE /api/v1/themes/menus/<id>/"""

    def get_menu(self, menu_id):
        return get_object_or_404(
            Menu.objects.prefetch_related("items__children"), store=self.request.store, pk=menu_id
        )

    def get(self, request, menu_id):
        return Response(_menu_data(request, self.get_menu(menu_id)))

    def put(self, request, menu_id):
        serializer = MenuSerializer(self.get_menu(menu_id), data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(_menu_data(request, serializer.instance))

    def patch(self, request, menu_id):
        serializer = MenuSerializer(
            self.get_menu(menu_id), data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(_menu_data(request, serializer.instance))

    def delete(self, request, menu_id):
        self.get_menu(menu_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class UrlRedirectSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(read_only=True)
    path = serializers.CharField(max_length=500)
    target = serializers.CharField(max_length=500)

    class Meta:
        model = UrlRedirect
        fields = ["id", "path", "target", "created_at", "updated_at"]

    def validate_path(self, value):
        val = value.strip()
        if not val:
            raise serializers.ValidationError("Redirect from path is required.")
        if not val.startswith("/"):
            val = "/" + val
        return val

    def validate_target(self, value):
        val = value.strip()
        if not val:
            raise serializers.ValidationError("Redirect to target is required.")
        if not (val.startswith("/") or val.startswith("http://") or val.startswith("https://")):
            val = "/" + val
        return val

    def validate(self, attrs):
        store = self.context["request"].store
        path = attrs.get("path")
        target = attrs.get("target")
        if path and target and path.rstrip("/") == target.rstrip("/"):
            raise serializers.ValidationError(
                {"target": "Destination path cannot be identical to the redirect from path."}
            )
        if path:
            qs = UrlRedirect.objects.filter(store=store, path=path)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError({"path": "A redirect for this path already exists."})
        return attrs

    def create(self, validated_data):
        return UrlRedirect.objects.create(store=self.context["request"].store, **validated_data)


class UrlRedirectsView(StoreThemeView):
    """
    GET  /api/v1/themes/redirects/    list all URL redirects
    POST /api/v1/themes/redirects/    create URL redirect { path, target }
    """

    def get(self, request):
        redirects = UrlRedirect.objects.filter(store=request.store).order_by("-created_at")
        return Response(UrlRedirectSerializer(redirects, many=True, context={"request": request}).data)

    def post(self, request):
        serializer = UrlRedirectSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class UrlRedirectView(StoreThemeView):
    """GET / PATCH / DELETE /api/v1/themes/redirects/<id>/"""

    def get_redirect(self, redirect_id):
        return get_object_or_404(UrlRedirect, store=self.request.store, pk=redirect_id)

    def get(self, request, redirect_id):
        return Response(
            UrlRedirectSerializer(self.get_redirect(redirect_id), context={"request": request}).data
        )

    def patch(self, request, redirect_id):
        serializer = UrlRedirectSerializer(
            self.get_redirect(redirect_id), data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request, redirect_id):
        self.get_redirect(redirect_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


