"""
Settings as code.

The customizer's choices (store-wide settings, and each page's sections and
blocks) are also shown in the code editor as JSON files, like Shopify's
config/settings_data.json and templates/*.json. They are not stored as theme
files: they are generated from StoreTheme.custom_data when the file list is
read, and saving one validates it and writes it back to custom_data. So an
edit in the customizer shows up in the code editor, and an edit in the code
shows up in the customizer, from one source of truth.
"""
import json
import re
from types import SimpleNamespace

from django.db import transaction
from rest_framework import exceptions

from .. import section_sync as sync
from ..models import Theme
from ..schemas import MAX_PAGE_TEMPLATES, PAGES, resolve, validate_custom_data
from .page_templates import _ensure_page_data, _ensure_page_file
from .section_data import _messages, _publish_template, save_synced_code, templates_changed
from .storage import MAX_FILE_BYTES, MAX_FILES, _check_liquid, _new_file, clean_path, page_template_keys, theme_files
from .theme_upgrades import _blocks_from_card_code
from ..theme_paths import check_new_path

SETTINGS_FILE = "config/settings_data.json"
TEMPLATE_FILES = {f"templates/{page}.json": page for page in PAGES}
SETTINGS_FILES = (SETTINGS_FILE, *TEMPLATE_FILES, "assets/images.json")
# Alternate page templates (page.contact, ...) have a settings file and a Liquid file each
PAGE_TEMPLATE_JSON = re.compile(r"^templates/(page\.[a-z0-9]+(?:-[a-z0-9]+)*)\.json$")
PAGE_TEMPLATE_LIQUID = re.compile(r"^templates/(page\.[a-z0-9]+(?:-[a-z0-9]+)*)\.liquid$")
IMAGES_FILE = "assets/images.json"


def settings_paths(store_theme):
    """Every settings file of the theme, including the alternate page templates'."""
    return (*SETTINGS_FILES, *(f"templates/{key}.json" for key in page_template_keys(store_theme.custom_data)))


def _is_settings_path(path):
    return path in SETTINGS_FILES or bool(PAGE_TEMPLATE_JSON.match(path))


def _dump(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def settings_files(store_theme):
    """{path: JSON text} of the customizer's settings, with defaults filled in."""
    data = resolve(store_theme.custom_data)
    files = {SETTINGS_FILE: _dump(data["settings"])}
    for path, page in TEMPLATE_FILES.items():
        files[path] = _dump(data["templates"][page])
    for key in page_template_keys(store_theme.custom_data):
        files[f"templates/{key}.json"] = _dump(data["templates"][key])
    return files


def images_file(store_theme):
    """The pictures uploaded in the customizer (stored in the database), listed as read-only JSON."""
    from apps.media.models import MediaAsset

    from ..models import ThemeImage

    used = _dump(store_theme.custom_data)
    rows = [
        (asset.id, asset.mime_type, asset.file_size, asset.created_at)
        for asset in MediaAsset.objects.filter(store_id=store_theme.store_id).defer("data")
    ] + [  # product photos and older pictures, kept in the older table
        (image.id, image.content_type, image.size, image.created_at)
        for image in ThemeImage.objects.filter(store_id=store_theme.store_id).defer("data")
    ]
    images = []
    for image_id, content_type, size, created_at in sorted(rows, key=lambda row: row[3], reverse=True):
        key = str(image_id)
        images.append({
            "id": key,
            "url": f"/s/_img/{key}",
            "type": content_type,
            "bytes": size,
            "uploaded": created_at.isoformat(timespec="seconds"),
            "in_use": key in used,
        })
    return _dump({
        "_note": "Pictures uploaded in the customizer (see Media assets). They are stored in the database; use the url in a "
                 "Liquid file or pick the picture in the customizer. This file is read-only.",
        "images": images,
    })


def code_files(store_theme):
    """Everything the code editor lists: the Liquid files, the settings files and the uploaded images."""
    return {**theme_files(store_theme), **settings_files(store_theme), IMAGES_FILE: images_file(store_theme)}


def _settings_conflict(store_theme, path):
    """A path that is, or holds, a settings file: those can't be deleted, moved or replaced."""
    path = path.strip("/")
    if any(p == path or p.startswith(path + "/") for p in settings_paths(store_theme)):
        raise exceptions.ValidationError(
            "Settings files are managed by the customizer. Edit what is inside them instead of deleting or renaming them."
        )


def _parse_json(path, content):
    try:
        return json.loads(content)
    except json.JSONDecodeError as error:
        raise exceptions.ValidationError(
            {"content": f"{path} is not valid JSON: {error.msg} (line {error.lineno}, column {error.colno})."}
        )


_ERROR_THEME_SETTING = re.compile(r"(?<![A-Za-z0-9_.])settings\.([A-Za-z0-9_]+)|unknown settings: ([A-Za-z0-9_]+)")
_ERROR_WHERE = re.compile(r"sections\.([A-Za-z0-9_-]+)(?:\.blocks\[(\d+)\])?(?:\.settings\.([A-Za-z0-9_]+))?")


def _json_error_line(content, message):
    """The line of the section, block or setting a validation message is about (None when it can't be found)."""
    found = _ERROR_WHERE.search(message)
    if not found:
        # config/settings_data.json: "settings.<key> must be ..." points at that key's line
        theme_setting = _ERROR_THEME_SETTING.search(message)
        if not theme_setting:
            return None
        key = re.search(r'"%s"\s*:' % re.escape(theme_setting.group(1) or theme_setting.group(2)), content)
        return content.count("\n", 0, key.start()) + 1 if key else None
    section_id, block_index, setting = found.group(1), found.group(2), found.group(3)
    unknown = re.search(r"unknown settings: ([A-Za-z0-9_]+)", message)
    if setting is None and unknown:
        setting = unknown.group(1)
    decoder = json.JSONDecoder()
    # The section's key inside "sections" (its id also appears earlier, in the "order" list)
    sections_at = re.search(r'"sections"\s*:', content)
    key_at = re.compile(r'"%s"\s*:' % re.escape(section_id)).search(content, sections_at.end() if sections_at else 0)
    if not key_at:
        return None
    at = key_at.start()
    if block_index is None and setting:
        inside = re.compile(r'"%s"\s*:' % re.escape(setting)).search(content, at)
        if inside:
            return content.count("\n", 0, inside.start()) + 1
    if block_index is not None:
        key = content.find('"blocks"', at)
        start = content.find("[", key) if key >= 0 else -1
        if start < 0:
            return content.count("\n", 0, at) + 1
        pos = start + 1
        for _ in range(int(block_index) + 1):
            while pos < len(content) and content[pos] in " \t\r\n,":
                pos += 1
            block_start = pos
            try:
                _, pos = decoder.raw_decode(content, pos)
            except ValueError:
                return content.count("\n", 0, at) + 1
        at = block_start
        if setting:
            inside = content.find(f'"{setting}"', at, pos)
            if inside >= 0:
                at = inside
    return content.count("\n", 0, at) + 1


def _save_settings_file(store_theme, path, content):
    parsed = _parse_json(path, content)
    if not isinstance(parsed, dict):
        raise exceptions.ValidationError({"content": f"{path} must contain a JSON object."})

    merged = resolve(store_theme.custom_data)
    if path == SETTINGS_FILE:
        merged["settings"] = parsed
    else:
        page = TEMPLATE_FILES.get(path) or PAGE_TEMPLATE_JSON.match(path).group(1)
        if set(parsed) - {"order", "sections"}:
            raise exceptions.ValidationError({"content": f"{path} may only contain \"order\" and \"sections\"."})
        merged["templates"][page] = parsed

    before = resolve(store_theme.custom_data)["templates"]
    try:
        store_theme.custom_data = validate_custom_data(merged)
    except exceptions.ValidationError as error:
        # Say which file the problem is in, and (for a section or block) which line
        message = " ".join(str(m) for m in _messages(error.detail))
        line = _json_error_line(content, message)
        detail = {"content": f"{path}{f' (line {line})' if line else ''}: {message}"}
        if line:
            detail["line"] = line
        raise exceptions.ValidationError(detail)
    store_theme.save(update_fields=["custom_data", "updated_at"])
    if PAGE_TEMPLATE_JSON.match(path):
        _ensure_page_file(store_theme.theme, page)
    already = templates_changed(store_theme, before, source="code")
    _publish_json_edit(store_theme, before, already)
    return SimpleNamespace(file_path=path, file_size=len(content.encode("utf-8")))


@transaction.atomic
def _publish_json_edit(store_theme, before, already):
    """
    templates/<page>.json was saved with a change inside a section (a new or edited block, a setting) that
    leaves the template's section lines alone: tell the open customizer anyway, so its sidebar and preview follow.
    """
    for name, config in sync.SYNCED_TEMPLATES.items():
        page = config["page"]
        after = resolve(store_theme.custom_data)["templates"][page]
        if name in already or after == before[page]:
            continue
        theme = Theme.objects.select_for_update().get(pk=store_theme.theme_id)
        file = theme.files.filter(file_path=config["path"]).first()
        if file is None or sync.is_legacy_template(file.content):
            continue
        version = sync.record_version(theme, name, file.content, "code")
        theme.save(update_fields=["theme_data", "updated_at"])
        _publish_template(store_theme, name, "code", version, after, file.content, "")


def save_file(store_theme, path, content, base_version=None, client="", started_at=None):
    if isinstance(path, str) and path.strip().strip("/") == IMAGES_FILE:
        raise exceptions.ValidationError({"content": "assets/images.json lists your uploaded pictures and can't be edited."})

    if isinstance(path, str) and _is_settings_path(path.strip().strip("/")):
        path = path.strip().strip("/")
        if not isinstance(content, str):
            raise exceptions.ValidationError({"content": "Content must be text."})
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise exceptions.ValidationError({"content": "File is larger than 256 KB."})
        return _save_settings_file(store_theme, path, content)

    path = clean_path(path)

    if not isinstance(content, str):
        raise exceptions.ValidationError({"content": "Content must be text."})
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise exceptions.ValidationError({"content": "File is larger than 256 KB."})
    if path.lower().endswith(".json"):  # plain JSON (locales, settings_schema, section groups)
        _parse_json(path, content)

    synced_name = sync.PATH_TO_SECTION.get(path)
    if synced_name and not (sync.SYNCED_FILES[synced_name]["kind"] == "template" and sync.is_legacy_template(content)):
        return save_synced_code(store_theme, sync.PATH_TO_SECTION[path], content, base_version=base_version, client=client,
                                started_at=started_at)

    page_template = PAGE_TEMPLATE_LIQUID.match(path)
    if path.lower().endswith(".liquid"):
        _check_liquid(content)

    theme = store_theme.theme
    existing = theme.files.filter(file_path=path).first()

    if existing:
        existing.content = content
        existing.file_size = len(content.encode("utf-8"))
        existing.save(update_fields=["content", "file_size", "updated_at"])
        if path == sync.CARD_PATH:
            _blocks_from_card_code(store_theme, content)
        return existing

    check_new_path(path)
    if theme.files.count() >= MAX_FILES:
        raise exceptions.ValidationError({"path": f"A theme can have at most {MAX_FILES} files."})

    if page_template and page_template.group(1) not in page_template_keys(store_theme.custom_data) \
            and len(page_template_keys(store_theme.custom_data)) >= MAX_PAGE_TEMPLATES:
        raise exceptions.ValidationError({"path": f"A theme can have at most {MAX_PAGE_TEMPLATES} page templates."})

    new = _new_file(theme, path, content)
    new.save()
    if page_template:
        # A new templates/page.<name>.liquid is a new template in the customizer's page list
        _ensure_page_data(store_theme, page_template.group(1))
    return new


def generate_css_variables(theme_data):
    tokens = theme_data.get("tokens", {})

    colors = tokens.get("colors", {})
    typography = tokens.get("typography", {})
    buttons = tokens.get("buttons", {})

    css_variables = []

    # Colors
    for name, value in colors.items():
        css_variables.append(f"--color-{name}: {value};")

    # Typography
    if typography.get("heading_font"):
        css_variables.append(
            f"--font-heading: {typography['heading_font']};"
        )

    if typography.get("body_font"):
        css_variables.append(
            f"--font-body: {typography['body_font']};"
        )

    # Buttons
    if buttons.get("radius"):
        css_variables.append(
            f"--button-radius: {buttons['radius']};"
        )

    return ":root {\n    " + "\n    ".join(css_variables) + "\n}"
