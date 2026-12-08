import copy
import hashlib
import json
import re
import time
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import F
from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404

from liquid.exceptions import LiquidError
from markupsafe import escape

from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import BaseRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.models import Collection
from apps.catalog.services import published_products
from apps.core.permissions import HasStorePermission, IsStoreMember
from apps.tenancy.models import Store

from .. import cart as cart_data, presets
from .. import section_sync as sync
from ..customizer import read_settings, save_settings, validate_settings
from ..default_provisioning import reset_file
from ..models import StorePage, StoreTheme
from ..rendering import DEFAULT_SORT, _catalog, _collect_fonts, google_fonts_link, parse_collection_filters, render_page, render_synced_section_fast, shop_url
from ..schemas import PAGES, base_page, default_template, is_page_key, public_schema, resolve, validate_custom_data
from ..services import (
    MAX_THEMES, _theme_of, code_files, create_page_template, create_theme, delete_path, delete_theme, duplicate_theme,
    generate_css_variables, page_template_keys, page_templates, publish_theme, rename_path, rename_theme,
    restore_section, save_file, save_section_values, starter_files, store_themes, synced_files, templates_changed,
)
from .base import StoreThemeView, _float_or_none, _int_or_none
from .storefront_auth import CUSTOMER_LINK_PARAM, get_storefront_customer
from .theme_images import PREVIEW_EDITOR


class ThemeFilesView(StoreThemeView):
    """
    GET    /api/v1/themes/files/            all files of the store's theme
    POST   /api/v1/themes/files/            create or save {path, content}
    DELETE /api/v1/themes/files/?path=...   delete a file or a folder
    """

    def get(self, request):
        theme_record = self.store_theme()
        files = code_files(theme_record)

        return Response({
            "store": str(request.store.store_id),
            "storefrontUrl": request.build_absolute_uri(
                shop_url(request.store) + "/"
            ),
            "theme": {
                "id": str(theme_record.theme.id),
                "name": theme_record.theme.name,
                "published": theme_record.is_active,
            },
            "files": [
                {
                    "path": path,
                    "content": content,
                }
                for path, content in files.items()
            ],
        })

    def post(self, request):
        if request.data.get("reset") in (True, "true"):  # {path, reset: true}: put the file back to its default
            saved = reset_file(self.store_theme(), request.data.get("path"))
        else:
            saved = save_file(
                self.store_theme(),
                request.data.get("path"),
                request.data.get("content", ""),
                base_version=_int_or_none(request.data.get("base_version")),
                client=str(request.data.get("client") or "")[:64],
                started_at=_float_or_none(request.data.get("started_at")),
            )

        body = {
            "path": saved.file_path,
            "size": saved.file_size,
        }
        # A synced section (sections/footer.liquid): its new version, values and any conflict
        if getattr(saved, "sync", None):
            body["sync"] = saved.sync
        return Response(body)

    def delete(self, request):
        removed = delete_path(
            self.store_theme(),
            request.query_params.get("path"),
        )

        return Response({
            "deleted": removed,
        })


class ThemeRenameView(StoreThemeView):
    """
    POST /api/v1/themes/files/rename/
    {source, target}
    """

    def post(self, request):
        moves = rename_path(
            self.store_theme(),
            request.data.get("source"),
            request.data.get("target"),
        )

        return Response({
            "moved": moves,
        })


def _keep_sections(store_theme, clean):
    """Saving the theme's other settings never touches the synced sections: their newest saved values stay."""
    from ..models import StoreTheme

    fresh = StoreTheme.objects.filter(pk=store_theme.pk).values_list("custom_data", flat=True).first() or {}
    if fresh.get("sections"):
        clean["sections"] = fresh["sections"]


def _templates_changed(store_theme, before, data):
    bases = data.get("section_versions") if isinstance(data.get("section_versions"), dict) else {}
    return templates_changed(
        store_theme, before, client=str(data.get("client") or "")[:64],
        base_versions={name: _int_or_none(bases.get(name)) for name in sync.SYNCED_TEMPLATES if name in bases},
        started_at=_float_or_none(data.get("started_at")),
    )


def _save_sections(store_theme, sections, data):
    """{"header": {"settings": {...}, "blocks": [...]}, "footer": {...}} -> each synced section saved (values + its file)."""
    if not sections:
        return {}
    bases = data.get("section_versions") if isinstance(data.get("section_versions"), dict) else {}
    client = str(data.get("client") or "")[:64]
    saved = {}
    for name, values in sections.items():
        if name not in sync.SYNCED_SECTIONS:
            raise ValidationError({"sections": f"Unknown section: {name}."})
        if not isinstance(values, dict):
            raise ValidationError({"sections": f"{name}: expected an object."})
        store_theme.refresh_from_db(fields=["custom_data"])
        saved[name] = save_section_values(
            store_theme, name, values, client=client, base_version=_int_or_none(bases.get(name)),
            started_at=_float_or_none(data.get("started_at")),
        )
    return saved


class ThemeSettingsView(StoreThemeView):
    """
    GET /api/v1/themes/settings/
        section layout and settings with defaults

    PUT /api/v1/themes/settings/
        replace them; validated against the schema
    """

    def get(self, request):
        return Response(
            resolve(self.store_theme().custom_data)
        )

    def patch(self, request):
        """
        PATCH /api/v1/themes/settings/  only what changed (the customizer autosaves this way):
        {"settings": {...}, "templates": {"index": {"order": [...], "sections": {"<id>": {...} | null}}}}
        null removes a section. The merged result is validated like a full save.
        """
        body = request.data
        if not isinstance(body, dict):
            raise ValidationError("Expected an object.")

        store_theme = self.store_theme()
        data = copy.deepcopy(store_theme.custom_data or {})
        if body.get("settings") is not None:
            if not isinstance(body["settings"], dict):
                raise ValidationError({"settings": "Expected an object."})
            data.setdefault("settings", {}).update(body["settings"])
        merged = resolve(data)

        templates = body.get("templates") or {}
        if not isinstance(templates, dict):
            raise ValidationError({"templates": "Expected an object."})

        for page, changes in templates.items():
            if not is_page_key(page) or not isinstance(changes, dict):
                raise ValidationError({"templates": f"Unknown page: {page}."})
            if page not in merged["templates"]:
                if page in PAGES:
                    merged["templates"][page] = default_template(page)
                else:
                    raise ValidationError({"templates": f"Unknown page template: {page}."})
            target = merged["templates"][page]
            for section_id, section in (changes.get("sections") or {}).items():
                if section is None:
                    target["sections"].pop(section_id, None)
                else:
                    target["sections"][section_id] = section
            if "order" in changes:
                target["order"] = changes["order"]

        sections = body.get("sections")
        if sections is not None and not isinstance(sections, dict):
            raise ValidationError({"sections": "Expected an object."})

        saved_templates = None
        if body.get("settings") is not None or templates:
            # Synced sections are saved below, by their own path (they also change their file)
            before = resolve(store_theme.custom_data)["templates"]
            merged.pop("sections", None)
            clean = validate_custom_data(merged)
            _keep_sections(store_theme, clean)
            store_theme.custom_data = clean
            store_theme.save(update_fields=["custom_data", "updated_at"])
            # The page's section lines in templates/<page>.liquid follow its new order
            saved_templates = _templates_changed(store_theme, before, request.data)

        saved_sections = _save_sections(store_theme, sections, request.data)
        reply = {"saved": True}
        if saved_sections:
            reply["sections"] = saved_sections
        if saved_templates:
            reply["templates"] = saved_templates
        return Response(reply)

    def put(self, request):
        store_theme = self.store_theme()
        data = dict(request.data) if isinstance(request.data, dict) else request.data
        sections = data.pop("sections", None) if isinstance(data, dict) else None

        clean = validate_custom_data(data)
        clean.pop("sections", None)
        _keep_sections(store_theme, clean)
        before = resolve(store_theme.custom_data)["templates"]
        store_theme.custom_data = clean

        store_theme.save(
            update_fields=[
                "custom_data",
                "updated_at",
            ]
        )

        _templates_changed(store_theme, before, request.data if isinstance(request.data, dict) else {})
        if isinstance(sections, dict):
            _save_sections(store_theme, sections, request.data)

        return Response(
            resolve(store_theme.custom_data),
            status=status.HTTP_200_OK,
        )


class ThemeLibraryView(APIView):
    """
    The store's themes: one published, the rest drafts. These calls never open a theme for editing,
    so they don't send X-Theme-Id and they don't touch any theme's files.

    GET  /api/v1/themes/library/
         {"themes": [{id, name, preset, published, updated_at}], "presets": [ready-made themes]}
    POST /api/v1/themes/library/   {"source": "<preset slug>" | "blank" | "<theme id>", "name"}
         add a theme: the store's first is published, later ones are drafts
    """

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "themes"

    def get(self, request):
        return Response({
            "themes": [_library_item(t) for t in store_themes(request.store)],
            "presets": [presets.public(p) for p in presets.list_presets()],
            "max": MAX_THEMES,
        })

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        source = data.get("source") or "blank"
        store = request.store
        by = request.user.email
        if source == "blank":
            created = create_theme(store, data.get("name"), starter_files(), {}, created_by=by)
        elif isinstance(source, str) and re.fullmatch(r"[0-9a-fA-F-]{32,36}", source):
            created = duplicate_theme(store, source, data.get("name"), created_by=by)
        else:
            preset = presets.get_preset(source)
            files, custom_data, theme_data = presets.build(source)
            created = create_theme(store, data.get("name") or preset["name"], files, custom_data, theme_data,
                                   created_by=by)
        return Response(_library_item(created), status=status.HTTP_201_CREATED)


class ThemeLibraryItemView(APIView):
    """
    PATCH  /api/v1/themes/library/<id>/   {"name"}  rename
    DELETE /api/v1/themes/library/<id>/            delete a draft (the published theme can't be deleted)
    """

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "themes"

    def patch(self, request, theme_id):
        name = request.data.get("name") if isinstance(request.data, dict) else None
        return Response(_library_item(rename_theme(request.store, theme_id, name)))

    def delete(self, request, theme_id):
        delete_theme(request.store, theme_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ThemePublishView(ThemeLibraryItemView):
    """POST /api/v1/themes/library/<id>/publish/   make it the live theme; the one that was live becomes a draft"""

    http_method_names = ["post", "options"]

    def post(self, request, theme_id):
        return Response(_library_item(publish_theme(request.store, theme_id)))


def _library_item(store_theme):
    theme = store_theme.theme
    return {
        "id": str(theme.id),
        "name": theme.name,
        "preset": (theme.theme_data or {}).get("preset"),
        "published": store_theme.is_active,
        "updated_at": theme.updated_at.isoformat(),
    }


class ThemeCustomizerView(StoreThemeView):
    """
    GET  /api/v1/themes/customizer/
         current colors, fonts and button radius

    POST /api/v1/themes/customizer/
         save any subset of them into theme_data
    """

    def get(self, request):
        return Response(
            read_settings(
                self.store_theme().theme
            )
        )

    def post(self, request):
        clean, errors = validate_settings(
            request.data
        )

        if errors:
            return Response(
                errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        theme = self.store_theme().theme

        save_settings(
            theme,
            clean,
        )

        return Response(
            read_settings(theme)
        )


class ThemeSectionsView(StoreThemeView):
    """
    GET /api/v1/themes/sections/
        what syncs with the customizer (code <-> customizer):
        {"header": {kind: "section", spec, values, version, path, label},
         "index":  {kind: "template", page, template: {order, sections}, version, path, label}}
    """

    def get(self, request):
        return Response(synced_files(self.store_theme()))


class SectionHistoryView(StoreThemeView):
    """
    GET  /api/v1/themes/sections/<name>/history/    the last 20 versions of its file
    POST /api/v1/themes/sections/<name>/history/    {index} puts that version back
    """

    def _name(self, name):
        if name not in sync.SYNCED_FILES:
            raise Http404
        return name

    def get(self, request, name):
        store_theme = self.store_theme()
        self._name(name)
        return Response({
            "version": sync.section_state(store_theme.theme, name)["version"],
            "history": sync.history_of(store_theme.theme, name),
        })

    def post(self, request, name):
        index = _int_or_none(request.data.get("index"))
        if index is None:
            raise ValidationError({"index": "Which version to restore."})
        saved = restore_section(
            self.store_theme(), self._name(name), index, client=str(request.data.get("client") or "")[:64],
        )
        return Response({"path": saved.file_path, "size": saved.file_size, "sync": saved.sync})


class EventStreamRenderer(BaseRenderer):
    media_type = "text/event-stream"
    format = "event-stream"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        return json.dumps(data).encode("utf-8")


class ThemeEventsView(StoreThemeView):
    """
    GET /api/v1/themes/events/?after=<seq>   Server-Sent Events for this store
        "section" events when a synced section changes (from the customizer, the code editor or a restore).
    Each connection stays open about a minute; the client reconnects with ?after=<last id>.
    """

    renderer_classes = [JSONRenderer, EventStreamRenderer]
    STREAM_SECONDS = 55
    PING_SECONDS = 15

    def get(self, request):
        store_id = request.store.pk
        after = _int_or_none(request.query_params.get("after"))
        if after is None:
            after = sync.EVENTS.last_seq
        # The stream holds no database connection while it waits
        if not connection.in_atomic_block:
            connection.close()

        def stream():
            last = after
            yield f"retry: 1000\nevent: hello\ndata: {json.dumps({'seq': last})}\n\n"
            ends = time.monotonic() + self.STREAM_SECONDS
            while time.monotonic() < ends:
                events, last = sync.EVENTS.wait(store_id, last, min(self.PING_SECONDS, max(ends - time.monotonic(), 0.1)))
                if not events:
                    yield ": ping\n\n"
                    continue
                for seq, payload in events:
                    yield f"id: {seq}\nevent: {payload.get('type', 'message')}\ndata: {json.dumps(payload)}\n\n"

        response = StreamingHttpResponse(stream(), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response


class SyncTimingsView(StoreThemeView):
    """
    GET  /api/v1/themes/sync-timings/   average and slowest "change made -> preview updated" times
    POST /api/v1/themes/sync-timings/   {kind, ms} reported by the customizer / code editor
    """

    action_permissions = {"POST": "themes.view"}
    # "<section>: <step>" for every synced section, e.g. "header: sidebar -> preview":
    #   sidebar -> preview     customizer: an edit, until the preview shows it
    #   code save -> preview   Save in Edit code, until the customizer's preview shows it
    #   sidebar -> code        customizer: an edit, until Edit code shows the new file
    #   code save -> blocks    Save in Edit code, until the response (sidebar rebuilt)
    KINDS = sync.TIMING_KINDS

    def get(self, request):
        return Response(sync.TIMINGS.summary())

    def post(self, request):
        kind = request.data.get("kind")
        try:
            ms = float(request.data.get("ms"))
        except (TypeError, ValueError):
            ms = -1
        if kind not in self.KINDS or not 0 <= ms < 600000:
            raise ValidationError("Expected {kind, ms}.")
        sync.TIMINGS.add(kind, ms)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------- blog posts


class PageTemplatesView(StoreThemeView):
    """
    GET    /api/v1/themes/page-templates/              Page and its alternate templates: [{key, label, path, liquid_path}]
    POST   /api/v1/themes/page-templates/  {name}      a new template (a copy of Page): templates/page.<name>.liquid + .json
    DELETE /api/v1/themes/page-templates/?key=page.x   delete it (its pages go back to Page)
    """

    def get(self, request):
        return Response({"templates": page_templates(self.store_theme())})

    def post(self, request):
        store_theme = self.store_theme()
        key = create_page_template(store_theme, request.data.get("name"))
        return Response(
            {"key": key, "templates": page_templates(store_theme)}, status=status.HTTP_201_CREATED,
        )

    def delete(self, request):
        key = request.query_params.get("key") or ""
        store_theme = self.store_theme()
        if key not in page_template_keys(store_theme.custom_data):
            raise ValidationError({"key": "Unknown page template."})
        delete_path(store_theme, f"templates/{key}.liquid")
        return Response({"templates": page_templates(store_theme)})


def _preview_target(request):
    """
    (page, render_page arguments, message) for a theme preview page.
    The product page shows ?product=<id> or the newest product; the collection page shows all products;
    the article page shows ?article=<handle> or the newest post. The cart is rendered from the existing
    cart snippet, so it uses the home page's theme data rather than a saved cart template.
    message: why the page can't be shown (no product to show), else None.
    """
    page = request.query_params.get("page") or "index"
    if page == "cart":
        return "index", {"cart_page": True}, None
    if page == "wishlist":
        preview_cart = cart_data.preview_id(request.store, request.user)
        ids = cart_data.get_wishlist(request.store, request, preview_cart)
        products = _catalog(request.store).filter(pk__in=ids)
        ordered_products = {str(product.pk): product for product in products}
        visible_ids = [str(pid) for pid in ids if str(pid) in ordered_products]
        return "index", {
            "wishlist_page_ids": visible_ids,
            "wishlist_products": ordered_products,
            # Only the owner's explicit "Sample products (preview only)" option; never on its own
            "wishlist_samples": request.query_params.get("sample_products") == "1",
        }, None
    if not is_page_key(page):
        raise ValidationError({"page": f"page must be one of: {', '.join(PAGES)}, or a page.<name> template."})
    if page == "collection":
        # ?collection=<handle or id>: that collection (the owner sees a draft or unpublished one here too);
        # otherwise all products
        value = (request.query_params.get("collection") or "").strip()
        chosen = None
        if value:
            own = Collection.objects.filter(store=request.store)
            try:
                chosen = own.filter(pk=uuid.UUID(value)).first()
            except ValueError:
                chosen = own.filter(handle=value).first()
        collection_data = {"name": chosen.name, "obj": chosen} if chosen is not None else {"name": "Search results" if request.query_params.get("q") else "All products", "obj": None}
        target = {
            "collection": collection_data,
            "filters": parse_collection_filters(request.query_params),
            "sort": request.query_params.get("sort", DEFAULT_SORT),
            # "page" names the template here, so a storefront ?page=2 arrives as page_number
            "page_number": int(request.query_params.get("page_number") or request.query_params.get("page") or 1)
            if str(request.query_params.get("page_number") or request.query_params.get("page") or "1").isdigit() else 1,
        }
        return page, target, None
    if page == "product":
        products = published_products(request.store)
        try:
            chosen = products.filter(pk=uuid.UUID(request.query_params.get("product", ""))).first()
        except ValueError:
            chosen = None
        product = chosen or products.order_by("-created_at").first()
        if product is None:
            return page, {}, "Add an active product on the Online Store to preview the product page."
        return page, {"product": product}, None
    if base_page(page) == "page":
        # ?handle=<handle>: that page; otherwise the first visible one, or a sample
        handle = request.query_params.get("handle") or None
        if page == "page" and handle:
            # Like the storefront, show the page with its own template (page.about-us), not the plain "page" one
            own = StorePage.objects.filter(store=request.store, handle=handle).values_list("template", flat=True).first()
            if own and is_page_key(own) and base_page(own) == "page":
                page = own
        return page, {"page_handle": handle}, None
    if page == "article":
        # ?article=<handle>: that post; otherwise the newest
        return page, {"article": request.query_params.get("article") or None}, None
    return page, {}, None


class ThemePreviewView(StoreThemeView):
    """
    POST /api/v1/themes/preview/?page=&product=&scroll=&selected=  {unsaved custom_data} -> {"html": ...}
    Renders a page (Home by default) with the customizer's unsaved sections,
    for its live preview, with drag handles on every section. Nothing is saved.
    """

    action_permissions = {"POST": "themes.view"}

    def post(self, request):
        preview_data = request.data
        if isinstance(request.data, dict):
            # The customizer may attach an empty, temporary cart entry while switching preview pages
            # (and keeps it when moving on to another page, e.g. checkout).
            # Cart markup is a shared snippet, not an editable/saved template, so omit that entry
            # before validating the theme data.
            templates = request.data.get("templates")
            if isinstance(templates, dict) and ("cart" in templates or "wishlist" in templates):
                preview_data = {**request.data, "templates": {**templates}}
                preview_data["templates"].pop("cart", None)
                preview_data["templates"].pop("wishlist", None)
        clean = validate_custom_data(preview_data)
        page, target, message = _preview_target(request)
        # ?customer=login|register|account: the customer page (templates/login.liquid) with the theme's header and
        # footer. The account page shows sample customer data (the editor never uses a real shopper's sign-in).
        customer_page = request.query_params.get("customer")
        if customer_page in ("login", "register", "account"):
            page, target, message = "index", {"customer_page": customer_page}, None
        if request.query_params.get(CUSTOMER_LINK_PARAM) and customer_page != "login" and customer_page != "register":
            # Signed in or registered in the preview: the account page shows that customer's own details, and every
            # other page knows them too (header shows Account, not Sign in), else the sample. The token is the same
            # signed, store-bound one the live store puts in its links.
            shopper, shopper_user = get_storefront_customer(request.store, request)
            if shopper is not None:
                target["customer"], target["customer_user"] = shopper, shopper_user
        if message:
            return Response({"html": f"<p style='padding:24px;font:15px system-ui;color:#53627E'>{escape(message)}</p>",
                             "fonts": ""})

        # ?section=<id>: just that section, to swap into the open preview (plus the fonts it may need)
        section_id = request.query_params.get("section")
        if section_id in sync.SYNCED_SECTIONS:
            started = time.perf_counter()
            html = render_synced_section_fast(request.store, section_id, clean)
            if html is not None:
                sync.TIMINGS.add(f"{section_id}: server render", (time.perf_counter() - started) * 1000)
                return Response({"html": str(html), "fonts": ""})
        if section_id:
            try:
                html = render_page(request.store, page, custom_data=clean, editor=True, only_section=section_id,
                                   cart_id=cart_data.preview_id(request.store, request.user), preview_request=request, **target)
            except LiquidError as error:
                html = f"<pre style='padding:24px;color:#b42318'>Liquid error: {escape(str(error))}</pre>"
            return Response({"html": html, "fonts": google_fonts_link(_collect_fonts(resolve(clean)))})

        try:
            html = render_page(request.store, page, custom_data=clean, editor=True,
                               cart_id=cart_data.preview_id(request.store, request.user), preview_request=request, **target)
        except LiquidError as error:
            html = f"<pre style='padding:24px;color:#b42318'>Liquid error: {escape(str(error))}</pre>"

        # Store links are site-relative (/s/<slug>/...); resolve them against the API host
        # With Edit mode off, links open inside the preview, like on the real store
        base = f'<base href="{escape(request.build_absolute_uri("/"))}" target="_self">'
        html = html.replace("<head>", "<head>" + base, 1) if "<head>" in html else base + html

        try:
            scroll = max(0, int(request.query_params.get("scroll", 0)))
        except ValueError:
            scroll = 0
        config = json.dumps({"scroll": scroll, "selected": request.query_params.get("selected", "")[:60]})
        # "<" can't appear in the JSON, so it can't close the script tag
        editor = PREVIEW_EDITOR.replace("__CONFIG__", config.replace("<", "\\u003c"))
        html = html.replace("</body>", editor + "</body>", 1) if "</body>" in html else html + editor

        return Response({"html": html})


_schema_etag = None


class ThemeSchemaView(APIView):
    """
    GET /api/v1/themes/schema/

    Returns every section type and its settings.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        # The same for every store and unchanged until the next deploy: the browser keeps it and asks only
        # whether it changed (If-None-Match), instead of downloading it on every editor load.
        global _schema_etag
        if _schema_etag is None:
            _schema_etag = '"%s"' % hashlib.sha1(json.dumps(public_schema(), sort_keys=True, default=str).encode()).hexdigest()
        headers = {"ETag": _schema_etag, "Cache-Control": "private, max-age=300, must-revalidate"}
        if _schema_etag in [tag.strip() for tag in request.headers.get("If-None-Match", "").split(",")]:
            return Response(status=status.HTTP_304_NOT_MODIFIED, headers=headers)
        return Response(public_schema(), headers=headers)


# ------------------------------------------------------------
# Theme CSS
# ------------------------------------------------------------

class CssRenderer(BaseRenderer):
    media_type = "text/css"
    format = "css"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if isinstance(data, bytes):
            return data
        return str(data or "").encode("utf-8")


class ThemeCssView(APIView):
    """
    GET /api/v1/themes/theme-css/<theme_id>/

    Generates CSS variables from a store-owned theme's theme_data.
    """

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "themes"
    http_method_names = ["get", "options"]
    renderer_classes = [JSONRenderer, CssRenderer]

    def get(self, request, theme_id):
        row = _theme_of(request.store, theme_id)
        css = generate_css_variables(row.theme.theme_data or {})
        return HttpResponse(css, content_type="text/css")


theme_css = ThemeCssView.as_view()
# ------------------------------------------------------------
