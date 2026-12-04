"""
Store themes.

Every store edits its own copy of a theme: the first time a store's theme
is used, the starter theme (apps/themes/starter/) - or the shared theme the
store had installed - is copied into a private Theme row whose slug is
"store-<store id>". Code edits from the editor change only that copy.
A store can keep several such themes (its library): exactly one is published (the
StoreTheme with is_active) and shows on the storefront; the others are drafts that can be
edited and previewed, and become live only when published. See set_editing_theme.
Section settings (hero text, slides, ...) live in StoreTheme.custom_data.

This package is split by responsibility:
- cache: the short-lived "already prepared / already loaded" caches.
- storage: the starter tree, a theme's raw files, and path/content primitives.
- theme_upgrades: one-time starter-file refreshes and settings->block migrations.
- page_templates: alternate page templates (page.contact, ...).
- section_data: synced sections/templates (the code <-> customizer bridge).
- settings_data: settings-as-code (config/settings_data.json, templates/*.json) and save_file.
- theme_crud: theme lifecycle (install, library, publish, delete) and get_store_theme.
- policies: Settings > Policies pages.

Every name below is re-exported exactly as the old flat services.py exposed it, so nothing
elsewhere in the codebase needs to change.
"""
from .cache import (
    Count, Max, Sum, _CACHE_MAX, _CACHE_TTL, _files_cache, _files_state, _prepared, _recall, _remember, clear_theme_caches,
    time,
)
from .storage import (
    Environment, KEEP, LiquidError, MAX_FILE_BYTES, MAX_FILES, NOT_IN_STARTER, PAGES, Path, REQUIRED_FILES, STARTER_DIR,
    STARTER_VERSION, ThemeFile, _SEGMENT, _check_liquid, _matching, _new_file, check_new_path, clean_path, delete_path,
    is_private_block, page_template_keys, rename_path, starter_files, theme_files,
)
from .theme_upgrades import (
    CARD_SECTIONS, FOOTER_SOCIAL_NETWORKS, SECTION_SCHEMAS, STARTER_REVISION, STARTER_UPGRADES, hashlib,
    validate_custom_data, _add_footer_icon_setting, _add_footer_logo_block, _add_header_wishlist_setting,
    _add_header_wishlist_styles, _add_wishlist_blocks, _blocks_from_card_code, _card_sections, _convert_footer_social,
    _footer_social_lines, _has_cart_icon_block, _has_product_card_block, _keep_wishlist_hearts, _offer_cart_icon_block,
    _offer_search_block, _offer_wishlist_icon_block, _upgrade_footer_icon, _upgrade_header_wishlist_styles,
    _upgrade_untouched_starter_files, sync_card_cart_icon,
)
from .page_templates import (
    DEFAULT_PAGE_LIQUID, MAX_PAGE_TEMPLATES, PAGE_TEMPLATE, PAGE_TEMPLATES_REVISION, STARTER_PAGE_TEMPLATES,
    _add_page_templates, _ensure_page_data, _ensure_page_file, _forget_page_template, _make_page_template,
    _template_exists, create_page_template, create_template_for_page, default_template, page_templates, slugify,
    template_label,
)
from .section_data import (
    SEEDS, SimpleNamespace, _add_synced_sections, _checked_sections, _convert_template, _label, _messages, _publish,
    _publish_template,
    _remember_removed, _save_section_code, _seed, _seed_footer, _seed_header, _when, _with_section, resolve,
    restore_section, save_section_values, save_synced_code, save_template_code, synced_files, synced_section,
    synced_sections, synced_template, templates_changed, timezone,
)
from .settings_data import (
    IMAGES_FILE, PAGE_TEMPLATE_JSON, PAGE_TEMPLATE_LIQUID, SETTINGS_FILE, SETTINGS_FILES, TEMPLATE_FILES,
    _ERROR_THEME_SETTING, _ERROR_WHERE, _dump, _is_settings_path, _json_error_line, _parse_json, _publish_json_edit,
    _save_settings_file, _settings_conflict, code_files, generate_css_variables, images_file, json, save_file,
    settings_files, settings_paths,
)
from .theme_crud import (
    ContextVar, IntegrityError, MAX_THEMES, StoreTheme, Theme, ValidationError, _add_missing_starter_files,
    _clean_name, _editing_theme, _install, _prepare, _prepare_once, _theme_of, copy, create_theme, delete_theme,
    duplicate_theme, exceptions, get_store_theme, is_private, private_slug, publish_theme, remove_store_themes,
    rename_theme, reset_editing_theme, secrets, set_editing_theme, store_themes, sync, transaction,
)
from .policies import (
    MAX_POLICY_LENGTH, POLICY_ALIASES, POLICY_ALIAS_TO_KEY, POLICY_PAGES, StorePage, canonical_policy_handle,
    policy_key_for_handle, policy_pages, read_policies, reserved_policy_handles, save_policies,
)

import re  # noqa: F401  (re-exported: the old flat module imported it at top level)
