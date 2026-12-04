"""
Alternate page templates (page.contact, ...).

A page template is templates/page.<name>.liquid (the markup) plus its sections in
custom_data["templates"]["page.<name>"] (shown as templates/page.<name>.json). Each store page
picks one (StorePage.template; empty = the base Page template).
"""
import copy

from django.db import transaction
from django.utils.text import slugify
from rest_framework import exceptions

from ..models import StorePage
from ..schemas import MAX_PAGE_TEMPLATES, PAGE_TEMPLATE, STARTER_PAGE_TEMPLATES, default_template, resolve
from .storage import _new_file, page_template_keys, starter_files

DEFAULT_PAGE_LIQUID = (
    "{%- comment -%}\n"
    "  Page template. `sections` is the HTML of this template's sections;\n"
    "  `page` is the page being shown. Add your own Liquid around {{ sections }}.\n"
    "{%- endcomment -%}\n"
    "{{ sections }}\n"
)
PAGE_TEMPLATES_REVISION = 1


def _ensure_page_file(theme, key, content=DEFAULT_PAGE_LIQUID):
    path = f"templates/{key}.liquid"
    if not theme.files.filter(file_path=path).exists():
        _new_file(theme, path, content).save()


def _ensure_page_data(store_theme, key, template=None):
    """The template's sections in custom_data (the Page template's defaults when none are given)."""
    templates = dict(store_theme.custom_data.get("templates") or {})
    if key in templates:
        return
    templates[key] = template if template is not None else default_template(key)
    store_theme.custom_data = {**store_theme.custom_data, "templates": templates}
    store_theme.save(update_fields=["custom_data", "updated_at"])


def _forget_page_template(store_theme, key):
    """Its file is gone: drop its sections and send its pages back to the base Page template."""
    templates = dict(store_theme.custom_data.get("templates") or {})
    if key in templates:
        templates.pop(key)
        store_theme.custom_data = {**store_theme.custom_data, "templates": templates}
        store_theme.save(update_fields=["custom_data", "updated_at"])
    StorePage.objects.filter(store_id=store_theme.store_id, template=key).update(template="")


def template_label(key):
    return "Page" if key == "page" else key.split(".", 1)[1].replace("-", " ").capitalize()


def page_templates(store_theme):
    """[{key, label, path, liquid_path}] for the base Page template and every alternate one."""
    keys = ["page", *page_template_keys(store_theme.custom_data)]
    return [
        {"key": key, "label": template_label(key), "path": f"templates/{key}.json", "liquid_path": f"templates/{key}.liquid"}
        for key in keys
    ]


def _make_page_template(store_theme, key, header=""):
    """templates/<key>.liquid (the base Page's Liquid, under `header`) and the base Page's sections."""
    theme = store_theme.theme
    base = theme.files.filter(file_path="templates/page.liquid").values_list("content", flat=True).first()
    with transaction.atomic():
        _ensure_page_file(theme, key, header + (base if base is not None else DEFAULT_PAGE_LIQUID))
        _ensure_page_data(store_theme, key, copy.deepcopy(resolve(store_theme.custom_data)["templates"]["page"]))
    return key


def _template_exists(store_theme, key):
    return key in page_template_keys(store_theme.custom_data) or         store_theme.theme.files.filter(file_path=f"templates/{key}.liquid").exists()


def create_page_template(store_theme, name):
    """A new page template that starts as a copy of the base Page template (its Liquid and sections)."""
    slug = slugify(name or "")[:30].strip("-")
    if not slug or not PAGE_TEMPLATE.match(f"page.{slug}"):
        raise exceptions.ValidationError({"name": "Give the template a name (letters and numbers)."})
    key = f"page.{slug}"
    if _template_exists(store_theme, key):
        raise exceptions.ValidationError({"name": "A page template with that name already exists."})
    if len(page_template_keys(store_theme.custom_data)) >= MAX_PAGE_TEMPLATES:
        raise exceptions.ValidationError({"name": f"A theme can have at most {MAX_PAGE_TEMPLATES} page templates."})
    return _make_page_template(store_theme, key)


def create_template_for_page(store_theme, page):
    """
    A template of its own for a new store page: templates/page.<handle>.liquid (and .json) appear in
    the code editor and the customizer's page list. Returns its key, or "" when the theme is at its limit.
    """
    if len(page_template_keys(store_theme.custom_data)) >= MAX_PAGE_TEMPLATES:
        return ""
    base = slugify(page.handle or page.title or "")[:26].strip("-") or "page"
    slug, n = base, 2
    while not PAGE_TEMPLATE.match(f"page.{slug}") or _template_exists(store_theme, f"page.{slug}"):
        slug, n = f"{base}-{n}", n + 1
    key = f"page.{slug}"
    title = (page.title or "").replace("-%}", "").replace("{%", "").replace("%}", "")
    header = "\n".join([
        "{%- comment -%}",
        f"  Template of the page \"{title}\" (/pages/{page.handle}). Edit the Liquid below, or its sections",
        f"  in templates/{key}.json or the theme editor.",
        "{%- endcomment -%}",
        "",
    ])
    return _make_page_template(store_theme, key, header)


def _add_page_templates(store_theme):
    """
    The starter's page templates (About, Contact, FAQ, Policy) for themes that don't have them yet.
    Runs once per theme: a template the store deletes later is not brought back.
    """
    from ..models import Theme, ThemeFile

    theme = store_theme.theme
    if (theme.theme_data or {}).get("page_templates", 0) >= PAGE_TEMPLATES_REVISION:
        return
    with transaction.atomic():
        locked = Theme.objects.select_for_update().get(pk=theme.pk)
        data = locked.theme_data or {}
        if data.get("page_templates", 0) < PAGE_TEMPLATES_REVISION:
            starter = starter_files()
            have = set(locked.files.values_list("file_path", flat=True))
            ThemeFile.objects.bulk_create([
                _new_file(locked, f"templates/{key}.liquid", starter[f"templates/{key}.liquid"])
                for key in STARTER_PAGE_TEMPLATES
                if f"templates/{key}.liquid" not in have and f"templates/{key}.liquid" in starter
            ])
            for key, template in STARTER_PAGE_TEMPLATES.items():
                _ensure_page_data(store_theme, key, copy.deepcopy(template))
            locked.theme_data = {**data, "page_templates": PAGE_TEMPLATES_REVISION}
            locked.save(update_fields=["theme_data", "updated_at"])
    theme.theme_data = locked.theme_data
