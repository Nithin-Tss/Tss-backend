import copy

from rest_framework import serializers

from .registry import PAGES, SECTIONS, THEME_SETTINGS, DEFAULT_TEMPLATES, MAX_SECTIONS_PER_PAGE, MAX_PAGE_TEMPLATES, _ID, _COLOR, is_page_key, base_page, VALUE_CLEANERS
from .blocks import seed_card_children, _resolved_children, _without_card_extras, MAX_GROUP_CHILDREN, GENERIC_BLOCK_TYPES
from .content_sections import GROUPS
from .theme_layout import THEME_GROUPS
from .typography import FONTS

def _from_legacy_int(spec, value):
    """A select that used to be a number: the old default (int_legacy) meant "follow the theme"."""
    if spec.get("int_legacy") is not None and isinstance(value, int) and not isinstance(value, bool):
        return "" if value == spec["int_legacy"] else str(value)
    return value


def _clean_value(spec, value, where):
    kind = spec["type"]
    value = _from_legacy_int(spec, value)

    if kind in VALUE_CLEANERS:
        return VALUE_CLEANERS[kind](spec, value, where)

    if kind == "checkbox":
        if not isinstance(value, bool):
            raise serializers.ValidationError(f"{where} must be true or false.")
        return value

    if kind == "range":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise serializers.ValidationError(f"{where} must be a number.")
        if not spec["min"] <= value <= spec["max"]:
            raise serializers.ValidationError(f"{where} must be between {spec['min']} and {spec['max']}.")
        return int(value)

    if not isinstance(value, str):
        raise serializers.ValidationError(f"{where} must be text.")

    value = value.strip()

    if kind == "select" and value not in spec["options"]:
        raise serializers.ValidationError(f"{where} must be one of: {', '.join(spec['options'])}.")
    if kind == "color" and not _COLOR.match(value):
        raise serializers.ValidationError(f"{where} must be a color like #1A2B3C.")
    if kind == "image" and value and not value.startswith(("/", "https://", "http://")):
        raise serializers.ValidationError(f"{where} must start with /, http:// or https://.")
    # Links may also be an email, a phone number or a section on the page
    if kind == "url" and value and not value.startswith(("/", "https://", "http://", "mailto:", "tel:", "#")):
        raise serializers.ValidationError(f"{where} must be a page (/...), a web address, mailto:, tel: or #section.")
    if len(value) > spec.get("max", 2000):
        raise serializers.ValidationError(f"{where} is too long.")

    return value


def _clean_settings(schema, raw, where):
    if not isinstance(raw, dict):
        raise serializers.ValidationError(f"{where} must be an object.")

    unknown = set(raw) - set(schema)
    if unknown:
        raise serializers.ValidationError(f"{where} has unknown settings: {', '.join(sorted(unknown))}.")

    return {key: _clean_value(schema[key], value, f"{where}.{key}") for key, value in raw.items()}


def _clean_section(page, section_id, raw):
    where = f"templates.{page}.sections.{section_id}"

    if not isinstance(raw, dict) or raw.get("type") not in SECTIONS:
        raise serializers.ValidationError(f"{where}.type must be one of: {', '.join(SECTIONS)}.")

    schema = SECTIONS[raw["type"]]

    if base_page(page) not in schema["pages"]:
        raise serializers.ValidationError(f"{where}: {schema['name']} can't be used on the {page} page.")

    # Hidden sections stay saved but aren't shown on the store
    hidden = raw.get("hidden", False)
    if not isinstance(hidden, bool):
        raise serializers.ValidationError(f"{where}.hidden must be true or false.")

    raw_settings = raw.get("settings", {})
    legacy_heart = None
    if isinstance(raw_settings, dict) and "show_wishlist" in raw_settings and "wishlist_heart" in schema.get("blocks", {}) \
            and raw["type"] != "main-product":
        # The old "Show wishlist heart" checkbox: true is a Wishlist heart block, false takes it away
        raw_settings = {k: v for k, v in raw_settings.items() if k != "show_wishlist"}
        legacy_heart = raw["settings"]["show_wishlist"]

    section = {
        "type": raw["type"],
        "hidden": hidden,
        "settings": _clean_settings(schema["settings"], raw_settings, f"{where}.settings"),
    }

    if "blocks" in schema:
        blocks = raw.get("blocks", [])
        if not isinstance(blocks, list) or len(blocks) > schema["max_blocks"]:
            raise serializers.ValidationError(f"{where}.blocks must be a list of at most {schema['max_blocks']}.")

        section["blocks"] = []
        for i, block in enumerate(blocks):
            if not isinstance(block, dict) or block.get("type") not in schema["blocks"]:
                raise serializers.ValidationError(f"{where}.blocks[{i}].type is not valid.")
            block_hidden = block.get("hidden", False)
            if not isinstance(block_hidden, bool):
                raise serializers.ValidationError(f"{where}.blocks[{i}].hidden must be true or false.")
            block_schema = schema["blocks"][block["type"]]
            cleaned = {
                "type": block["type"],
                "hidden": block_hidden and schema["blocks"][block["type"]].get("child_blocks") is None,
                "settings": _clean_settings(
                    block_schema["settings"], block.get("settings", {}), f"{where}.blocks[{i}].settings"
                ),
            }
            if block_schema.get("nests"):
                raw_children = block.get("children")
                if block_schema.get("child_blocks") is not None and raw_children is None:
                    # A product card added without children starts as the section's current card
                    raw_children = seed_card_children(section["settings"], blocks)
                cleaned["children"] = _clean_children(
                    schema, raw_children, f"{where}.blocks[{i}].children", block_schema
                )
            section["blocks"].append(cleaned)

        if legacy_heart is True and not any(b["type"] == "wishlist_heart" for b in section["blocks"]):
            section["blocks"].append({"type": "wishlist_heart", "hidden": False, "settings": {}})
        elif legacy_heart is False:
            section["blocks"] = [b for b in section["blocks"] if b["type"] != "wishlist_heart"]

        # The product card holds the cart icon and wishlist heart itself: the section's own ones go
        section["blocks"] = _without_card_extras(section["blocks"])

        # Some block types have their own limit (e.g. at most 8 slides)
        for type_, limit in schema.get("type_limits", {}).items():
            if sum(1 for b in section["blocks"] if b["type"] == type_) > limit:
                name = schema["blocks"][type_]["name"].lower()
                raise serializers.ValidationError(f"{where} can have at most {limit} {name}s.")

    return section



def _clean_children(schema, raw, where, block_schema=None):
    """A group's child blocks: generic blocks only (no nested groups), at most MAX_GROUP_CHILDREN.
    A block with its own "child_blocks" (the product card) accepts exactly those types instead."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_GROUP_CHILDREN:
        raise serializers.ValidationError(f"{where} must be a list of at most {MAX_GROUP_CHILDREN} blocks.")
    own = (block_schema or {}).get("child_blocks")
    if own is not None:
        out = []
        for i, child in enumerate(raw):
            if not isinstance(child, dict) or child.get("type") not in own:
                raise serializers.ValidationError(f"{where}[{i}].type is not valid inside {block_schema['name']}.")
            hidden = child.get("hidden", False)
            if not isinstance(hidden, bool):
                raise serializers.ValidationError(f"{where}[{i}].hidden must be true or false.")
            out.append({
                "type": child["type"],
                "hidden": hidden,
                "settings": _clean_settings(own[child["type"]]["settings"], child.get("settings", {}), f"{where}[{i}].settings"),
            })
        return out
    out = []
    for i, child in enumerate(raw):
        if not isinstance(child, dict) or child.get("type") not in schema["blocks"] or schema["blocks"][child["type"]].get("nests") \
                or child["type"] not in GENERIC_BLOCK_TYPES:
            raise serializers.ValidationError(f"{where}[{i}].type is not valid inside a group.")
        hidden = child.get("hidden", False)
        if not isinstance(hidden, bool):
            raise serializers.ValidationError(f"{where}[{i}].hidden must be true or false.")
        out.append({
            "type": child["type"],
            "hidden": hidden,
            "settings": _clean_settings(schema["blocks"][child["type"]]["settings"], child.get("settings", {}), f"{where}[{i}].settings"),
        })
    return out


def _with_default_children(schema, raw):
    return [
        {
            "type": c["type"],
            "hidden": bool(c.get("hidden", False)),
            "settings": _with_defaults(schema["blocks"][c["type"]]["settings"], c.get("settings", {})),
        }
        for c in (raw if isinstance(raw, list) else [])
        if isinstance(c, dict) and c.get("type") in GENERIC_BLOCK_TYPES and not schema["blocks"].get(c["type"], {}).get("nests")
    ][:MAX_GROUP_CHILDREN]


# Section types that were removed; saved data may still hold them, and they are skipped quietly
RETIRED_SECTION_TYPES = {"quiz"}


def _drop_retired(order, sections):
    """order and sections without the sections whose type was removed (anything else is left for validation)."""
    gone = {sid for sid, sec in sections.items() if isinstance(sec, dict) and sec.get("type") in RETIRED_SECTION_TYPES}
    if not gone:
        return order, sections
    return [sid for sid in order if sid not in gone], {sid: sec for sid, sec in sections.items() if sid not in gone}


def validate_custom_data(data):
    """Validate a full custom_data document from the API. Returns a clean copy."""
    if not isinstance(data, dict):
        raise serializers.ValidationError("Expected an object.")

    clean = {
        "settings": _clean_settings(THEME_SETTINGS, data.get("settings", {}), "settings"),
        "templates": {},
    }
    templates = data.get("templates", {})

    if not isinstance(templates, dict) or not all(is_page_key(key) for key in templates):
        raise serializers.ValidationError(f"templates may only contain: {', '.join(PAGES)}, and page.<name> templates.")
    if sum(1 for key in templates if key not in PAGES) > MAX_PAGE_TEMPLATES:
        raise serializers.ValidationError(f"A theme can have at most {MAX_PAGE_TEMPLATES} page templates.")

    for page, raw in templates.items():
        if not isinstance(raw, dict):
            raise serializers.ValidationError(f"templates.{page} must be an object.")

        order = raw.get("order", [])
        sections = raw.get("sections", {})

        if not isinstance(order, list) or not isinstance(sections, dict):
            raise serializers.ValidationError(f"templates.{page} needs an order list and a sections object.")
        order, sections = _drop_retired(order, sections)
        if len(sections) > MAX_SECTIONS_PER_PAGE:
            raise serializers.ValidationError(f"templates.{page} has too many sections.")
        if sorted(order) != sorted(sections):
            raise serializers.ValidationError(f"templates.{page}.order must list every section exactly once.")

        cleaned = {}
        for section_id, section in sections.items():
            if not _ID.match(section_id):
                raise serializers.ValidationError(f"templates.{page}: section id '{section_id}' is not valid.")
            cleaned[section_id] = _clean_section(page, section_id, section)

        for type_, schema in SECTIONS.items():
            if schema.get("required") and base_page(page) in schema["pages"] and not any(
                s["type"] == type_ and not s["hidden"] for s in cleaned.values()
            ):
                raise serializers.ValidationError(f"templates.{page} must include a {schema['name']} section.")

        clean["templates"][page] = {"order": order, "sections": cleaned}

    # Synced sections (the footer) keep their values here; they are checked against the
    # section's own {% schema %} when saved (services.save_section_values), not here
    if isinstance(data.get("sections"), dict):
        clean["sections"] = data["sections"]

    return clean


def _coerce(spec, value):
    """A saved value that no longer fits its option (range or choices changed) falls back safely."""
    if spec["type"] in ("range", "number"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return copy.deepcopy(spec["default"])
        return max(spec["min"], min(spec["max"], int(value)))
    value = _from_legacy_int(spec, value)
    if spec["type"] == "select" and value not in spec["options"]:
        return copy.deepcopy(spec["default"])
    return value


def _with_defaults(schema, values):
    return {
        key: _coerce(spec, values[key]) if key in values else copy.deepcopy(spec["default"])
        for key, spec in schema.items()
    }


def default_template(page):
    """The sections a new template of `page` starts with (page.contact -> the Page template's)."""
    return copy.deepcopy(DEFAULT_TEMPLATES[base_page(page)])


def resolve(custom_data):
    """custom_data merged over the defaults: what the renderer uses."""
    custom_data = custom_data or {}
    resolved_settings = _with_defaults(THEME_SETTINGS, custom_data.get("settings", {}))
    templates = copy.deepcopy(DEFAULT_TEMPLATES)
    templates.update(copy.deepcopy(custom_data.get("templates", {})))

    custom_templates = custom_data.get("templates") if isinstance(custom_data.get("templates"), dict) else {}

    for page_name, page in templates.items():
        # Sections whose type no longer exists are dropped (as block types are below)
        page["sections"] = {k: v for k, v in page["sections"].items() if v.get("type") in SECTIONS}
        if isinstance(page.get("order"), list):
            page["order"] = [k for k in page["order"] if k in page["sections"]]
        custom_page_sections = (
            custom_templates.get(page_name, {}).get("sections", {})
            if isinstance(custom_templates.get(page_name), dict) and isinstance(custom_templates[page_name].get("sections"), dict)
            else {}
        )
        # Sections whose type no longer exists (e.g. the removed "quiz") are skipped
        page["sections"] = {
            sid: sec for sid, sec in page.get("sections", {}).items()
            if isinstance(sec, dict) and sec.get("type") in SECTIONS
        }
        if isinstance(page.get("order"), list):
            page["order"] = [sid for sid in page["order"] if sid in page["sections"]]
        for section_id, section in page["sections"].items():
            schema = SECTIONS.get(section.get("type"))
            if not schema:
                section["hidden"] = bool(section.get("hidden", False))
                section["settings"] = section.get("settings") or {}
                section["blocks"] = section.get("blocks") or []
                continue
            section["hidden"] = bool(section.get("hidden", False))
            raw_sec_settings = section.get("settings") or {}
            heart_saved = raw_sec_settings.get("show_wishlist") is True
            section["settings"] = _with_defaults(schema["settings"], raw_sec_settings)

            if section["type"] == "main-product":
                saved_sec_settings = (
                    custom_page_sections.get(section_id, {}).get("settings", {})
                    if isinstance(custom_page_sections.get(section_id), dict) and isinstance(custom_page_sections[section_id].get("settings"), dict)
                    else {}
                )
                theme_disable = resolved_settings.get("disable_out_of_stock_add_to_cart", True)
                if "disable_out_of_stock" in saved_sec_settings:
                    section["settings"]["disable_out_of_stock"] = bool(saved_sec_settings["disable_out_of_stock"])
                else:
                    section["settings"]["disable_out_of_stock"] = theme_disable

                theme_sold_out = resolved_settings.get("sold_out_button_label") or "Sold out"
                saved_label = saved_sec_settings.get("sold_out_label")
                if saved_label and saved_label != "Sold out":
                    section["settings"]["sold_out_label"] = saved_label
                else:
                    section["settings"]["sold_out_label"] = theme_sold_out
            if "blocks" in schema:
                section["blocks"] = [
                    {
                        "type": b["type"],
                        "hidden": bool(b.get("hidden", False)) and schema["blocks"][b["type"]].get("child_blocks") is None,
                        "settings": _with_defaults(schema["blocks"][b["type"]]["settings"], b.get("settings", {})),
                        **({"children": _resolved_children(schema["blocks"][b["type"]], schema, b, section)}
                           if schema["blocks"][b["type"]].get("nests") else {}),
                    }
                    for b in section.get("blocks", [])
                    if b.get("type") in schema["blocks"]  # block types that no longer exist are dropped
                ]
                # A card section saved with the old "Show wishlist heart" on has the heart as a block now
                if heart_saved and section["type"] != "main-product" and "wishlist_heart" in schema["blocks"] \
                        and not any(b["type"] == "wishlist_heart" for b in section["blocks"]):
                    section["blocks"].append({"type": "wishlist_heart", "hidden": False,
                                              "settings": _with_defaults(schema["blocks"]["wishlist_heart"]["settings"], {})})
                # Blocks the section always has, e.g. "Product information" on layouts saved before it existed
                # (the product card goes last, so the places of the section's own blocks don't change)
                for type_ in reversed(schema.get("required_blocks", [])):
                    if not any(b["type"] == type_ for b in section["blocks"]):
                        at = len(section["blocks"]) if schema["blocks"][type_].get("child_blocks") is not None else 0
                        section["blocks"].insert(at, {
                            "type": type_,
                            "hidden": False,
                            "settings": _with_defaults(schema["blocks"][type_]["settings"], {}),
                            # the product card: its parts start as the card the section shows now (its cart icon
                            # and heart blocks move inside it)
                            **({"children": _resolved_children(schema["blocks"][type_], schema, {}, section)}
                               if schema["blocks"][type_].get("nests") else {}),
                        })
                section["blocks"] = _without_card_extras(section["blocks"])

    return {
        "settings": resolved_settings,
        "templates": templates,
        # Synced sections' values (see section_sync), passed through as saved
        **({"sections": copy.deepcopy(custom_data["sections"])} if isinstance(custom_data.get("sections"), dict) else {}),
    }


def public_schema():
    """Schemas for the admin customizer UI."""
    return {
        "settings": THEME_SETTINGS,
        "sections": SECTIONS,
        "pages": list(PAGES),
        "groups": GROUPS,
        "theme_groups": THEME_GROUPS,
        "fonts": [{"key": k, "label": label, "stack": stack, "google": family} for k, label, stack, family, _ in FONTS],
    }

