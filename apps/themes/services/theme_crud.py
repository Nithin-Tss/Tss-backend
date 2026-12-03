"""
Store themes: lifecycle of a store's own copy of a theme (install, library, publish, delete) and
bringing a private theme up to date on each use. See services/__init__.py for the module overview.
"""
import copy
import secrets
from contextvars import ContextVar

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from rest_framework import exceptions

from .. import section_sync as sync
from ..models import StoreTheme, Theme, ThemeFile
from .cache import _files_state, _prepared, _recall, _remember, clear_theme_caches
from .page_templates import _add_page_templates
from .section_data import _add_synced_sections
from .storage import NOT_IN_STARTER, REQUIRED_FILES, STARTER_VERSION, _new_file, starter_files
from .theme_upgrades import (
    _add_wishlist_blocks, _convert_footer_social, _keep_wishlist_hearts, _offer_cart_icon_block,
    _offer_search_block, _offer_wishlist_icon_block, _upgrade_footer_icon, _upgrade_untouched_starter_files,
    sync_card_cart_icon,
)

MAX_THEMES = 20

# The theme the store's admin is editing (a draft, or the published one), set per request by the
# theme API from the X-Theme-Id header. The public storefront never sets it: it shows the published theme.
_editing_theme = ContextVar("editing_theme", default=None)


def private_slug(store):
    return f"store-{store.store_id}"


def is_private(store, theme):
    """True for a theme that is this store's own copy (as opposed to a shared theme)."""
    return (theme.theme_data or {}).get("store_id") == str(store.store_id)


def set_editing_theme(theme_id):
    return _editing_theme.set(str(theme_id) if theme_id else None)


def reset_editing_theme(token):
    _editing_theme.reset(token)


def _install(store, files, custom_data, name=None, publish=True, theme_data=None, created_by=""):
    """A new private copy of a theme for the store. Published, or kept as a draft next to the live theme."""
    base = private_slug(store)
    slug = base if not Theme.objects.filter(slug=base).exists() else f"{base}-{secrets.token_hex(4)}"
    theme, created = Theme.objects.get_or_create(
        slug=slug,
        defaults={
            "name": (name or f"{store.store_name} theme")[:100],
            "description": "This store's own copy of its theme.",
            "category": "store",
            "version": STARTER_VERSION,
            "theme_data": {"store_id": str(store.store_id), **(theme_data or {})},
        },
    )

    if created:
        ThemeFile.objects.bulk_create(
            [_new_file(theme, path, content) for path, content in files.items()]
        )

    if publish:
        StoreTheme.objects.filter(store=store, is_active=True).update(is_active=False)

    return StoreTheme.objects.create(
        store=store,
        theme=theme,
        installed_version=theme.version,
        custom_data=custom_data,
        is_active=publish,
        created_by=created_by,
    )


def _add_missing_starter_files(theme):
    """
    Themes created before the starter theme existed lack its templates,
    sections and snippets. Add only the missing ones; never overwrite.
    """
    have = set(theme.files.values_list("file_path", flat=True))

    if REQUIRED_FILES - NOT_IN_STARTER <= have:
        return

    ThemeFile.objects.bulk_create(
        [
            _new_file(theme, path, content)
            for path, content in starter_files().items()
            if path not in have
        ]
    )


def _prepare(store_theme, new_store=False):
    """Bring a private theme up to date with the starter (see the helpers it calls)."""
    _add_missing_starter_files(store_theme.theme)
    _upgrade_untouched_starter_files(store_theme.theme)
    _add_synced_sections(store_theme.theme, store_theme.custom_data)
    _add_wishlist_blocks(store_theme)
    _convert_footer_social(store_theme)
    _offer_wishlist_icon_block(store_theme.theme)
    _offer_cart_icon_block(store_theme.theme)
    _offer_search_block(store_theme)
    _keep_wishlist_hearts(store_theme, new_store=new_store)
    _add_page_templates(store_theme)
    sync_card_cart_icon(store_theme)
    _upgrade_footer_icon(store_theme.theme)


def _prepare_once(store_theme, new_store=False):
    # Looked up on the package, not this module's own globals, so tests can mock.patch.object(services, "_prepare", ...).
    from . import _prepare

    theme = store_theme.theme
    key = (store_theme.pk, store_theme.theme_id)
    state = (store_theme.updated_at, theme.updated_at, _files_state(theme))
    if _recall(_prepared, key) == state:
        return
    _prepare(store_theme, new_store=new_store)
    # _prepare may have saved things: remember the state it left, read again
    store_theme.refresh_from_db(fields=["updated_at"])
    theme.refresh_from_db(fields=["updated_at"])
    _remember(_prepared, key, (store_theme.updated_at, theme.updated_at, _files_state(theme)))


def get_store_theme(store):
    """
    The theme being used: the one the admin is editing (a draft or the published one, see
    set_editing_theme), otherwise the published theme. Installs a private copy of the starter
    on first use.
    """
    wanted = _editing_theme.get()
    if wanted:
        try:
            found = StoreTheme.objects.select_related("theme").filter(store=store, theme_id=wanted).first()
        except (ValueError, ValidationError):  # not a uuid
            found = None
        if found is None or not is_private(store, found.theme):
            raise exceptions.NotFound("That theme doesn't exist.")
        _prepare_once(found)
        return found

    current = (
        StoreTheme.objects.select_related("theme")
        .filter(store=store, is_active=True)
        .first()
    )

    if current and is_private(store, current.theme):
        _prepare_once(current)
        return current

    if current:
        files = {f.file_path: f.content for f in current.theme.files.all()}
        custom_data = current.custom_data
    else:
        files, custom_data = starter_files(), {}

    try:
        with transaction.atomic():
            # Installed on first use (maybe by a shopper's visit): credited to the store's creator
            installed = _install(store, files, custom_data, created_by=store.created_by)
    except IntegrityError:
        # Another request installed it at the same moment.
        installed = StoreTheme.objects.select_related("theme").get(store=store, is_active=True)

    _prepare(installed, new_store=current is None)
    if current is None:  # a brand-new theme from the starter: new stores also get the default tree
        from ..default_provisioning import provision_default_files
        provision_default_files(installed)
    return installed


# ------------------------------------------------- the store's themes: one published, the rest drafts

def store_themes(store):
    """The store's own themes, the published one first -> [StoreTheme]."""
    rows = [t for t in StoreTheme.objects.select_related("theme").filter(store=store) if is_private(store, t.theme)]
    return sorted(rows, key=lambda t: (not t.is_active, -t.theme.created_at.timestamp()))


def _theme_of(store, theme_id):
    try:
        row = StoreTheme.objects.select_related("theme").filter(store=store, theme_id=theme_id).first()
    except (ValueError, ValidationError):
        row = None
    if row is None or not is_private(store, row.theme):
        raise exceptions.NotFound("That theme doesn't exist.")
    return row


def _clean_name(name):
    name = " ".join(str(name or "").split())
    if not name:
        raise exceptions.ValidationError({"name": "Give the theme a name."})
    if len(name) > 60:
        raise exceptions.ValidationError({"name": "Use 60 characters or fewer."})
    return name


@transaction.atomic
def create_theme(store, name, files, custom_data, theme_data=None, created_by=""):
    """
    Add a theme to the store's library. The store's first theme is published (nothing is live yet);
    every later one is a draft: the published theme is not touched.
    """
    name = _clean_name(name)
    if len(store_themes(store)) >= MAX_THEMES:
        raise exceptions.ValidationError({"detail": f"A store can have at most {MAX_THEMES} themes. Delete one first."})
    first = not StoreTheme.objects.filter(store=store, is_active=True).exists()
    created = _install(store, files, custom_data, name=name, publish=first, theme_data=theme_data,
                       created_by=created_by)
    _prepare(created, new_store=True)
    return created


def duplicate_theme(store, theme_id, name, created_by=""):
    source = _theme_of(store, theme_id)
    _prepare(source)
    files = {f.file_path: f.content for f in source.theme.files.all()}
    data = {k: v for k, v in (source.theme.theme_data or {}).items() if k == "preset"}
    return create_theme(store, name, files, copy.deepcopy(source.custom_data), theme_data=data,
                        created_by=created_by)


@transaction.atomic
def publish_theme(store, theme_id):
    """Make a draft the store's live theme. The one that was live becomes a draft; nothing in it changes."""
    target = _theme_of(store, theme_id)
    if target.is_active:
        return target
    StoreTheme.objects.filter(store=store, is_active=True).update(is_active=False)
    target.is_active = True
    target.save(update_fields=["is_active", "updated_at"])
    return target


def rename_theme(store, theme_id, name):
    row = _theme_of(store, theme_id)
    row.theme.name = _clean_name(name)
    row.theme.save(update_fields=["name", "updated_at"])
    return row


@transaction.atomic
def delete_theme(store, theme_id):
    row = _theme_of(store, theme_id)
    if row.is_active:
        raise exceptions.ValidationError({"detail": "This theme is published. Publish another theme first, then delete this one."})
    theme = row.theme
    row.delete()
    ThemeFile.objects.filter(theme=theme).delete()
    theme.delete()


@transaction.atomic
def remove_store_themes(store):
    """
    For a store being permanently deleted (tenancy.services.delete_store): its theme assignments go,
    and each theme they used goes too only when it is this store's own copy (is_private) and no other
    store's assignment still uses it. Shared themes, and other stores' assignments, files and
    customizations, are never touched.
    """
    themes = {row.theme_id: row.theme for row in StoreTheme.objects.select_related("theme").filter(store=store)}
    StoreTheme.objects.filter(store=store).delete()
    for theme in themes.values():
        if is_private(store, theme) and not StoreTheme.objects.filter(theme=theme).exists():
            ThemeFile.objects.filter(theme=theme).delete()
            theme.delete()
