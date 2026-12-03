"""
Synced sections and templates: the two-way link between a theme's Liquid code and the
customizer's blocks/settings, for sections.liquid-with-schema files and {% section %} templates.
See apps/themes/section_sync for the parsing/writing side of this.
"""
import copy
import time
from types import SimpleNamespace

from django.db import transaction
from django.utils import timezone
from rest_framework import exceptions

from .. import section_sync as sync
from ..schemas import SECTIONS as SECTION_SCHEMAS
from ..schemas import resolve, validate_custom_data
from ..models import Theme
from .storage import _new_file
from .theme_upgrades import (
    _add_footer_icon_setting, _add_footer_logo_block, _add_header_wishlist_setting, _footer_social_lines,
    _upgrade_header_wishlist_styles, sync_card_cart_icon,
)


def _checked_sections(data):
    """{name: ORIGINALS_REVISION it was checked with}. Older themes stored a list (revision 1)."""
    checked = data.get("synced_sections")
    if isinstance(checked, dict):
        return checked
    if isinstance(checked, list):
        return {name: 1 for name in checked}
    return {"footer": 1} if data.get("synced_sections_added") else {}


def _add_synced_sections(theme, custom_data=None):
    """
    Themes made before a section became synced (sections/<name>.liquid) get its file -
    unless the store changed the snippet it replaces, which then keeps working as it is.
    A synced template (templates/index.liquid) that is still the starter's {{ sections }}
    file gets one {% section %} line per section of the store's page, in its order.
    Each is checked once per ORIGINALS_REVISION: when more starter versions are known to be
    untouched, themes checked before are checked again.
    """
    from .storage import starter_files

    if not [n for n in sync.SYNCED_FILES if _checked_sections(theme.theme_data or {}).get(n, 0) < sync.ORIGINALS_REVISION]:
        return
    with transaction.atomic():
        # One request at a time: two at once would both add the file
        locked = Theme.objects.select_for_update().get(pk=theme.pk)
        data = locked.theme_data or {}
        checked = _checked_sections(data)
        todo = [n for n in sync.SYNCED_FILES if checked.get(n, 0) < sync.ORIGINALS_REVISION]
        if todo:
            paths = []
            for name in todo:
                config = sync.SYNCED_FILES[name]
                paths.append(config["path"])
                if config["kind"] == "section":
                    paths.append(f"snippets/{config['snippet']}.liquid")
                    if name == "header":
                        paths.append("snippets/styles.liquid")
            files = dict(locked.files.filter(file_path__in=paths).values_list("file_path", "content"))
            for name in todo:
                config = sync.SYNCED_FILES[name]
                if config["kind"] == "template":
                    _convert_template(locked, name, files.get(config["path"]), custom_data)
                    continue
                if config["path"] in files:
                    if name == "header":
                        file = locked.files.filter(file_path=config["path"]).order_by("-updated_at").first()
                        if file:
                            upgraded = _add_header_wishlist_setting(file.content)
                            if upgraded is not None:
                                sync.record_version(locked, name, file.content, "upgrade")
                                file.content = upgraded
                                file.file_size = len(upgraded.encode("utf-8"))
                                file.save(update_fields=["content", "file_size", "updated_at"])
                                sync.invalidate(locked.pk, config["path"])
                    if name == "footer":
                        file = locked.files.filter(file_path=config["path"]).order_by("-updated_at").first()
                        if file:
                            upgraded = _add_footer_logo_block(file.content)
                            if upgraded is not None:
                                sync.record_version(locked, name, file.content, "upgrade")
                                file.content = upgraded
                                file.file_size = len(upgraded.encode("utf-8"))
                                file.save(update_fields=["content", "file_size", "updated_at"])
                                sync.invalidate(locked.pk, config["path"])
                            upgraded_icon = _add_footer_icon_setting(file.content)
                            if upgraded_icon is not None:
                                sync.record_version(locked, name, file.content, "upgrade")
                                file.content = upgraded_icon
                                file.file_size = len(upgraded_icon.encode("utf-8"))
                                file.save(update_fields=["content", "file_size", "updated_at"])
                                sync.invalidate(locked.pk, config["path"])
                    if name == "header":
                        _upgrade_header_wishlist_styles(locked, files.get("snippets/styles.liquid"))
                    continue
                snippet = files.get(f"snippets/{config['snippet']}.liquid")
                if snippet is None or sync.is_original_snippet(name, snippet):
                    _new_file(locked, config["path"], starter_files()[config["path"]]).save()
                if name == "header":
                    _upgrade_header_wishlist_styles(locked, files.get("snippets/styles.liquid"))
            locked.theme_data = {
                **(locked.theme_data or data),
                "synced_sections": {**checked, **{n: sync.ORIGINALS_REVISION for n in todo}},
            }
            locked.save(update_fields=["theme_data", "updated_at"])
    theme.theme_data = locked.theme_data


def _convert_template(theme, name, content, custom_data):
    """An untouched starter {{ sections }} template becomes one section line per section, in the store's order."""
    config = sync.SYNCED_FILES[name]
    if content is None or not sync.is_original_snippet(name, content):
        return
    entries = sync.template_entries(resolve(custom_data or {})["templates"][config["page"]])
    new = sync.template_from_entries(entries, "\r\n" if "\r\n" in content else "\n")
    sync.record_version(theme, name, content, "upgrade")
    theme.files.filter(file_path=config["path"]).update(
        content=new, file_size=len(new.encode("utf-8")), updated_at=timezone.now()
    )


def _seed_header(s, store_name):
    """The header's Theme settings (Header and navigation) as the header section's values."""
    blocks = []
    for line in str(s.get("header_menu") or "").splitlines():
        label, _, url = line.partition("|")
        label, url = label.strip(), url.strip() or label.strip()
        if label:
            blocks.append({"type": "link", "settings": {"label": label, "url": url}})
    # The header has always shown the wishlist heart: it is now a block the owner can remove
    blocks.append({"type": "wishlist", "settings": {"label": "Wishlist", "show_count": True}})
    # New headers start with the cart icon (its options are the block's defaults)
    blocks.append({"type": "cart", "settings": {}})
    # Keep the existing header blocks in their original order and append Search.
    blocks.append({"type": "search", "settings": {"label": "Search", "placeholder": "Search products"}})
    return {
        "settings": {
            "logo_text": s.get("header_logo_text", ""), "logo_image": s.get("header_logo_url", ""),
            "logo_height": s.get("header_logo_height", 36), "layout": s.get("header_layout", "left"),
            "show_nav": s.get("header_show_nav", True), "collections": s.get("header_collections", 4),
            "sticky": s.get("header_sticky", True), "border": s.get("header_border", True),
            "background": s.get("header_bg", ""), "text_color": s.get("header_text", ""),
            # The announcement bar is part of the header now
            "announcement_text": s.get("announcement", "") if s.get("announcement_show") is not False else "",
            "announcement_link": s.get("announcement_link", ""), "announcement_bg": s.get("announcement_bg", ""),
            "announcement_color": s.get("announcement_text", ""),
        },
        "blocks": blocks,
    }


def _seed_footer(s, store_name):
    """The footer's Theme settings as the footer section's values (None: none were set, the footer's own default content)."""
    from .theme_upgrades import FOOTER_SOCIAL_NETWORKS

    custom = ("footer_text", "footer_menu", "footer_copyright", "footer_bg", "footer_text_color", *(f"footer_{k}" for k in FOOTER_SOCIAL_NETWORKS))
    if not any(s.get(key) for key in custom):
        return None
    blocks = []
    if s.get("footer_text"):
        blocks.append({"type": "text", "settings": {"heading": store_name, "text": s["footer_text"]}})
    if s.get("footer_show_links", True):
        blocks.append({"type": "links", "settings": {"heading": "", "menu": s.get("footer_menu") or "Home | /\nShop all | /collections/all"}})
    social = _footer_social_lines({k: s.get(f"footer_{k}", "") for k in FOOTER_SOCIAL_NETWORKS})
    if social:
        blocks.append({"type": "social", "settings": {"icons": social}})
    return {
        "settings": {"copyright": s.get("footer_copyright", ""), "background": s.get("footer_bg", ""),
                     "text_color": s.get("footer_text_color", "")},
        "blocks": blocks,
    }


# A store's first values for a synced section: what it had set before in Theme settings,
# so nothing is lost when a section becomes synced. One entry per section.
SEEDS = {"header": _seed_header, "footer": _seed_footer}


def _seed(name, theme_settings, store_name):
    seed = SEEDS.get(name)
    return seed(theme_settings, store_name) if seed else None


def _with_section(custom_data, name, values):
    return {**custom_data, "sections": {**(custom_data.get("sections") or {}), name: values}}


def synced_section(store_theme, name, files=None):
    """
    {path, content, schema, spec, values, version} of a synced section in this store's theme,
    or None (the theme has no such file, or its code is invalid: the old snippet is used).
    A store's first read fills in its values (from its earlier Theme settings) and saves them.
    """
    path = sync.SYNCED_SECTIONS[name]["path"]
    theme = store_theme.theme
    if files is not None:
        content = files.get(path)
    else:
        content = theme.files.filter(file_path=path).values_list("content", flat=True).first()
    if content is None:
        return None
    try:
        schema = sync.parse_cached(theme.pk, name, content)
    except sync.SectionCodeError:
        return None
    spec = sync.spec_of(name, schema)
    saved = (store_theme.custom_data.get("sections") or {}).get(name)
    if saved is None:
        seed = _seed(name, resolve(store_theme.custom_data)["settings"], store_theme.store.store_name)
        values = sync.clean_values(spec, seed) if seed else sync.defaults_of(spec, schema)
        store_theme.custom_data = _with_section(store_theme.custom_data, name, values)
        store_theme.save(update_fields=["custom_data", "updated_at"])
    else:
        values = sync.clean_values(spec, saved)
    return {"path": path, "content": content, "schema": schema, "spec": spec, "values": values,
            **sync.section_state(theme, name)}


def synced_sections(store_theme, files=None):
    found = {}
    for name in sync.SYNCED_SECTIONS:
        section = synced_section(store_theme, name, files)
        if section:
            found[name] = section
    return found


def _label(name):
    return sync.SYNCED_FILES[name]["label"].lower()


def _when(ts):
    return time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "earlier"


def _publish(store_theme, name, source, version, values, spec, code, client, started_at=None):
    sync.EVENTS.publish(store_theme.store_id, {
        "type": "section", "section": name, "source": source, "client": client or "",
        "version": version, "values": values, "spec": spec, "code": code, "at": time.time() * 1000,
        # When the change was made in the browser (ms), for the "change made -> preview updated" times
        "started_at": started_at,
    })


@transaction.atomic
def save_section_values(store_theme, name, raw, client="", base_version=None, started_at=None):
    """
    Blocks -> Code: the customizer saved the section's values. They are stored, and
    written into the file's schema (defaults and block order) - only those lines change.
    The newest change wins; if the code editor changed the file since, the reply says so.
    """
    current = synced_section(store_theme, name)
    if current is None:
        raise exceptions.ValidationError({"sections": f"This theme has no {sync.SYNCED_SECTIONS[name]['path']} to save into."})
    try:
        values = sync.clean_values(current["spec"], raw, strict=True)
    except ValueError as error:
        raise exceptions.ValidationError({"sections": str(error)})

    theme = Theme.objects.select_for_update().get(pk=store_theme.theme_id)
    file = theme.files.filter(file_path=current["path"]).order_by("-updated_at").first()
    if file is None:
        raise exceptions.ValidationError({"sections": f"This theme has no {current['path']} file."})
    original_code = file.content
    state = sync.section_state(theme, name)
    conflict = None
    if base_version is not None and base_version != state["version"] and state["source"] in ("code", "restore"):
        conflict = (f"The code editor changed the {_label(name)} at {_when(state['updated_at'])}. Your change here was saved on top; "
                    "the code editor's version is kept in its History.")

    if name == "header":
        was_search = any(b.get("type") == "search" for b in current["values"]["blocks"])
        has_search = any(b.get("type") == "search" for b in values["blocks"])
        if was_search != has_search:
            patched = sync.add_search_block(file.content) if has_search else sync.remove_search_render_branch(file.content)
            if patched is not None:
                file.content = patched

    code = sync.write_values(file.content, values)
    version = state["version"]
    if code != original_code:
        version = sync.record_version(theme, name, original_code, "customizer")
        file.content = code
        file.file_size = len(code.encode("utf-8"))
        file.save(update_fields=["content", "file_size", "updated_at"])
        theme.save(update_fields=["theme_data", "updated_at"])
        sync.invalidate(theme.pk, current["path"])

    store_theme.custom_data = _with_section(store_theme.custom_data, name, values)
    store_theme.save(update_fields=["custom_data", "updated_at"])
    _publish(store_theme, name, "customizer", version, values, current["spec"], code, client, started_at)
    return {"version": version, "values": values, "conflict": conflict}


@transaction.atomic
def save_synced_code(store_theme, name, content, base_version=None, client="", source="code", started_at=None):
    if sync.SYNCED_FILES[name]["kind"] == "template":
        return save_template_code(store_theme, name, content, base_version, client, source, started_at)
    return _save_section_code(store_theme, name, content, base_version, client, source, started_at)


def _save_section_code(store_theme, name, content, base_version=None, client="", source="code", started_at=None):
    """
    Code -> Blocks: the section's file was saved in Edit code (or restored). Its code is
    checked first - invalid Liquid or schema JSON is refused with its line, and the saved
    version keeps working. Settings and blocks are rebuilt: new ones appear, removed ones
    go, ids that stay keep their values.
    """
    path = sync.SYNCED_SECTIONS[name]["path"]
    try:
        new_schema = sync.parse(content, path)
    except sync.SectionCodeError as error:
        raise exceptions.ValidationError({"content": str(error), "line": error.line})

    theme = Theme.objects.select_for_update().get(pk=store_theme.theme_id)
    file = theme.files.filter(file_path=path).first()
    old_schema = None
    if file is not None:
        try:
            old_schema = sync.parse(file.content, path)
        except sync.SectionCodeError:
            old_schema = None

    # Removing Search's Liquid render branch must not erase its existing Add block option.
    if name == "header" and old_schema:
        content = sync.preserve_search_block_type(content, old_schema)
        new_schema = sync.parse(content, path)

    state = sync.section_state(theme, name)
    conflict = None
    if base_version is not None and base_version != state["version"] and state["source"] == "customizer":
        conflict = (f"The customizer changed the {_label(name)} at {_when(state['updated_at'])}. Your code was saved on top; "
                    "the customizer's version is kept in History.")

    saved = (store_theme.custom_data.get("sections") or {}).get(name)
    values = sync.merge_for_new_code(old_schema, new_schema, saved, name)
    version = sync.record_version(theme, name, file.content if file else None, source)
    if file is None:
        file = _new_file(theme, path, content)
        file.save()
    else:
        file.content = content
        file.file_size = len(content.encode("utf-8"))
        file.save(update_fields=["content", "file_size", "updated_at"])
    theme.save(update_fields=["theme_data", "updated_at"])
    sync.invalidate(theme.pk, path)

    store_theme.custom_data = _with_section(store_theme.custom_data, name, values)
    store_theme.save(update_fields=["custom_data", "updated_at"])
    spec = sync.spec_of(name, new_schema)
    _publish(store_theme, name, source, version, values, spec, content, client, started_at)
    return SimpleNamespace(file_path=path, file_size=file.file_size,
                           sync={"section": name, "version": version, "conflict": conflict, "values": values, "spec": spec})


def restore_section(store_theme, name, index, client=""):
    """Put back a version from the section's history (it becomes the newest version)."""
    content = sync.history_content(store_theme.theme, name, index)
    if content is None:
        raise exceptions.NotFound("That version is no longer kept.")
    return save_synced_code(store_theme, name, content, client=client, source="restore")


# ------------------------------------------------- synced page templates (templates/index.liquid)

def synced_template(store_theme, name, files=None):
    """{path, content, version, ..., template} of a synced template, or None (no file, or a {{ sections }} one)."""
    config = sync.SYNCED_FILES[name]
    theme = store_theme.theme
    if files is not None:
        content = files.get(config["path"])
    else:
        content = theme.files.filter(file_path=config["path"]).values_list("content", flat=True).first()
    if content is None or sync.is_legacy_template(content):
        return None
    return {"path": config["path"], "content": content, **sync.section_state(theme, name),
            "template": resolve(store_theme.custom_data)["templates"][config["page"]]}


def synced_files(store_theme):
    """Everything synced with the customizer in this theme (for the customizer and the code editor)."""
    found = {}
    for name, section in synced_sections(store_theme).items():
        found[name] = {"kind": "section", "path": section["path"], "label": sync.SYNCED_FILES[name]["label"],
                       "spec": section["spec"], "values": section["values"], "version": section["version"]}
    for name in sync.SYNCED_TEMPLATES:
        template = synced_template(store_theme, name)
        if template:
            found[name] = {"kind": "template", "path": template["path"], "label": sync.SYNCED_FILES[name]["label"],
                           "page": sync.SYNCED_FILES[name]["page"], "template": template["template"],
                           "version": template["version"]}
    return found


def _publish_template(store_theme, name, source, version, template, code, client, started_at=None):
    sync.EVENTS.publish(store_theme.store_id, {
        "type": "section", "kind": "template", "section": name, "page": sync.SYNCED_FILES[name]["page"],
        "source": source, "client": client or "",
        "version": version, "template": template, "code": code, "at": time.time() * 1000, "started_at": started_at,
    })


def _remember_removed(theme, name, before, after):
    """Sections taken off the page are kept aside, so putting their line back restores their values."""
    gone = {sid: section for sid, section in before["sections"].items() if sid not in after["sections"]}
    if gone:
        removed = sync.removed_sections(theme, name)
        removed.update(gone)
        sync.set_removed_sections(theme, name, removed)


@transaction.atomic
def templates_changed(store_theme, before, client="", base_versions=None, started_at=None, source="customizer"):
    """
    Blocks -> Code: the page's sections were saved (customizer, or templates/<page>.json).
    If their order, list or hidden state changed, the template's section lines are rewritten -
    only those lines. The newest change wins; if Edit code changed the file since, the reply says so.
    Returns {name: {"version", "conflict"}} for the templates whose file changed.
    """
    results = {}
    base_versions = base_versions or {}
    for name, config in sync.SYNCED_TEMPLATES.items():
        page = config["page"]
        after = resolve(store_theme.custom_data)["templates"][page]
        if sync.template_entries(before[page]) == sync.template_entries(after):
            continue
        theme = Theme.objects.select_for_update().get(pk=store_theme.theme_id)
        file = theme.files.filter(file_path=config["path"]).first()
        if file is None or sync.is_legacy_template(file.content):
            continue
        _remember_removed(theme, name, before[page], after)
        try:
            code = sync.write_template(file.content, sync.template_entries(after))
        except sync.SectionCodeError:
            continue  # the file's own lines can't be read: it keeps them until it is fixed in Edit code
        state = sync.section_state(theme, name)
        base = base_versions.get(name)
        conflict = None
        if base is not None and base != state["version"] and state["source"] in ("code", "restore"):
            conflict = (f"The code editor changed the {_label(name)} at {_when(state['updated_at'])}. Your change here was saved "
                        "on top; the code editor's version is kept in its History.")
        version = state["version"]
        if code != file.content:
            version = sync.record_version(theme, name, file.content, source)
            file.content = code
            file.file_size = len(code.encode("utf-8"))
            file.save(update_fields=["content", "file_size", "updated_at"])
        theme.save(update_fields=["theme_data", "updated_at"])
        _publish_template(store_theme, name, source, version, after, code, client, started_at)
        results[name] = {"version": version, "conflict": conflict}
    sync_card_cart_icon(store_theme, before)
    return results


@transaction.atomic
def save_template_code(store_theme, name, content, base_version=None, client="", source="code", started_at=None):
    """
    Code -> Blocks: templates/<page>.liquid was saved in Edit code (or restored). Its section
    lines become the page's sections, in that order: known ids keep their values, a new id
    with a type is a new section, and a section whose line is gone is kept aside (its line
    coming back restores it). Invalid lines or Liquid are refused with their line number.
    """
    config = sync.SYNCED_FILES[name]
    path, page = config["path"], config["page"]
    try:
        tags = sync.parse_template(content, path)
    except sync.SectionCodeError as error:
        raise exceptions.ValidationError({"content": str(error), "line": error.line})

    theme = Theme.objects.select_for_update().get(pk=store_theme.theme_id)
    store_theme.refresh_from_db(fields=["custom_data"])
    current = resolve(store_theme.custom_data)["templates"][page]
    removed = sync.removed_sections(theme, name)

    sections = {}
    for tag in tags:
        sid, kind = tag["id"], tag["type"]
        known = current["sections"].get(sid) or removed.get(sid)
        if known is not None:
            if kind and kind != known["type"]:
                raise exceptions.ValidationError({
                    "content": f"Line {tag['line']}: \"{sid}\" is a {SECTION_SCHEMAS.get(known['type'], {}).get('name', known['type'])} section. "
                               "To add a different one, give it a new id.", "line": tag["line"]})
            section = copy.deepcopy(known)
        elif not kind:
            raise exceptions.ValidationError({
                "content": f"Line {tag['line']}: there is no section \"{sid}\". To add one, give it a type, "
                           f"e.g. {{% section '{sid}', type: 'rich-text' %}}.", "line": tag["line"]})
        elif kind not in SECTION_SCHEMAS or page not in SECTION_SCHEMAS[kind]["pages"]:
            usable = ", ".join(t for t, sc in SECTION_SCHEMAS.items() if page in sc["pages"])
            raise exceptions.ValidationError({
                "content": f"Line {tag['line']}: \"{kind}\" can't be used on this page. Types: {usable}.", "line": tag["line"]})
        else:
            section = {"type": kind, "settings": {}, **({"blocks": []} if "blocks" in SECTION_SCHEMAS[kind] else {})}
        section["hidden"] = tag["hidden"]
        sections[sid] = section

    merged = resolve(store_theme.custom_data)
    merged.pop("sections", None)
    merged["templates"][page] = {"order": [t["id"] for t in tags], "sections": sections}
    try:
        clean = validate_custom_data(merged)
    except exceptions.ValidationError as error:
        raise exceptions.ValidationError({"content": f"{path}: " + " ".join(str(m) for m in _messages(error.detail))})
    if store_theme.custom_data.get("sections"):
        clean["sections"] = store_theme.custom_data["sections"]

    state = sync.section_state(theme, name)
    conflict = None
    if base_version is not None and base_version != state["version"] and state["source"] == "customizer":
        conflict = (f"The customizer changed the {_label(name)} at {_when(state['updated_at'])}. Your code was saved on top; "
                    "the customizer's version is kept in History.")

    after = resolve(clean)["templates"][page]
    file = theme.files.filter(file_path=path).first()
    version = sync.record_version(theme, name, file.content if file else None, source)
    _remember_removed(theme, name, current, after)
    # Sections that are back on the page no longer wait aside
    sync.set_removed_sections(theme, name, {k: v for k, v in sync.removed_sections(theme, name).items() if k not in sections})
    if file is None:
        file = _new_file(theme, path, content)
        file.save()
    else:
        file.content = content
        file.file_size = len(content.encode("utf-8"))
        file.save(update_fields=["content", "file_size", "updated_at"])
    theme.save(update_fields=["theme_data", "updated_at"])

    store_theme.custom_data = clean
    store_theme.save(update_fields=["custom_data", "updated_at"])
    _publish_template(store_theme, name, source, version, after, content, client, started_at)
    return SimpleNamespace(file_path=path, file_size=file.file_size,
                           sync={"section": name, "kind": "template", "version": version, "conflict": conflict, "template": after})


def _messages(detail):
    if isinstance(detail, dict):
        return [m for value in detail.values() for m in _messages(value)]
    if isinstance(detail, (list, tuple)):
        return [m for value in detail for m in _messages(value)]
    return [detail]
