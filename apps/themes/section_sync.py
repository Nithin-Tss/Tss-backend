"""
Two-way sync between a section's Liquid code and its saved values.

A synced section is one Liquid file with a {% schema %} block (settings and
blocks, Shopify style). Its values live in ONE place per store:

    StoreTheme.custom_data["sections"][name] = {"settings": {...}, "blocks": [...]}

and the Liquid reads only section.settings and block.settings.

    Code -> Blocks   saving the file in Edit code re-reads its schema: new settings
                     and blocks appear in the customizer, removed ones go, and ids
                     that stay keep their saved values. Invalid Liquid or schema JSON
                     is refused with its line number; the previous version keeps working.
    Blocks -> Code   saving values from the customizer writes them back into the
                     schema ("default" of each setting, and "default.blocks" for the
                     blocks and their order), touching only those lines.

Every change bumps the section's version, keeps the last HISTORY_LIMIT versions
of the file (Restore), and is pushed to open editors as an event (EVENTS).

Reusable: a section takes part when it is listed in SYNCED_SECTIONS (the
header and the footer for now). Everything else - saving, history, events,
timings, the customizer panel and the code editor - follows that list.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import deque

import redis
from liquid import Environment
from liquid.exceptions import LiquidError
from markupsafe import Markup, escape

logger = logging.getLogger(__name__)

# Each synced section:
#   path       its Liquid file
#   label      its name in the customizer
#   snippet    the layout's {% render '<snippet>' %} it takes the place of
#   originals  SHA-256 of every starter version of that snippet (each with LF and with CRLF line
#              endings): a theme whose snippet still matches one gets the section; a store that
#              edited its snippet keeps its own. Bump ORIGINALS_REVISION when adding hashes, so
#              themes checked before are checked again
#   wrapper    True: the editor wraps it in a <div> to select it in the preview. False: its root
#              element carries {{ section.attrs }} instead (a <div> around a sticky header would
#              stop it sticking)
#   context    extra data its Liquid uses besides shop and settings ("collections")
#   position   where it shows in the customizer's sections list
SYNCED_SECTIONS = {
    "header": {
        "path": "sections/header.liquid", "label": "Header", "snippet": "header",
        "originals": {
            # updated starter whose mobile logo cannot be squeezed by the hamburger / search / cart next to it
            "2e07ff84318dd55788829efc518ee4a3ec1974fb0cefa992ccc358407c09f4d6",  # LF
            "03cc4dac606774c1d1e86b0dd1ecf962687d109f63e08c72b93dfaa4071649b4",  # CRLF
            # updated starter whose mega menu panel is as wide as the header (columns line up with the logo)
            "6db58b4c80ee6565b043b9382523609055289d16f9321e04f9e5a283ceac1a85",  # LF
            "ba8bb48c098eec35e7b2b21397dfbd8d63ada6784e356fffb0398313b8649d8c",  # CRLF
            # updated starter with the ShopNow-style navigation (full-width panels, More, mobile drawer)
            "d8989f6198f2593c81303fd80a9b64eecbd0c91cda3fd05fe5297f2c2c0205d3",  # LF
            "fb57134df11b1de0f109858ee9209016634cf327f01ec87e3df2fe783225d2bb",  # CRLF
            # updated starter with the mega menu look settings and the column "Shop All" link
            "8cfe7c6a3f81bc906f7d9c6c75be2113e9d109e041ce033605dcce93ad0042a7",  # LF
            "6842a0fcc327395aa20f37fc0980fdb1e2f0f0a5075e3a7aeeda3b5348b2010b",  # CRLF
            # updated starter with mega menu promo banner positioning fixes
            "8481aa5f4caa9a1613845c03495d2da44ecf84e6d40d3182a30ab7ee7b36b13f",  # LF
            "b032320da08033cfe341492498a1848dc5d8d29bbacb03b58b1ca3974f074995",  # CRLF
            # updated starter with mega menu condition & hover/click fixes
            "d7cf4a94d59561bd67070a5f281e22375017d74703d7c195a035de70f9363fca",  # LF
            "8665d55aa1def0d046228040b50826591f9870e23156942f9d2486f4d0bf5af2",  # CRLF
            # updated starter with mega menu responsive & mobile accordion
            "8864eca8c15e3358f2bd0ab1efeb86f6f0878f2af1c785221975255ef0384dab",  # LF
            "8cf0d761ee1170124c1fe68071d15590e66fd528bf078bde13bb125d3d95128d",  # CRLF
            # updated starter with mega menu & dropdowns
            "a3d2b6890203e6eb770de24bf32921dce277e102a2e58401082953b6c682bb30",  # LF
            "353583eae94c78d34e7091824d79860b1f203b9b5e827efaef8763b527b7b667",  # CRLF
            # previous starter (a590775)
            "87b238125f2423a74a44f72907f6c497819e57a91cf2c93aa1d55a96a652e53d",  # LF
            "7abacf47fa6285eae383b52aae6d89225e54e00be5f583da939ec1b7d359df37",  # CRLF
            # first starter, before the header followed Theme settings (2df94aa)
            "6e36e4b3429052522d9242b9f5cbb83c98ae509b028f38bc0381169ff4c9dec1",  # LF
            "6728b0814ac2020a9800f3ee8d48a900b48fb68c6c4dff4cbbabea80c397604a",  # CRLF
        },
        "wrapper": False, "context": ("collections",), "position": "top",
    },
    "footer": {
        "path": "sections/footer.liquid", "label": "Footer", "snippet": "footer",
        "originals": {
            # previous starter, before the footer blocks (menu columns, social icons, accordion)
            "aed60ddb600d8c22f5c29b97a8898a9abcaa3dccc1114878e288acaa9d11a0da",  # LF
            "fe2823e8cfb36ada85b3091d01914fe232bab461e6d7918df2bc78deb9c57802",  # CRLF
            # starter before the footer style, utility and mobile settings
            "2c9bc12df53d8dbeba97ced10cbee17a107be0ca18dd58822bb09cc6cc6825bc",  # LF
            "8fc8359490e9824b2d4c442e6793f72113569e865840dd0ca11653cbf419024e",  # CRLF
            # updated starter with image upload field in text and links blocks
            "f37dffa266ec5f3a173bf9eec4b7a87547bd9389118ffa9597aeeacf4d32ff3d",  # LF
            "eeca0f463889779efd6e6417edb464edccc3f6b4d4de769e647e8ff68ab920db",  # CRLF
            # updated starter with image upload field in text block
            "b22f6d3725a01d9d0e0fb229936a95a4f456613aec36223f929788559a77c4e8",  # LF
            "9ddfdfc0d6f973540533157d57d1441dee69d6cd9ad0a781ad6c9a28884f2109",  # CRLF
            # updated starter footer logo inside text block
            "2cf6e868a81bd9a8b9fc552fd4cf0b5dcb82eb0c7e7cc1f2830963ccb0452a3e",  # LF
            "c248612c2a55133a064e6dae7d5ad77bc02ec9cf37cfadb7024408eaf199293a",  # CRLF
            # previous starter (a590775)
            "dfef84bf0c7a8ad1f4be1895742e3df4b586303f40cdec1f6f667ee3ee34d426",  # LF
            "6ae26729a6ebc257f8ceeef600fdaad077c1458664a1f5b15039931491237e5a",  # CRLF
            # first starter (2df94aa)
            "46998966bcd74dab088da530528ad25f6fac556a3cd7d2224bcdb728e6bf3573",  # LF
            "692f9ef663eec69e8af4b5add5f078b301a653313b91e8c9aec82aa75f748773",  # CRLF
        },
        "wrapper": True, "context": (), "position": "bottom",
    },
}
# Synced page templates: the file lists the page's sections, one {% section %} line each, in
# order; the customizer's sections list (StoreTheme.custom_data["templates"][page]) follows it,
# and the other way round. Values stay in custom_data, under the section's stable id.
#   originals  SHA-256 of the starter's own versions of the file ({{ sections }}, LF and CRLF):
#              an untouched one is turned into section lines once; an edited one keeps working as it is
SYNCED_TEMPLATES = {
    "index": {
        "path": "templates/index.liquid", "label": "Home page", "page": "index",
        "originals": {
            "743f9ab8384353a8018ae18a1f9309db1b0a60c88b1b87f6337b5282910cf7f6",  # LF (2df94aa)
            "c0a55f7817875cd0ca2ef0fdf2aed147f6d75eea3ad9fe285a360cb7b66a39ec",  # CRLF
        },
    },
}

# Everything that syncs with the customizer, by name: one system for history, events, timings
SYNCED_FILES = {
    **{name: {**config, "kind": "section"} for name, config in SYNCED_SECTIONS.items()},
    **{name: {**config, "kind": "template"} for name, config in SYNCED_TEMPLATES.items()},
}
PATH_TO_SECTION = {spec["path"]: name for name, spec in SYNCED_FILES.items()}

# Revision 6: show the guest wishlist item count beside existing header hearts
# Revision 13: untouched headers get the mega menu look settings and the column "Shop All" link
# Revision 14: untouched headers get the ShopNow-style navigation (the snippet it replaces changed too)
# Revision 15: untouched headers get the mega menu panel that is as wide as the header
# Revision 16: untouched footers get the block footer (menu columns, social icons, bottom strip, mobile accordion)
# Revision 17: untouched headers get the mobile logo fix (flex-shrink, a width cap, object-fit: contain)
ORIGINALS_REVISION = 17


def is_original_snippet(name, content):
    """True when `content` is one of the starter's own versions of the file it replaces (never edited)."""
    originals = SYNCED_FILES[name]["originals"]
    for text in (content, content.replace("\r\n", "\n")):
        if hashlib.sha256(text.encode("utf-8")).hexdigest() in originals:
            return True
    return False

# What the customizer and the code editor time ("change made -> preview updated"), per section
TIMING_STEPS = ("sidebar -> preview", "code save -> preview", "sidebar -> code", "code save -> blocks")
TIMING_KINDS = {f"{name}: {step}" for name in SYNCED_FILES for step in TIMING_STEPS}

HISTORY_LIMIT = 20
# Quick edits from the customizer (typing) update the last saved version instead of adding new ones
COALESCE_SECONDS = 30
MAX_BLOCKS = 16
MAX_TEXT = 5000

_SCHEMA = re.compile(r"{%-?\s*schema\s*-?%}(.*?){%-?\s*endschema\s*-?%}", re.S)
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_SAFE_URL = re.compile(r"^(https?://|mailto:|tel:|/(?!/)|#)", re.I)


class SectionCodeError(Exception):
    """Invalid Liquid or schema: the message names the problem, `line` where it is."""

    def __init__(self, message, line=None):
        super().__init__(message)
        self.message = message
        self.line = line

    def __str__(self):
        return f"Line {self.line}: {self.message}" if self.line else self.message


def line_of(text, index):
    return text.count("\n", 0, max(0, index)) + 1


# ======================================================================= parse and validate

def split(content):
    """(markup without the schema block, schema JSON text, offset of that JSON in content)."""
    match = _SCHEMA.search(content)
    if not match:
        return content, None, None
    # Keep the line numbers of the markup after the schema: blank lines in its place
    blank = "\n" * content.count("\n", match.start(), match.end())
    return content[: match.start()] + blank + content[match.end():], match.group(1), match.start(1)


SETTING_TYPES = {"text", "textarea", "richtext", "url", "image", "image_picker", "checkbox", "select", "radio", "color", "range", "number", "menu", "social", "menu_ref"}
UI_ONLY_TYPES = {"header", "paragraph"}


def _check_settings(settings, where, content, start):
    if not isinstance(settings, list):
        raise SectionCodeError(f'{where} "settings" must be a list.', line_of(content, start))
    seen = set()
    for i, s in enumerate(settings):
        if not isinstance(s, dict):
            raise SectionCodeError(f"{where} setting {i + 1} must be an object.", line_of(content, start))
        kind = s.get("type")
        if kind in UI_ONLY_TYPES:
            continue
        sid = s.get("id")
        line = _line_of_id(content, start, sid)
        if kind not in SETTING_TYPES:
            raise SectionCodeError(f'{where} setting "{sid}": unknown type "{kind}". Use one of: {", ".join(sorted(SETTING_TYPES))}.', line)
        if not isinstance(sid, str) or not _ID.match(sid):
            raise SectionCodeError(f"{where} setting {i + 1}: \"id\" must be lower-case letters, numbers and _.", line)
        if sid in seen:
            raise SectionCodeError(f'{where}: the id "{sid}" is used twice.', line)
        seen.add(sid)
        if kind in ("select", "radio"):
            options = s.get("options")
            if not isinstance(options, list) or not options or not all(isinstance(o, dict) and "value" in o for o in options):
                raise SectionCodeError(f'{where} setting "{sid}": "options" must be a list of {{"value", "label"}}.', line)
        if kind == "range" and not all(isinstance(s.get(k), (int, float)) for k in ("min", "max")):
            raise SectionCodeError(f'{where} setting "{sid}": a range needs "min" and "max".', line)


def _line_of_id(content, start, sid):
    if isinstance(sid, str):
        found = content.find(f'"{sid}"', start)
        if found >= 0:
            return line_of(content, found)
    return line_of(content, start)


def parse(content, path="section"):
    """The section's schema (dict). Raises SectionCodeError for invalid Liquid or schema."""
    markup, schema_text, start = split(content)
    if schema_text is None:
        raise SectionCodeError(f"{path} needs a {{% schema %}} ... {{% endschema %}} block with its settings.", None)
    try:
        schema = json.loads(schema_text)
    except json.JSONDecodeError as error:
        raise SectionCodeError(f"The schema is not valid JSON: {error.msg} (column {error.colno}).",
                               line_of(content, start) + error.lineno - 1)
    if not isinstance(schema, dict):
        raise SectionCodeError("The schema must be a JSON object.", line_of(content, start))

    _check_settings(schema.get("settings", []), "Section", content, start)
    blocks = schema.get("blocks", [])
    if not isinstance(blocks, list):
        raise SectionCodeError('The schema\'s "blocks" must be a list.', line_of(content, start))
    types = set()
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get("type"), str) or not _ID.match(block["type"]):
            raise SectionCodeError('Every block needs a "type" of lower-case letters, numbers and _.', line_of(content, start))
        if block["type"] in types:
            raise SectionCodeError(f'The block type "{block["type"]}" is defined twice.', _line_of_id(content, start, block["type"]))
        types.add(block["type"])
        _check_settings(block.get("settings", []), f'Block "{block["type"]}"', content, start)
    max_blocks = schema.get("max_blocks", MAX_BLOCKS)
    if not isinstance(max_blocks, int) or not 0 <= max_blocks <= 50:
        raise SectionCodeError('"max_blocks" must be a whole number from 0 to 50.', line_of(content, start))

    # The Liquid itself must compile (custom filters are only looked up when rendering)
    try:
        Environment().from_string(markup)
    except LiquidError as error:
        token = getattr(error, "token", None)
        line = line_of(markup, token.start_index) if token is not None and token.start_index is not None else None
        raise SectionCodeError(f"Liquid error: {getattr(error, 'message', None) or error}", line)
    return schema


# ======================================================================= the header's Wishlist icon block, added to an existing header

# What a header needs to offer the "Wishlist icon" block: the block type in its schema and one loop that
# renders it. The loop only calls the wishlist snippet: nothing about the wishlist lives in the header.
WISHLIST_BLOCK_SCHEMA = """{
      "type": "wishlist",
      "name": "Wishlist icon",
      "settings": [
        {"type": "text", "id": "label", "label": "Label (for screen readers)", "default": "Wishlist"},
        {"type": "checkbox", "id": "show_count", "label": "Show the number of saved products", "default": true}
      ]
    }"""
WISHLIST_BLOCK_MARKUP = """    {%- assign wishlist_blocks = section.blocks | where: 'type', 'wishlist' -%}
    {%- if wishlist_blocks.size > 0 -%}
      <div class="site-header__actions">
        {%- for block in wishlist_blocks -%}
          {% render 'wishlist', mode: 'icon', count: wishlist_count, label: block.settings.label, show_count: block.settings.show_count, attrs: block.attrs %}
        {%- endfor -%}
      </div>
    {%- endif -%}
"""


def _json_string_end(text, start):
    """Index of the closing quote of the JSON string that opens at text[start]."""
    i = start + 1
    while i < len(text) and text[i] != '"':
        i += 2 if text[i] == "\\" else 1
    return i


def _bracket_end(text, start):
    """Index of the bracket that closes the [ or { at text[start] (strings are skipped), or None."""
    depth, i = 0, start
    while i < len(text):
        if text[i] == '"':
            i = _json_string_end(text, i)
        elif text[i] in "[{":
            depth += 1
        elif text[i] in "]}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _top_level_blocks_array(text):
    """(index of "[", index of "]") of the schema's own "blocks" list (not "default": {"blocks": ...})."""
    depth, i = 0, 0
    while i < len(text):
        c = text[i]
        if c == '"':
            end = _json_string_end(text, i)
            if depth == 1 and text[i + 1:end] == "blocks":
                k = end + 1
                while k < len(text) and text[k] in " \t\r\n:":
                    k += 1
                if k < len(text) and text[k] == "[":
                    close = _bracket_end(text, k)
                    return (k, close) if close is not None else None
            i = end + 1
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        i += 1
    return None


def preserve_search_block_type(content, old_schema):
    """Keep an existing Search option in an edited header with no Search renderer."""
    markup, schema_text, start = split(content)
    if schema_text is None or "data-header-search" in markup:
        return content
    old_search = next((b for b in (old_schema or {}).get("blocks", [])
                       if isinstance(b, dict) and b.get("type") == "search"), None)
    if old_search is None:
        return content
    try:
        schema = json.loads(schema_text)
    except json.JSONDecodeError:
        return content
    old_other_types = {b.get("type") for b in (old_schema or {}).get("blocks", [])
                       if isinstance(b, dict) and b.get("type") != "search"}
    new_types = {b.get("type") for b in schema.get("blocks", []) if isinstance(b, dict)}
    if old_other_types != new_types:
        return content
    if any(isinstance(b, dict) and b.get("type") == "search" for b in schema.get("blocks", [])):
        return content
    span = _top_level_blocks_array(schema_text)
    if span is None:
        return content
    open_at, close_at = span
    inner = schema_text[open_at + 1:close_at]
    nl = "\r\n" if "\r\n" in content else "\n"
    block_json = json.dumps(old_search, ensure_ascii=False, indent=2).replace("\n", nl + "    ")
    if inner.strip():
        last = open_at + 1 + len(inner.rstrip())
        updated = schema_text[:last] + "," + nl + "    " + block_json + schema_text[last:]
    else:
        updated = schema_text[:open_at + 1] + nl + "    " + block_json + nl + "  " + schema_text[close_at:]
    return content[:start] + updated + content[start + len(schema_text):]


CART_BLOCK_SCHEMA = """{
      "type": "cart",
      "name": "Cart icon",
      "settings": [
        {"type": "text", "id": "label", "label": "Label (for screen readers)", "default": "Cart"},
        {"type": "checkbox", "id": "show_count", "label": "Show the number of items", "default": true},
        {"type": "radio", "id": "opens", "label": "Clicking the icon opens", "options": [{"value": "drawer", "label": "Side drawer"}, {"value": "page", "label": "Cart page"}], "default": "drawer"},
        {"type": "range", "id": "size", "label": "Icon size", "min": 18, "max": 40, "step": 2, "unit": "px", "default": 24},
        {"type": "text", "id": "drawer_title", "label": "Drawer title", "default": "Cart"},
        {"type": "text", "id": "checkout_label", "label": "Checkout button text", "default": "Check out"},
        {"type": "url", "id": "checkout_url", "label": "Checkout button link", "default": "", "info": "Where \\"Check out\\" goes. Empty shows \\"Checkout is coming soon\\"."},
        {"type": "text", "id": "empty_message", "label": "Empty cart message", "default": "Your cart is empty"},
        {"type": "checkbox", "id": "show_discount", "label": "Show the discount row", "default": true},
        {"type": "checkbox", "id": "show_login", "label": "Show \\"Have an account? Log in\\" in the empty cart", "default": false},
        {"type": "url", "id": "login_url", "label": "Log in link", "default": "/account"}
      ]
    }"""
CART_BLOCK_MARKUP = """    {%- assign cart_blocks = section.blocks | where: 'type', 'cart' -%}
    {%- if cart_blocks.size > 0 -%}
      <div class="site-header__actions">
        {%- for block in cart_blocks -%}
          {% render 'cart', mode: 'icon', count: cart_count, session: cart_session, settings: block.settings, attrs: block.attrs %}
        {%- endfor -%}
      </div>
    {%- endif -%}
"""

# The header blocks that call a snippet: the block type for the schema, the loop that renders it, and
# the call that tells a header already renders it
HEADER_ICON_BLOCKS = {
    "wishlist": {"schema": WISHLIST_BLOCK_SCHEMA, "markup": WISHLIST_BLOCK_MARKUP, "call": "render 'wishlist'"},
    "cart": {"schema": CART_BLOCK_SCHEMA, "markup": CART_BLOCK_MARKUP, "call": "render 'cart'"},
}


def add_header_block(content, kind):
    """
    The header code with the "Wishlist icon" or "Cart icon" block type (kind: "wishlist" or "cart") added, or
    None when nothing should (or can safely) be added. Only inserts: every other character of the header
    stays as the owner wrote it.
      - the block type is added to the schema's "blocks" list;
      - the loop that renders it is added before the header's closing </div></header>, unless the header
        already renders that snippet.
    None when the type is there already, when the places to insert are not found, or when the result is
    not valid Liquid and schema (the header is then left exactly as it is).
    """
    spec = HEADER_ICON_BLOCKS[kind]
    markup, schema_text, start = split(content)
    if schema_text is None:
        return None
    try:
        existing = json.loads(schema_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(existing, dict) or any(
        isinstance(b, dict) and b.get("type") == kind for b in existing.get("blocks") or []
    ):
        return None
    span = _top_level_blocks_array(schema_text)
    if span is None:
        return None
    nl = "\r\n" if "\r\n" in content else "\n"
    block = spec["schema"].replace("\n", nl)
    open_at, close_at = span
    inner = schema_text[open_at + 1:close_at]
    if inner.strip():
        last = open_at + 1 + len(inner.rstrip())
        schema_new = schema_text[:last] + "," + nl + "    " + block + schema_text[last:]
    else:
        schema_new = schema_text[:open_at + 1] + nl + "    " + block + nl + "  " + schema_text[close_at:]
    patched = content[:start] + schema_new + content[start + len(schema_text):]

    if spec["call"] not in markup:
        header_end = patched.rfind("</header>", 0, start)
        div_at = patched.rfind("</div>", 0, header_end) if header_end != -1 else -1
        if header_end == -1 or div_at == -1 or patched[div_at + len("</div>"):header_end].strip():
            return None
        line_start = patched.rfind("\n", 0, div_at) + 1
        if patched[line_start:div_at].strip():
            return None
        patched = patched[:line_start] + spec["markup"].replace("\n", nl) + patched[line_start:]

    try:
        schema = parse(patched, "sections/header.liquid")
    except SectionCodeError:
        return None
    if not any(b.get("type") == kind for b in schema.get("blocks") or []):
        return None
    return patched


def add_wishlist_block(content):
    """add_header_block() for the "Wishlist icon" block."""
    return add_header_block(content, "wishlist")


def add_cart_block(content):
    """add_header_block() for the "Cart icon" block."""
    return add_header_block(content, "cart")


SEARCH_BLOCK_SCHEMA = """{
      "type": "search",
      "name": "Search",
      "settings": [
        {"type": "text", "id": "label", "label": "Label (for screen readers)", "default": "Search"},
        {"type": "text", "id": "placeholder", "label": "Search field placeholder", "default": "Search products"}
      ]
    }"""
SEARCH_BLOCK_BRANCH = """          {%- elsif block.type == 'search' -%}
            <div class="site-header__search-block" data-header-search{{ block.attrs }}>
              <button class="site-header__search" type="button" aria-label="{{ block.settings.label | default: 'Search' | escape }}" title="{{ block.settings.label | default: 'Search' | escape }}" aria-expanded="false" aria-controls="header-search-{{ section.id }}-{{ forloop.index }}">
                <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="8" /><line x1="21" y1="21" x2="16.65" y2="16.65" /></svg>
              </button>
              <form class="site-header__search-panel" id="header-search-{{ section.id }}-{{ forloop.index }}" action="{{ shop.url }}/collections/all" method="get" role="search" hidden>
                <input class="site-header__search-input" id="header-search-input-{{ section.id }}-{{ forloop.index }}" type="search" name="q" aria-label="{{ block.settings.label | default: 'Search' | escape }}" placeholder="{{ block.settings.placeholder | default: 'Search products' | escape }}" autocomplete="off">
                <button class="site-header__search-submit" type="submit">Search</button>
              </form>
              <script>
                (function () {
                  var root = document.currentScript && document.currentScript.closest('[data-header-search]');
                  if (!root) return;
                  var toggle = root.querySelector('.site-header__search');
                  var panel = root.querySelector('.site-header__search-panel');
                  var input = root.querySelector('.site-header__search-input');
                  function positionPanel() {
                    var rootRect = root.getBoundingClientRect();
                    var iconRect = toggle.getBoundingClientRect();
                    var width = panel.getBoundingClientRect().width || panel.offsetWidth;
                    var desiredLeft = iconRect.right - width;
                    var left = Math.max(12, Math.min(desiredLeft, window.innerWidth - width - 12));
                    if (left !== desiredLeft) {
                      panel.style.left = (left - rootRect.left) + 'px';
                      panel.style.right = 'auto';
                    } else {
                      panel.style.left = 'auto';
                      panel.style.right = '0';
                    }
                  }
                  function close(restoreFocus) {
                    panel.hidden = true;
                    toggle.setAttribute('aria-expanded', 'false');
                    if (restoreFocus) toggle.focus();
                  }
                  toggle.addEventListener('click', function () {
                    var opening = panel.hidden;
                    panel.hidden = !opening;
                    toggle.setAttribute('aria-expanded', opening ? 'true' : 'false');
                    if (opening) window.requestAnimationFrame(function () { positionPanel(); input.focus(); });
                  });
                  window.addEventListener('resize', function () { if (!panel.hidden) positionPanel(); });
                  window.addEventListener('scroll', function () { if (!panel.hidden) positionPanel(); }, true);
                  document.addEventListener('click', function (event) {
                    if (!root.contains(event.target) && !panel.hidden) close(false);
                  });
                  document.addEventListener('keydown', function (event) {
                    if (event.key === 'Escape' && !panel.hidden && root.contains(document.activeElement)) {
                      close(true);
                    }
                  });
                })();
              </script>
            </div>"""


def remove_search_render_branch(content):
    """Remove only the Search branch from an existing section.blocks loop."""
    markup, schema_text, _ = split(content)
    if schema_text is None or "data-header-search" not in markup:
        return None
    loop_re = re.compile(r"{%-?\s*for\s+block\s+in\s+section\.blocks\s*-?%}")
    tag_re = re.compile(r"{%-?\s*(if|elsif|else|endif)\b.*?-?%}", re.DOTALL)
    branch_re = re.compile(r"{%-?\s*(if|elsif)\s+block\.type\s*==\s*['\"]search['\"]\s*-?%}")
    for loop in loop_re.finditer(markup):
        endfor = re.search(r"{%-?\s*endfor\s*-?%}", markup[loop.end():])
        if not endfor:
            continue
        body = markup[loop.end():loop.end() + endfor.start()]
        branch = branch_re.search(body)
        if not branch or "data-header-search" not in body[branch.end():]:
            continue
        depth = 0
        boundary = None
        for tag in tag_re.finditer(body, branch.end()):
            if tag.group(1) == "if":
                depth += 1
            elif tag.group(1) == "endif":
                if depth:
                    depth -= 1
                else:
                    boundary = tag
                    break
            elif depth == 0:
                boundary = tag
                break
        if boundary is None:
            return None
        absolute_start = loop.end() + branch.start()
        if branch.group(1) == "if":
            if boundary.group(1) in ("elsif", "else"):
                if boundary.group(1) != "elsif":
                    return None
                replacement = boundary.group(0).replace("elsif", "if", 1)
                return content[:absolute_start] + replacement + content[loop.end() + boundary.end():]
            absolute_end = loop.end() + boundary.end()
        else:
            absolute_end = loop.end() + boundary.start()
        return content[:absolute_start] + content[absolute_end:]
    return None


def add_search_block(content):
    """Safely offer a Search block in an existing header, inserting only into its schema and block loop."""
    markup, schema_text, start = split(content)
    if schema_text is None:
        return None
    try:
        schema = json.loads(schema_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(schema, dict):
        return None
    # Remove the old built-in anchor itself, even when a store edited the surrounding
    # Liquid condition. Its dedicated class, collection URL and Search label identify it.
    legacy_anchor = re.compile(
        r"<a\b(?=[^>]*\bclass=['\"][^'\"]*\bsite-header__search\b[^'\"]*['\"])(?=[^>]*\bhref=['\"][^'\"]*collections/all[^'\"]*['\"])(?=[^>]*\b(?:aria-label|title)=['\"]Search['\"])[^>]*>(?:(?!</a>).)*?<svg\b.*?</svg>\s*</a>",
        re.DOTALL | re.IGNORECASE,
    )
    legacy_matches = list(legacy_anchor.finditer(markup))
    has_old_search_link = bool(re.search(
        r"<a\b[^>]*class=['\"][^'\"]*site-header__search[^'\"]*['\"][^>]*href=", markup, re.IGNORECASE
    ))
    if has_old_search_link and not legacy_matches:
        return None
    if legacy_matches:
        # The old links are in the markup before the schema; remove from the end to preserve offsets.
        for match in reversed(legacy_matches):
            content = content[:match.start()] + content[match.end():]
        markup, schema_text, start = split(content)
    block_exists = any(
        isinstance(block, dict) and block.get("type") == "search" for block in schema.get("blocks") or []
    )
    if block_exists and "data-header-search" in markup and not legacy_matches:
        return None
    span = None if block_exists else _top_level_blocks_array(schema_text)
    if not block_exists and span is None:
        return None

    # Find the one unambiguous section.blocks loop whose branches test block.type.
    tag_re = re.compile(r"{%-?\s*(for|endfor)\b.*?-?%}", re.DOTALL)
    loops = []
    for opening in re.finditer(r"{%-?\s*for\s+block\s+in\s+section\.blocks\s*-?%}", markup):
        depth, closing = 1, None
        for tag in tag_re.finditer(markup, opening.end()):
            if tag.group(1) == "for":
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    closing = tag
                    break
        if closing is None:
            continue
        body = markup[opening.end():closing.start()]
        if re.search(r"block\.type\s*==", body):
            if len(re.findall(r"{%-?\s*if\s+block\.type\b.*?-?%}", body)) != 1:
                return None
            if len(re.findall(r"{%-?\s*endif\s*-?%}", body)) != 1 or re.search(r"{%-?\s*case\b", body):
                return None
            if re.search(r"block\.type\s*==\s*['\"]search['\"]", body):
                continue  # already rendered; a legacy static link may still need removal
            endif = list(re.finditer(r"{%-?\s*endif\s*-?%}", body))[-1]
            loops.append((opening.end() + endif.start(), closing.start()))
    nl = "\r\n" if "\r\n" in content else "\n"
    if block_exists:
        patched = content
    else:
        open_at, close_at = span
        inner = schema_text[open_at + 1:close_at]
        block_schema = SEARCH_BLOCK_SCHEMA.replace("\n", nl)
        if inner.strip():
            last = open_at + 1 + len(inner.rstrip())
            schema_new = schema_text[:last] + "," + nl + "    " + block_schema + schema_text[last:]
        else:
            schema_new = schema_text[:open_at + 1] + nl + "    " + block_schema + nl + "  " + schema_text[close_at:]
        patched = content[:start] + schema_new + content[start + len(schema_text):]

    has_search_markup = "data-header-search" in markup
    if has_search_markup:
        patched = content
    elif len(loops) == 1:
        insert_at, _ = loops[0]
        patched = patched[:insert_at] + SEARCH_BLOCK_BRANCH.replace("\n", nl) + nl + patched[insert_at:]
    elif not loops and not re.search(r"block\.type\s*==\s*['\"]search['\"]", markup):
        # A standard header with no block-type loop can still accept a self-contained block loop
        # at the end of its inner flex row. Unrecognized custom layouts are deliberately untouched.
        if 'class="page-width site-header__inner"' not in markup:
            return None
        close = list(re.finditer(r"(?m)^(?P<indent>[ \t]*)</div>(?P<nl>\r?\n)(?P<header>[ \t]*)</header>", markup))
        if not close or close[-1].group("indent") != "  ":
            return None
        tag = close[-1]
        search_loop = "          {%- for block in section.blocks -%}" + nl
        search_loop += SEARCH_BLOCK_BRANCH.replace("{%- elsif block.type", "{%- if block.type", 1).replace("\n", nl) + nl
        search_loop += "          {%- endif -%}" + nl + "          {%- endfor -%}" + nl
        insert_at = tag.start()
        patched = patched[:insert_at] + search_loop + patched[insert_at:]
    else:
        return None
    try:
        schema = parse(patched, "sections/header.liquid")
    except SectionCodeError:
        return None

    # Make the block available by default to stores without saved section data. Existing saved
    # values are upgraded separately, by appending Search without replacing their block list.
    spec = spec_of("header", schema)
    defaults = defaults_of(spec, schema)
    seen_search = False
    unique_defaults = []
    for block in defaults["blocks"]:
        if block.get("type") == "search":
            if seen_search:
                continue
            seen_search = True
        unique_defaults.append(block)
    defaults["blocks"] = unique_defaults
    if not seen_search:
        defaults["blocks"].append({"type": "search", "settings": {"label": "Search", "placeholder": "Search products"}})
    return write_values(patched, defaults)


# ======================================================================= schema -> customizer options

# Header and footer colours that, left empty, follow a palette colour (the editor says which)
SECTION_PALETTE = {"background": "Background", "announcement_bg": "Accent"}

def _field(s):
    kind, label = s["type"], s.get("label") or s["id"].replace("_", " ").capitalize()
    base = {"label": label, "group": "content"}
    if s.get("info"):
        base["help"] = s["info"]
    if isinstance(s.get("show_if"), dict):
        base["show_if"] = s["show_if"]  # only shown while the other options match (the customizer reads it)
    if kind in ("text", "textarea", "richtext", "url", "image", "image_picker", "menu", "social", "menu_ref"):
        return {**base, "type": "image" if kind == "image_picker" else kind, "default": str(s.get("default", "")), "max": MAX_TEXT}
    if kind == "checkbox":
        return {**base, "type": "checkbox", "default": bool(s.get("default", False))}
    if kind in ("select", "radio"):
        values = [str(o["value"]) for o in s["options"]]
        default = str(s.get("default", values[0]))
        spec = {**base, "type": "select", "options": values, "default": default if default in values else values[0],
                "labels": {str(o["value"]): str(o.get("label", o["value"])) for o in s["options"]}}
        if kind == "radio":
            spec["ui"] = "segmented"
        return spec
    if kind == "color":
        spec = {**base, "type": "color_optional", "default": str(s.get("default", "") or "")}
        if s["id"] in SECTION_PALETTE:
            spec["palette"] = SECTION_PALETTE[s["id"]]
        return spec
    if kind == "range":
        lo, hi = s["min"], s["max"]
        default = s.get("default", lo)
        return {**base, "type": "range", "min": lo, "max": hi, "step": s.get("step", 1), "unit": s.get("unit", ""),
                "default": min(hi, max(lo, default)) if isinstance(default, (int, float)) else lo}
    return {**base, "type": "number", "min": s.get("min", -999999), "max": s.get("max", 999999),
            "default": s.get("default", 0) if isinstance(s.get("default", 0), (int, float)) else 0}


def _fields(settings):
    return {s["id"]: _field(s) for s in settings or [] if s.get("type") not in UI_ONLY_TYPES}


def spec_of(name, schema):
    """The section in the customizer's option format (what GroupedFields and SectionBlocks show)."""
    return {
        "name": schema.get("name") or SYNCED_SECTIONS[name]["label"],
        "pages": [],
        "required": True,
        "synced": True,
        "settings": _fields(schema.get("settings")),
        "blocks": {b["type"]: {"name": b.get("name") or b["type"].capitalize(), "settings": _fields(b.get("settings"))}
                   for b in schema.get("blocks", [])},
        "max_blocks": schema.get("max_blocks", MAX_BLOCKS),
    }


# ======================================================================= social links

# network -> (label, 24x24 line icon). A "social" setting is one "network | url | label | icon image" line
# per link; the Liquid gets each as {network, label, url, icon, svg}.
SOCIAL_NETWORKS = {
    "facebook": ("Facebook", '<path d="M18 2h-3a5 5 0 0 0-5 5v3H7v4h3v8h4v-8h3l1-4h-4V7a1 1 0 0 1 1-1h3z"/>'),
    "instagram": ("Instagram", '<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.5" cy="6.5" r="1"/>'),
    "youtube": ("YouTube", '<rect x="2" y="5" width="20" height="14" rx="4"/><path d="M10 9l5 3-5 3z"/>'),
    "tiktok": ("TikTok", '<path d="M16 3v10.5a4.5 4.5 0 1 1-4.5-4.5M16 3c.3 2.6 2 4.4 5 4.6"/>'),
    "x": ("X", '<path d="M4 4l16 16M20 4L4 20"/>'),
    "threads": ("Threads", '<circle cx="12" cy="12" r="4"/><path d="M16 8v5a3 3 0 0 0 6 0v-1a10 10 0 1 0-3.9 7.9"/>'),
    "linkedin": ("LinkedIn", '<path d="M16 8a6 6 0 0 1 6 6v7h-4v-7a2 2 0 0 0-4 0v7h-4v-7a6 6 0 0 1 6-6z"/><rect x="2" y="9" width="4" height="12"/><circle cx="4" cy="4" r="2"/>'),
    "pinterest": ("Pinterest", '<circle cx="12" cy="12" r="9"/><path d="M11 17l1.5-7.5a2.3 2.3 0 1 1 1.7 3.7"/>'),
    "snapchat": ("Snapchat", '<path d="M12 3c-3 0-5 2-5 5v3l-3 2 3 1c0 2-2 3-3 3.5 2 1 4 .5 5 1.5.7.7 1.3 1 3 1s2.3-.3 3-1c1-1 3-.5 5-1.5-1-.5-3-1.5-3-3.5l3-1-3-2V8c0-3-2-5-5-5z"/>'),
    "whatsapp": ("WhatsApp", '<path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8z"/>'),
    "telegram": ("Telegram", '<path d="M22 2L11 13M22 2l-7 20-4-9-9-4z"/>'),
    "bluesky": ("Bluesky", '<path d="M12 11c-1-2-3-5-6-6-2-1-3 0-2 3 .4 2 1 4.500 3.500 5C4 14 3.500 16 5.500 18s4.500-1 6.500-4c2 3 4.500 6 6.500 4s1.500-4-1.500-4.500c2.500-.5 3.100-3 3.500-5 1-3 0-4-2-3-3 1-5 4-6 6z"/>'),
    "custom": ("Link", '<path d="M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1"/><path d="M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1"/>'),
}
MAX_SOCIAL = 20
MAX_MENU_REF = 100


def _social_parts(line):
    network, url, label, icon = ([p.strip() for p in line.split("|")] + ["", "", "", ""])[:4]
    network = network.lower()
    return (network if network in SOCIAL_NETWORKS else "custom"), url, label.replace("|", " "), icon


def _social_lines(value, strict, where):
    """The valid "network | url | label | icon" lines of a social setting (at most MAX_SOCIAL)."""
    lines = []
    for line in str(value or "").splitlines():
        if not line.strip():
            continue
        network, url, label, icon = _social_parts(line)
        for kind, link in (("link", url), ("icon", icon)):
            if link and not _SAFE_URL.match(link):
                if strict:
                    raise ValueError(f'{where}: the {kind} "{link}" must start with https://, http://, mailto:, tel:, / or #.')
                if kind == "link":
                    url = ""
                else:
                    icon = ""
        if url:
            lines.append(" | ".join([network, url, label, icon]).rstrip(" |"))
    return lines[:MAX_SOCIAL]


def _host(url):
    host = re.sub(r"^[a-z]+:(//)?", "", url, flags=re.I).split("/")[0]
    return host.removeprefix("www.") or "Link"


def social_items(value, link):
    """[{network, label, url, icon, svg}] for the Liquid: svg is the network's line icon, icon a custom image."""
    items = []
    for line in _social_lines(value, False, ""):
        network, url, label, icon = _social_parts(line)
        name, path = SOCIAL_NETWORKS[network]
        items.append({
            "network": network, "label": label or (name if network != "custom" else _host(url)), "url": link(url),
            "icon": link(icon) if icon else "",
            "svg": Markup('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
                          'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">'
                          + path + "</svg>"),
        })
    return items


# ======================================================================= values

def _clean(spec, value, strict, where):
    kind = spec["type"]
    if kind == "checkbox":
        return bool(value) if isinstance(value, bool) else spec["default"]
    if kind in ("range", "number"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return spec["default"]
        return min(spec["max"], max(spec["min"], value))
    if kind == "select":
        return value if value in spec["options"] else spec["default"]
    if not isinstance(value, str):
        return spec["default"]
    value = value[:MAX_TEXT]
    if kind == "color_optional":
        return value.upper() if _COLOR.match(value) else ("" if value == "" else spec["default"])
    if kind in ("url", "image", "image_picker") and value.strip() and not _SAFE_URL.match(value.strip()):
        # javascript:, data: and other schemes are never stored or rendered
        if strict:
            raise ValueError(f"{where}: links must start with https://, http://, mailto:, tel:, / or #.")
        return ""
    if kind == "menu":
        lines = []
        for line in value.splitlines():
            label, _, url = line.partition("|")
            url = url.strip()
            if url and not _SAFE_URL.match(url):
                if strict:
                    raise ValueError(f"{where}: the link \"{url}\" must start with https://, http://, mailto:, tel:, / or #.")
                continue
            lines.append(line)
        return "\n".join(lines)
    if kind == "social":
        return "\n".join(_social_lines(value, strict, where))
    if kind == "menu_ref":
        return value.strip()[:MAX_MENU_REF]
    return value


def _clean_settings(fields, raw, strict, where):
    raw = raw if isinstance(raw, dict) else {}
    return {key: _clean(spec, raw[key], strict, f"{where} “{spec['label']}”") if key in raw else spec["default"]
            for key, spec in fields.items()}


def defaults_of(spec, schema):
    blocks = [b for b in ((schema.get("default") or {}).get("blocks") or []) if isinstance(b, dict)]
    return {
        "settings": {k: f["default"] for k, f in spec["settings"].items()},
        "blocks": clean_blocks(spec, blocks, strict=False),
    }


def clean_blocks(spec, blocks, strict):
    out = []
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict) or block.get("type") not in spec["blocks"]:
            continue
        bspec = spec["blocks"][block["type"]]
        out.append({
            "type": block["type"],
            "hidden": bool(block.get("hidden", False)),
            "settings": _clean_settings(bspec["settings"], block.get("settings"), strict, bspec["name"]),
        })
        if len(out) >= spec["max_blocks"]:
            break
    return out


def clean_values(spec, raw, strict=False):
    """Saved values with every option filled in; unknown ones dropped. strict: refuse unsafe links."""
    raw = raw if isinstance(raw, dict) else {}
    return {
        "settings": _clean_settings(spec["settings"], raw.get("settings"), strict, spec["name"]),
        "blocks": clean_blocks(spec, raw.get("blocks"), strict),
    }


def merge_for_new_code(old_schema, new_schema, saved, name):
    """
    Values after the code changed: ids that stay (with the same type) keep their saved
    value, new ones start at their default. If the code changed its default blocks
    (added, removed, reordered or edited them), those are the blocks now.
    """
    new_spec = spec_of(name, new_schema)
    if not old_schema:
        return clean_values(new_spec, saved) if saved else defaults_of(new_spec, new_schema)
    old_spec = spec_of(name, old_schema)

    def same_type(old_fields, new_fields, key):
        return key in old_fields and old_fields[key]["type"] == new_fields[key]["type"]

    def follows_default(old_field, value):
        """True when the saved value is still the old default (the owner never changed it)."""
        return _clean(old_field, value, False, "") == old_field["default"]

    settings = {}
    saved_settings = (saved or {}).get("settings") or {}
    for key, field in new_spec["settings"].items():
        if key in saved_settings and same_type(old_spec["settings"], new_spec["settings"], key):
            old_field = old_spec["settings"][key]
            if old_field["default"] != field["default"] or follows_default(old_field, saved_settings[key]):
                settings[key] = field["default"]  # default edited in the code, or untouched: the new default wins
            else:
                settings[key] = _clean(field, saved_settings[key], False, key)
        else:
            settings[key] = field["default"]

    old_default = (old_schema.get("default") or {}).get("blocks")
    new_default = (new_schema.get("default") or {}).get("blocks")
    old_search_defaults = [b for b in (old_default or []) if isinstance(b, dict) and b.get("type") == "search"]
    new_search_defaults = [b for b in (new_default or []) if isinstance(b, dict) and b.get("type") == "search"]
    only_search_default_was_removed = (
        name == "header" and old_search_defaults and not new_search_defaults
        and [b for b in (old_default or []) if not (isinstance(b, dict) and b.get("type") == "search")] == (new_default or [])
    )
    if only_search_default_was_removed:
        blocks = clean_blocks(new_spec, (saved or {}).get("blocks") or [], strict=False)
    elif json.dumps(old_default, sort_keys=True) != json.dumps(new_default, sort_keys=True):
        blocks = clean_blocks(new_spec, new_default or [], strict=False)
    else:
        saved_blocks = []
        for block in (saved or {}).get("blocks") or []:
            old_block = old_spec["blocks"].get(block.get("type")) if isinstance(block, dict) else None
            new_block = new_spec["blocks"].get(block.get("type")) if old_block else None
            raw = block.get("settings") if new_block and isinstance(block.get("settings"), dict) else None
            if raw is not None:
                raw = dict(raw)
                for key, value in list(raw.items()):
                    if (key in old_block["settings"] and same_type(old_block["settings"], new_block["settings"], key)
                            and (new_block["settings"][key]["default"] != old_block["settings"][key]["default"]
                                 or follows_default(old_block["settings"][key], value))):
                        del raw[key]  # untouched: falls back to the new default
                block = {**block, "settings": raw}
            saved_blocks.append(block)
        blocks = clean_blocks(new_spec, saved_blocks, strict=False)
    return {"settings": settings, "blocks": blocks}


# ======================================================================= Blocks -> Code (minimal edits)
#
# A small JSON reader that remembers where every value is in the text, so a
# value can be replaced without re-formatting anything else.

class _Node:
    __slots__ = ("start", "end", "value", "members", "items")

    def __init__(self, start, end, value, members=None, items=None):
        self.start, self.end, self.value, self.members, self.items = start, end, value, members, items


_WS = re.compile(r"\s*")
_NUMBER = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?")


def _ws(text, i):
    return _WS.match(text, i).end()


def _string_end(text, i):
    j = i + 1
    while text[j] != '"':
        j += 2 if text[j] == "\\" else 1
    return j + 1


def _scan(text, i):
    i = _ws(text, i)
    ch = text[i]
    if ch == "{":
        members, j = {}, _ws(text, i + 1)
        if text[j] == "}":
            return _Node(i, j + 1, {}, members={}), j + 1
        while True:
            key_end = _string_end(text, j)
            key = json.loads(text[j:key_end])
            j = _ws(text, key_end) + 1  # past ':'
            node, j = _scan(text, j)
            members[key] = node
            j = _ws(text, j)
            if text[j] == "}":
                return _Node(i, j + 1, {k: n.value for k, n in members.items()}, members=members), j + 1
            j = _ws(text, j + 1)  # past ','
    if ch == "[":
        items, j = [], _ws(text, i + 1)
        if text[j] == "]":
            return _Node(i, j + 1, [], items=[]), j + 1
        while True:
            node, j = _scan(text, j)
            items.append(node)
            j = _ws(text, j)
            if text[j] == "]":
                return _Node(i, j + 1, [n.value for n in items], items=items), j + 1
            j = _ws(text, j + 1)
    if ch == '"':
        end = _string_end(text, i)
        return _Node(i, end, json.loads(text[i:end])), end
    for literal, value in (("true", True), ("false", False), ("null", None)):
        if text.startswith(literal, i):
            return _Node(i, i + len(literal), value), i + len(literal)
    match = _NUMBER.match(text, i)
    return _Node(i, match.end(), json.loads(match.group(0))), match.end()


def _dump(value):
    return json.dumps(value, ensure_ascii=False)


def _indent_before(text, index):
    line_start = text.rfind("\n", 0, index) + 1
    return re.match(r"[ \t]*", text[line_start:]).group(0)


def write_values(content, values):
    """
    content with the schema's defaults set to `values`: each setting's "default" and the
    section's "default": {"blocks": [...]}. Only those values change; every other line,
    the formatting and comments stay as they were. Returns content unchanged if equal.
    """
    match = _SCHEMA.search(content)
    if not match:
        return content
    offset = match.start(1)
    text = match.group(1)
    root, _ = _scan(text, 0)
    edits = []  # (start, end, replacement) within text

    def set_defaults(settings_node, current):
        if not settings_node or settings_node.items is None:
            return
        for item in settings_node.items:
            if item.members is None or "id" not in item.members or item.value.get("id") not in current:
                continue
            value = current[item.value["id"]]
            if "default" in item.members:
                if item.members["default"].value != value:
                    edits.append((item.members["default"].start, item.members["default"].end, _dump(value)))
            elif value not in ("", None, False):
                after = item.members["id"].end
                edits.append((after, after, f', "default": {_dump(value)}'))

    set_defaults(root.members.get("settings"), values.get("settings", {}))

    blocks = [
        {"type": b["type"], **({"hidden": True} if b.get("hidden") else {}), "settings": b["settings"]}
        for b in values.get("blocks", [])
    ]
    default = root.members.get("default")
    if default is not None and default.members is not None and "blocks" in default.members:
        node = default.members["blocks"]
        if node.value != blocks:
            edits.append((node.start, node.end, _blocks_text(blocks, _indent_before(text, node.start))))
    elif default is not None and default.members is not None:
        # "default": {} without blocks: add them
        inner = default.start + 1
        edits.append((inner, inner, f'"blocks": {_blocks_text(blocks, _indent_before(text, default.start))}' + (", " if default.members else "")))
    else:
        # No "default" yet: add it as the schema's last entry, indented like the others
        first = min((n.start for n in root.members.values()), default=root.start)
        indent = _indent_before(text, first) or "  "
        before = text[: root.end - 1].rstrip()
        comma = "," if root.members else ""
        edits.append((len(before), len(before), f'{comma}\n{indent}"default": {{"blocks": {_blocks_text(blocks, indent)}}}'))

    if not edits:
        return content
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return content[:offset] + text + content[offset + len(match.group(1)):]


def _blocks_text(blocks, indent):
    if not blocks:
        return "[]"
    inner = indent + "  "
    return "[\n" + ",\n".join(inner + _dump(b) for b in blocks) + "\n" + indent + "]"


# ======================================================================= history and version (theme.theme_data)

def _state(theme, name):
    data = theme.theme_data or {}
    return (data.get("section_sync") or {}).get(name) or {"version": 0, "history": []}


def section_state(theme, name):
    state = _state(theme, name)
    return {"version": state.get("version", 0), "updated_at": state.get("updated_at"), "source": state.get("source")}


def record_version(theme, name, previous_content, source, now=None):
    """Bump the version and keep the replaced file in the history (latest first, at most HISTORY_LIMIT)."""
    now = now or time.time()
    state = _state(theme, name)
    history = list(state.get("history") or [])
    # Quick customizer saves replace the customizer's own version instead of adding one each -
    # never a version someone else made (Edit code, a restore): that one is always kept
    replacing_own = state.get("source") == "customizer" and now - (state.get("updated_at") or 0) < COALESCE_SECONDS
    if previous_content is not None and not (source == "customizer" and replacing_own and history):
        history.insert(0, {"content": previous_content, "saved_at": now, "source": state.get("source") or "starter"})
    state = {**state, "version": state.get("version", 0) + 1, "history": history[:HISTORY_LIMIT], "updated_at": now, "source": source}
    data = dict(theme.theme_data or {})
    data["section_sync"] = {**(data.get("section_sync") or {}), name: state}
    theme.theme_data = data
    return state["version"]


def history_of(theme, name):
    return [
        {"index": i, "saved_at": h["saved_at"], "source": h.get("source"), "size": len(h["content"]),
         "preview": h["content"][:160]}
        for i, h in enumerate(_state(theme, name).get("history") or [])
    ]


def history_content(theme, name, index):
    history = _state(theme, name).get("history") or []
    if not 0 <= index < len(history):
        return None
    return history[index]["content"]


# ======================================================================= events (pushed to open editors)

class EventBus:
    """
    Publish/subscribe for the live event stream (Server-Sent Events) between the code
    editor and the customizer preview. With REDIS_URL set, events are kept in a capped
    Redis list per store (so a reconnecting client can read what it missed) and a Redis
    pub/sub channel per store wakes any worker waiting on them - so every gunicorn
    worker, on any machine, sees the same events and the web tier scales horizontally.
    Without REDIS_URL (local dev) it falls back to an in-process deque and a condition
    variable, which only works within one process.
    """

    def __init__(self, keep=500):
        self._keep = keep
        redis_url = os.getenv("REDIS_URL")
        self._redis = redis.Redis.from_url(redis_url, decode_responses=True) if redis_url else None
        if self._redis is None:
            self._cond = threading.Condition()
            self._events = deque(maxlen=keep)
            self._seq = 0

    def publish(self, store_id, payload):
        store_id = str(store_id)
        if self._redis is None:
            with self._cond:
                self._seq += 1
                self._events.append((self._seq, store_id, payload))
                self._cond.notify_all()
                return self._seq
        seq = self._redis.incr("theme_events:seq")
        key = f"theme_events:{store_id}"
        with self._redis.pipeline() as pipe:
            pipe.rpush(key, json.dumps({"seq": seq, "payload": payload}))
            pipe.ltrim(key, -self._keep, -1)
            pipe.expire(key, 3600)
            pipe.publish(f"theme_events:wake:{store_id}", str(seq))
            pipe.execute()
        return seq

    @property
    def last_seq(self):
        if self._redis is None:
            return self._seq
        return int(self._redis.get("theme_events:seq") or 0)

    def wait(self, store_id, after, timeout):
        """Events for this store after `after` (waiting up to `timeout` seconds): ([(seq, payload)], last_seq)."""
        store_id = str(store_id)
        if self._redis is None:
            deadline = time.monotonic() + timeout
            with self._cond:
                while True:
                    found = [(s, p) for s, sid, p in self._events if s > after and sid == store_id]
                    if found:
                        return found, found[-1][0]
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return [], max(after, self._seq)
                    self._cond.wait(left)

        found = self._store_events(store_id, after)
        if found:
            return found, found[-1][0]
        deadline = time.monotonic() + timeout
        pubsub = self._redis.pubsub()
        try:
            pubsub.subscribe(f"theme_events:wake:{store_id}")
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return [], self.last_seq
                # Re-checks the list even on a bare timeout: a wakeup can be missed between
                # subscribing and the publisher's PUBLISH, since there is no shared lock between them.
                message = pubsub.get_message(timeout=min(left, 1.0))
                if message is not None or left > 1.0:
                    found = self._store_events(store_id, after)
                    if found:
                        return found, found[-1][0]
        finally:
            pubsub.close()

    def _store_events(self, store_id, after):
        raw = self._redis.lrange(f"theme_events:{store_id}", 0, -1)
        found = []
        for item in raw:
            record = json.loads(item)
            if record["seq"] > after:
                found.append((record["seq"], record["payload"]))
        found.sort(key=lambda e: e[0])
        return found


EVENTS = EventBus()


# ======================================================================= rendering (compiled template cache)

_CACHE = {}
_CACHE_LOCK = threading.Lock()


def compiled(theme_id, path, content, env, env_key):
    """
    The compiled template for one file, cached until that file (or the environment it
    renders with) changes: saving footer.liquid invalidates only its own entry.
    """
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    key = (str(theme_id), path)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] == digest and hit[1] == env_key:
            return hit[2]
    markup, _, _ = split(content)
    template = env.from_string(markup)
    with _CACHE_LOCK:
        _CACHE[key] = (digest, env_key, template)
    return template


def invalidate(theme_id, path):
    with _CACHE_LOCK:
        _CACHE.pop((str(theme_id), path), None)


def menu_links(text, link):
    links = []
    for line in str(text or "").splitlines():
        label, _, url = line.partition("|")
        label, url = label.strip(), url.strip() or label.strip()
        if label and _SAFE_URL.match(url):
            links.append({"label": label, "url": link(url)})
    return links


def _resolved_value(field, value, link, menus=None):
    if field["type"] == "menu":
        return menu_links(value, link)
    if field["type"] == "social":
        return social_items(value, link)
    if field["type"] == "menu_ref":
        return menus(value) if value and menus else []
    if field["type"] == "url" and value:
        return link(value)  # "/collections/all" -> this store's page
    return value


def render_section(name, *, theme_id, content, values, env, env_key, context, editor=False, link=lambda u: u, menus=None):
    """
    HTML of a synced section. Liquid sees section.settings and section.blocks
    (each with .settings, and .attrs for the customizer's Edit mode); menu
    settings arrive as lists of {label, url}, url settings as this store's links, social
    settings as lists of icons, and menu_ref settings (a menu from Admin > Menus, found by
    `menus(handle_or_id)`) as lists of {label, url}.
    Output is escaped by the environment.
    """
    started = time.perf_counter()
    spec = spec_of(name, parse_cached(theme_id, name, content))
    clean = clean_values(spec, values)
    if name == "header":
        blocks, seen_search = [], False
        for block in clean["blocks"]:
            if block["type"] == "search":
                if seen_search:
                    continue
                seen_search = True
            blocks.append(block)
        clean["blocks"] = blocks
    config = SYNCED_SECTIONS[name]

    def resolved(fields, settings):
        return {k: _resolved_value(fields[k], v, link, menus) for k, v in settings.items()}

    blocks = []
    for index, block in enumerate(clean["blocks"]):
        if block["hidden"]:
            continue
        bspec = spec["blocks"][block["type"]]
        attrs = Markup(f' data-tss-block="{index}" data-tss-label="{escape(bspec["name"])}"') if editor else Markup("")
        blocks.append({"type": block["type"], "index": index, "settings": resolved(bspec["settings"], block["settings"]), "attrs": attrs})
    marker = f' data-tss-section="{escape(name)}" data-tss-fixed data-tss-label="{escape(spec["name"])}"'
    section = {
        "id": name, "settings": resolved(spec["settings"], clean["settings"]), "blocks": blocks,
        # On the root element of a section without a wrapper (see SYNCED_SECTIONS)
        "attrs": Markup(marker) if editor and not config["wrapper"] else Markup(""),
    }

    html = compiled(theme_id, config["path"], content, env, env_key).render(section=section, **context)
    html = html.rstrip()  # the blank lines that stand in for the schema
    # Wrapped - also when its code no longer puts {{ section.attrs }} on its root element,
    # so the customizer can always find it
    if editor and (config["wrapper"] or "data-tss-section=" not in html):
        html = f"<div{marker}>{html}</div>"
    # What comes before the root element (the header's announcement bar) is wrapped as a part of the
    # section, so the customizer selects it and replaces it along with the section
    elif editor:
        root = html.rfind("<", 0, html.index("data-tss-section="))
        if html[:root].strip():
            html = f'<div data-tss-part="{escape(name)}" style="display:contents">{html[:root]}</div>{html[root:]}'
    logger.debug("section_sync: rendered %s in %.1f ms", name, (time.perf_counter() - started) * 1000)
    return Markup(html)


_SCHEMA_CACHE = {}


def parse_cached(theme_id, name, content):
    key = (str(theme_id), name)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    hit = _SCHEMA_CACHE.get(key)
    if hit and hit[0] == digest:
        return hit[1]
    schema = parse(content, SYNCED_SECTIONS[name]["path"])
    _SCHEMA_CACHE[key] = (digest, schema)
    return schema


# ======================================================================= timing

class Timings:
    """Durations (ms) per kind, for the "change made -> preview updated" report."""

    def __init__(self, keep=200):
        self._lock = threading.Lock()
        self._data = {}
        self._keep = keep

    def add(self, kind, ms):
        with self._lock:
            values = self._data.setdefault(kind, deque(maxlen=self._keep))
            values.append(float(ms))
        logger.info("section_sync timing %s: %.1f ms", kind, ms)

    def summary(self):
        with self._lock:
            return {
                kind: {"count": len(v), "average_ms": round(sum(v) / len(v), 1), "slowest_ms": round(max(v), 1)}
                for kind, v in self._data.items() if v
            }


TIMINGS = Timings()


# ======================================================================= synced page templates
#
#   {% section 'slideshow', type: 'slideshow' %}
#   {% section 'about-ab12', type: 'rich-text', hidden: true %}
#
# One line per section of the page, in order. The id is the section's stable id (its values
# stay with it in custom_data); type creates a new section when the id is new. Lines inside
# {% comment %} / {% raw %} don't count. Markup around the lines is kept.

_TAG = re.compile(r"\{%-?\s*section\s+(?P<q>['\"])(?P<id>[^'\"\n]*)(?P=q)(?P<args>[^%]*?)-?%\}")
_TAG_START = re.compile(r"\{%-?\s*section\b")
_ARG = re.compile(r"\s*,\s*(\w+)\s*:\s*(?:'([^']*)'|\"([^\"]*)\"|(\w+))")
_LEGACY = re.compile(r"\{\{-?\s*sections\s*-?\}\}")
_IGNORED = re.compile(
    r"\{%-?\s*comment\s*-?%\}.*?\{%-?\s*endcomment\s*-?%\}|\{%-?\s*raw\s*-?%\}.*?\{%-?\s*endraw\s*-?%\}", re.S
)
_SECTION_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
SLOT = "<!--tss-section-slot-->"
MAX_REMOVED = 50


def _masked(content):
    """The content with comments and raw blocks blanked out (same length, same lines)."""
    return _IGNORED.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), content)


def is_legacy_template(content):
    """A template from before the section lines: {{ sections }} shows every section, in the customizer's order."""
    return bool(_LEGACY.search(_masked(content)))


def template_tags(content):
    """The section lines, in order: [{id, type, hidden, start, end, line}]. Raises SectionCodeError."""
    masked = _masked(content)
    tags, seen = [], {}
    found = {m.start() for m in _TAG.finditer(masked)}
    for start in (m.start() for m in _TAG_START.finditer(masked)):
        if start not in found:
            raise SectionCodeError(
                "Could not read this section line. Write it as {% section 'my-id', type: 'rich-text' %}.", line_of(content, start))
    for m in _TAG.finditer(masked):
        line = line_of(content, m.start())
        sid, args, pos, opts = m.group("id"), m.group("args"), 0, {}
        while args[pos:].strip():
            arg = _ARG.match(args, pos)
            if not arg:
                raise SectionCodeError(f'Could not read "{args[pos:].strip()}". Options are written as , type: \'rich-text\' or , hidden: true.', line)
            key, value = arg.group(1), next(v for v in arg.groups()[1:] if v is not None)
            if key not in ("type", "hidden"):
                raise SectionCodeError(f'Unknown option "{key}". A section line takes type and hidden.', line)
            opts[key] = value
            pos = arg.end()
        if not _SECTION_ID.match(sid):
            raise SectionCodeError(f'"{sid}" is not a valid section id: use lower-case letters, numbers, - and _ (up to 40).', line)
        if sid in seen:
            raise SectionCodeError(f'The section "{sid}" is listed twice (first on line {seen[sid]}).', line)
        if opts.get("hidden", "false") not in ("true", "false"):
            raise SectionCodeError('hidden must be true or false.', line)
        seen[sid] = line
        tags.append({"id": sid, "type": opts.get("type"), "hidden": opts.get("hidden") == "true",
                     "start": m.start(), "end": m.end(), "line": line})
    return tags


def template_markup(content, tags):
    """The template with each section line replaced by a slot the renderer fills (lines kept)."""
    out, last = [], 0
    for tag in tags:
        out += [content[last:tag["start"]], SLOT + "\n" * content.count("\n", tag["start"], tag["end"])]
        last = tag["end"]
    return "".join(out) + content[last:]


def parse_template(content, path="template"):
    """The section lines of a synced template; its Liquid must compile. Raises SectionCodeError."""
    tags = template_tags(content)
    try:
        Environment().from_string(template_markup(content, tags))
    except LiquidError as error:
        token = getattr(error, "token", None)
        line = line_of(content, token.start_index) if token is not None and token.start_index is not None else None
        raise SectionCodeError(f"Liquid error: {getattr(error, 'message', None) or error}", line)
    return tags


def tag_text(entry):
    hidden = ", hidden: true" if entry.get("hidden") else ""
    return f"{{% section '{entry['id']}', type: '{entry['type']}'{hidden} %}}"


def template_entries(template):
    """[{id, type, hidden}] of a page's sections, in order."""
    return [{"id": sid, "type": template["sections"][sid]["type"], "hidden": bool(template["sections"][sid].get("hidden"))}
            for sid in template["order"]]


def write_template(content, entries):
    """
    The template with its section lines in `entries` order. The lines take the places of the
    current ones (so markup between them stays put): only the lines that differ change; extra
    lines go after the last one, lines no longer needed are removed. Unchanged lines keep
    their exact text.
    """
    nl = "\r\n" if "\r\n" in content else "\n"
    tags = template_tags(content)
    by_id = {t["id"]: t for t in tags}
    texts = []
    for entry in entries:
        tag = by_id.get(entry["id"])
        same = tag and tag["hidden"] == entry["hidden"] and tag["type"] in (None, entry["type"])
        texts.append(content[tag["start"]:tag["end"]] if same else tag_text(entry))

    def line_span(tag):
        begin = content.rfind("\n", 0, tag["start"]) + 1
        end = content.find("\n", tag["end"])
        return begin, (len(content) if end < 0 else end + 1)

    edits = []
    for i, tag in enumerate(tags):
        if i < len(texts):
            edits.append((tag["start"], tag["end"], texts[i]))
        else:
            begin, end = line_span(tag)
            whole = not content[begin:tag["start"]].strip() and not content[tag["end"]:end].strip()
            edits.append((begin, end, "") if whole else (tag["start"], tag["end"], ""))
    extra = texts[len(tags):]
    if extra:
        if tags:
            begin, end = line_span(tags[-1])
            indent = content[begin:tags[-1]["start"]]
            lead = "" if content[:end].endswith("\n") else nl
            edits.append((end, end, lead + "".join(indent + text + nl for text in extra)))
        else:
            lead = "" if not content or content.endswith("\n") else nl
            edits.append((len(content), len(content), lead + "".join(text + nl for text in extra)))
    for start, end, text in sorted(edits, key=lambda e: e[0], reverse=True):
        content = content[:start] + text + content[end:]
    return content


def template_from_entries(entries, nl="\n"):
    """A synced template made from a page's sections (an untouched {{ sections }} template is turned into this)."""
    head = [
        "{%- comment -%}",
        "  Home page: one line per section, in the order the page shows them. The customizer's",
        "  sections list follows this file, and the other way round: move, add or remove a line here,",
        "  or drag sections in the customizer. A line names the section's id (its settings stay with",
        "  it) and its type; a new id with a type (e.g. type: 'rich-text') adds a section, and",
        "  hidden: true keeps one but hides it. Add your own markup around the lines if you need to.",
        "{%- endcomment -%}",
    ]
    return nl.join(head) + nl + "".join(tag_text(e) + nl for e in entries)


def removed_sections(theme, name):
    """Sections taken off a synced template, by id: putting their line back brings their values back."""
    return dict(_state(theme, name).get("removed") or {})


def set_removed_sections(theme, name, removed):
    data = dict(theme.theme_data or {})
    state = {**_state(theme, name), "removed": dict(list(removed.items())[-MAX_REMOVED:])}
    data["section_sync"] = {**(data.get("section_sync") or {}), name: state}
    theme.theme_data = data


# ======================================================================= the product card's cart icon
# The "Cart icon" block of the product sections says where the icon is shown (it is saved in the customizer and in
# templates/<page>.json); the card's code (snippets/product-card.liquid) says how it looks: it is whatever sits
# inside the card's show_cart_icon condition. These functions read, add and remove that part of the code;
# services.sync_card_cart_icon() keeps the blocks and the code in step.
CARD_PATH = "snippets/product-card.liquid"

# What is added to the card when the owner adds a "Cart icon" block
CARD_CART_MARKUP = """{%- if show_cart_icon and product.is_sold_out != true -%}
  {%- comment -%} The "Cart icon" block's icon: shown on hover (always on touch screens), bottom right of the image {%- endcomment -%}
  {%- capture cart_icon -%}<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 8h12l1 12H5L6 8z" /><path d="M9 8V6.5a3 3 0 0 1 6 0V8" /><path d="M12 12v4M10 14h4" /></svg>{%- endcapture -%}
  {%- assign cart_size = show_cart_icon.size | default: 44 -%}
  {%- assign cart_label = show_cart_icon.label | default: 'Add to cart' -%}
  <div class="product-card__cart-area product-card__cart-area--{{ ratio | default: 'square' }}">
  {%- if product.variants.size > 1 -%}
    <a class="product-card__cart" href="{{ product.url }}" style="width:{{ cart_size }}px;height:{{ cart_size }}px" aria-label="Choose options for {{ product.title | escape }}" title="Choose options">{{ cart_icon }}</a>
  {%- else -%}
    <button class="product-card__cart" type="button" data-card-add data-product="{{ product.id }}" data-variant="{{ product.variants.first.id }}" data-cart-base="{{ shop.api_url }}/cart" data-cart-session="{{ cart_session }}" style="width:{{ cart_size }}px;height:{{ cart_size }}px" aria-label="{{ cart_label | escape }}: {{ product.title | escape }}" title="{{ cart_label | escape }}">{{ cart_icon }}</button>
  {%- endif -%}
  </div>
{%- endif -%}
"""

_CARD_GUARD = re.compile(r"\{%-?\s*if\s+show_cart_icon\b[^%]*?-?%\}")
_CARD_TAG = re.compile(r"\{%-?\s*(\w+)[^%]*?-?%\}")
_CARD_BLOCK_TAGS = {"if", "unless", "case", "for", "tablerow", "capture", "comment"}
_CARD_COMMENT = re.compile(r"\{%-?\s*comment\s*-?%\}.*?\{%-?\s*endcomment\s*-?%\}", re.S)


def _card_without_comments(content):
    """The code with every Liquid comment blanked out (same length), so a note is never taken for code."""
    return _CARD_COMMENT.sub(lambda m: re.sub(r"[^\r\n]", " ", m.group(0)), content)


def card_cart_region(content):
    """(start, end) of the card's whole {% if show_cart_icon %} ... {% endif %}, with its own lines, or None."""
    code = _card_without_comments(content)
    guard = _CARD_GUARD.search(code)
    if guard is None:
        return None
    depth, end = 1, None
    for tag in _CARD_TAG.finditer(code, guard.end()):
        name = tag.group(1)
        if name in _CARD_BLOCK_TAGS:
            depth += 1
        elif name.startswith("end") and name[3:] in _CARD_BLOCK_TAGS:
            depth -= 1
            if depth == 0:
                end = tag.end()
                break
    if end is None:
        return None
    start = guard.start()
    line_start = content.rfind("\n", 0, start) + 1
    if not content[line_start:start].strip():
        start = line_start
    rest = content[end:]
    skip = len(rest) - len(rest.lstrip(" \t"))
    if rest[skip:skip + 2] == "\r\n":
        end += skip + 2
    elif rest[skip:skip + 1] == "\n":
        end += skip + 1
    return start, end


def has_card_cart_icon(content):
    return card_cart_region(content) is not None


def add_card_cart_icon(content):
    """The card code with the cart icon added before the card's closing </div>, or None when it has one already
    or the closing </div> is not on a line of its own (the code is then left exactly as it is)."""
    if card_cart_region(content) is not None:
        return None
    close = content.rstrip().rfind("</div>")
    if close == -1:
        return None
    line_start = content.rfind("\n", 0, close) + 1
    if content[line_start:close].strip():
        return None
    newline = "\r\n" if "\r\n" in content else "\n"
    return content[:line_start] + CARD_CART_MARKUP.replace("\n", newline) + content[line_start:]


def remove_card_cart_icon(content):
    """The card code without its cart icon, or None when it has none."""
    region = card_cart_region(content)
    if region is None:
        return None
    return content[:region[0]] + content[region[1]:]
