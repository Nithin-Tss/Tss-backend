"""
Renders a store's theme to HTML for the public storefront.

Page = layout/theme.liquid
         └ templates/<page>.liquid
             └ sections/<type>.liquid for each section, in the store's order
"""
import hashlib
import html
import json
from contextvars import ContextVar
import re
import uuid
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode, urlsplit

from liquid import DictLoader, Environment
from liquid.exceptions import LiquidError
from markupsafe import Markup, escape

from django.db.models import Avg, Count, Exists, FloatField, IntegerField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.text import slugify

from apps.catalog.models import EXTRA_FIELDS, Collection, CollectionSalesChannel, ProductCollection
from apps.catalog.services import (
    ONLINE, collection_product_ids, include_graph, published_collections, published_products, variant_options,
    walk_included,
)
from apps.commerce import tax as tax_rules
from apps.currency import storefront as fx_storefront
from apps.customers.models import Customer, CustomerAddress
from apps.orders.models import Order, OrderItem

from ..schemas import ALL_PRODUCTS_SETTINGS, CARD_CHILD_BLOCKS, FONTS, TEXT_PRESETS, custom_css_problem, GENERIC_BLOCK_TYPES, SECTIONS, THEME_SETTINGS, base_page, default_template, resolve, sanitize_embed, sanitize_html
from .. import cart as cart_data
from .. import section_sync as sync
from ..customizer import _UNSAFE as _UNSAFE_TOKEN
from ..models import BlogPost, Menu, StorePage, ThemeFile, UrlRedirect
from ..services import _editing_theme, get_store_theme, starter_files, synced_section, theme_files

from .blocks import _LazyList
from .nav import _nav, _resolve_link, currency_symbol, menu_resolver, shop_api_url, shop_url


CUSTOMER_AUTH_CSS = Markup("""<style>
body .auth-page.auth-page{display:flex;justify-content:center;align-items:center;padding:40px 0 56px;color:var(--text);font-family:var(--tss-body-font);}
body .auth-page.auth-page .page-width{width:100%;}
body .auth-page.auth-page .customer-auth{width:100%;max-width:420px;margin:0 auto;text-align:left;}
body .auth-page.auth-page .customer-card{box-sizing:border-box;width:100%;padding:32px;background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:var(--b-r);box-shadow:none;font:inherit;line-height:1.5;letter-spacing:normal;text-transform:none;}
body .auth-page.auth-page .customer-card__header{margin:0 0 22px;text-align:left;}
body .auth-page.auth-page .customer-card__header svg,body .auth-page.auth-page .customer-card__icon,body .auth-page.auth-page .customer-card__badge,body .auth-page.auth-page .auth-icon-badge{display:none!important;}
body .auth-page.auth-page .customer-card__title{margin:0 0 6px;color:var(--text);font-family:var(--tss-heading-font);font-size:clamp(24px,3vw,30px);font-weight:600;line-height:1.2;letter-spacing:normal;text-transform:none;}
body .auth-page.auth-page .customer-card__subtitle{margin:0;color:var(--muted);font:inherit;font-size:14px;}
body .auth-page.auth-page .customer-auth-tabs{display:flex;gap:22px;margin:0 0 22px;border-bottom:1px solid var(--line);}
body .auth-page.auth-page .customer-auth-tab{flex:0 0 auto;min-height:40px;margin:0;padding:8px 0;border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;color:var(--muted);font:inherit;font-size:14px;text-decoration:none;}
body .auth-page.auth-page .customer-auth-tab.is-active{border-bottom-color:var(--accent);color:var(--text);}
body .auth-page.auth-page .customer-form{display:grid;gap:16px;}
body .auth-page.auth-page .form-row{display:grid;grid-template-columns:1fr 1fr;gap:14px;}
body .auth-page.auth-page .form-group{display:grid;gap:6px;margin:0;min-width:0;}
body .auth-page.auth-page .form-group--checkbox{display:flex;align-items:center;}
body .auth-page.auth-page .form-label{color:var(--text);font:inherit;font-size:14px;font-weight:500;letter-spacing:normal;text-transform:none;}
body .auth-page.auth-page .form-label-opt{color:var(--muted);font-weight:400;}
body .auth-page.auth-page .form-input{box-sizing:border-box;display:block;width:100%;min-width:0;height:46px;margin:0;padding:0 12px;border:1px solid var(--line);border-radius:var(--b-r);background:var(--bg);box-shadow:none;color:var(--text);font:inherit;font-size:15px;font-weight:400;letter-spacing:normal;text-transform:none;}
body .auth-page.auth-page .form-input::placeholder{color:var(--muted);opacity:1;}
body .auth-page.auth-page .form-input:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-color:var(--accent);box-shadow:none;}
body .auth-page.auth-page .password-wrapper{position:relative;display:flex;align-items:center;width:100%;}
body .auth-page.auth-page .password-wrapper .form-input{padding-right:44px;}
body .auth-page.auth-page .password-toggle{position:absolute;right:6px;display:inline-flex;align-items:center;justify-content:center;width:34px;height:34px;padding:6px;border:0;border-radius:0;background:transparent;color:var(--muted);cursor:pointer;}
body .auth-page.auth-page .password-toggle:hover{background:transparent;color:var(--text);}
body .auth-page.auth-page .password-toggle:focus-visible,body .auth-page.auth-page .auth-link:focus-visible,body .auth-page.auth-page .auth-link-subtle:focus-visible,body .auth-page.auth-page .customer-auth-tab:focus-visible{outline:2px solid var(--accent);outline-offset:2px;}
body .auth-page.auth-page .checkbox-label{display:inline-flex;align-items:center;gap:8px;color:var(--text);font:inherit;font-size:14px;cursor:pointer;}
body .auth-page.auth-page .checkbox-label input[type=checkbox]{flex:none;width:16px;height:16px;margin:0;accent-color:var(--accent);cursor:pointer;}
body .auth-page.auth-page .button.customer-card__submit{display:flex;align-items:center;justify-content:center;width:100%;min-height:46px;margin:2px 0 0;padding:0 18px;border:var(--b-bw) solid var(--b-bd);border-radius:var(--b-r);background:var(--b-bg);box-shadow:none;color:var(--b-tx);font:inherit;font-weight:600;letter-spacing:normal;text-transform:none;cursor:pointer;}
body .auth-page.auth-page .button.customer-card__submit:hover{background:var(--b-hbg);border-color:var(--b-hbd);color:var(--b-htx);}
body .auth-page.auth-page .button.customer-card__submit:disabled{opacity:.6;cursor:default;}
body .auth-page.auth-page .customer-card__footer{display:grid;gap:10px;margin:22px 0 0;padding:16px 0 0;border-top:1px solid var(--line);background:transparent;color:var(--muted);font:inherit;font-size:13px;text-align:left;}
body .auth-page.auth-page .customer-card__footer p{margin:0;}
body .auth-page.auth-page .auth-link{color:var(--accent);font:inherit;font-weight:500;text-decoration:underline;text-underline-offset:2px;}
body .auth-page.auth-page .auth-link-subtle{color:var(--muted);font:inherit;font-size:13px;}
body .auth-page.auth-page .alert{display:block;margin:0 0 16px;padding:12px;border:1px solid var(--line);border-radius:var(--b-r);background:var(--soft);color:var(--text);font:inherit;font-size:14px;line-height:1.45;}
body .auth-page.auth-page .alert--error,body .auth-page.auth-page .alert--success{border-color:var(--accent);background:var(--soft);color:var(--text);}
body .auth-page.auth-page .auth-field-error{color:var(--accent)!important;font-size:13px;}
@media(max-width:520px){body .auth-page.auth-page{padding:24px 0 36px;}body .auth-page.auth-page .customer-card{padding:24px 20px;}body .auth-page.auth-page .form-row{grid-template-columns:minmax(0,1fr);gap:16px;}}
</style>""")


def _inject_auth_cart(markup, cart_session):
    """Carry the guest cart id inside storefront login/register forms so sandboxed POSTs preserve it."""
    if not cart_session:
        return markup
    hidden = f'<input type="hidden" name="cart" value="{escape(cart_session)}">'

    def add_field(match):
        form_tag = match.group(0)
        return f"{form_tag}{hidden}"

    if re.search(r"""name=["']cart["']""", markup):
        return markup
    return re.sub(
        r"""<form\b[^>]*action=["'][^"']*/account/(?:login|register)[^"']*["'][^>]*>""",
        add_field,
        markup,
        flags=re.IGNORECASE,
    )


def customer_auth_content(content, mode, cart_session=""):
    """Use the active theme variables for account pages, ignoring template-local fixed styling."""
    text = str(content)
    if "data-auth-form" in text:
        # The auth blocks (snippets/auth-*.liquid) bring their own theme-aware styles and the Sign in / Create account tabs
        return Markup(_inject_auth_cart(text, cart_session))
    markup = re.sub(r"<style\b[^>]*>.*?</style\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    if mode == "login":
        heading = re.search(r"<h1\b", markup, flags=re.IGNORECASE)
        if heading:
            before_heading = markup[:heading.start()]
            before_heading = re.sub(
                r'''<a\b(?=[^>]*\bhref=["'][^"']*/account/register(?:[/?#][^"']*)?["'])[^>]*>\s*Create\s+account\s*</a\s*>''',
                "", before_heading, count=1, flags=re.IGNORECASE | re.DOTALL,
            )
            markup = before_heading + markup[heading.start():]
    return Markup(_inject_auth_cart(markup + str(CUSTOMER_AUTH_CSS), cart_session))


class _ParsedOnceLoader(DictLoader):
    """A DictLoader that parses each template once (the source never changes under a cached environment)."""

    def __init__(self, templates):
        super().__init__(templates)
        self._parsed = {}

    def load(self, env, name, *, globals=None, context=None, **kwargs):  # noqa: A002
        # {% render %} passes the tag and the render context; they don't change which source is loaded
        template = self._parsed.get(name)
        if template is None:
            template = self._parsed[name] = super().load(env, name, globals=globals, context=context, **kwargs)
        return template


_ENVIRONMENTS = {}


_ENVIRONMENTS_MAX = 64


def _environment(files, base_url, currency, overrides=None):
    loader = {}
    for path, content in files.items():
        loader[path] = content
        # Snippets can be rendered by name: {% render 'product-card' %}
        if path.startswith("snippets/") and path.endswith(".liquid"):
            loader[path[len("snippets/"):-len(".liquid")]] = content
    # e.g. the footer snippet name pointing at the synced footer section's output
    loader.update(overrides or {})

    digest = hashlib.sha1()
    for path in sorted(loader):
        digest.update(f"{path}|{loader[path]}|".encode("utf-8"))
    key = (digest.hexdigest(), base_url, currency)
    cached = _ENVIRONMENTS.get(key)
    if cached is not None:
        return cached

    env = Environment(loader=_ParsedOnceLoader(loader), autoescape=True)

    def money(value):
        if value is None or value == "":
            return ""
        display = fx_storefront.current()  # set per request when the store has multi-currency on
        if display is not None:
            return display.format_major(value)
        return f"{currency}{Decimal(str(value)):,.2f}"

    def link(value):
        return _resolve_link(base_url, value)

    env.filters["money"] = money
    env.filters["link"] = link
    if len(_ENVIRONMENTS) >= _ENVIRONMENTS_MAX:
        _ENVIRONMENTS.pop(next(iter(_ENVIRONMENTS)), None)
    _ENVIRONMENTS[key] = env
    return env


def _env_key(files, base_url, currency):
    """What a compiled section depends on besides its own file: the snippets it can render."""
    snippets = sorted((p, hashlib.sha256(c.encode("utf-8")).hexdigest()) for p, c in files.items() if p.startswith("snippets/"))
    return hashlib.sha256(json.dumps([base_url, currency, snippets]).encode("utf-8")).hexdigest()


def _synced_html(store, store_theme, name, section, data, env, env_key, context, editor, wishlist_installed=True):
    raw = (data.get("sections") or {}).get(name)
    if name == "header":
        # Links from Admin > Menus fill the navbar while the header has no menu links of its own
        values = raw if raw is not None else section["values"]
        blocks = list(values.get("blocks") or [])
        # Suppress stale or hand-edited duplicate Search entries while the upgrade
        # cleans up their saved values.
        unique_blocks, seen_search = [], False
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "search":
                if seen_search:
                    continue
                seen_search = True
            unique_blocks.append(block)
        if unique_blocks != blocks:
            values = dict(values, blocks=unique_blocks)
            raw = values
        has_custom_links = any(b.get("type") == "link" and not b.get("hidden") for b in blocks)
        context["has_custom_links"] = has_custom_links
        if not has_custom_links and context.get("menu_links"):
            link = [{"type": "link", "settings": {"label": m["label"], "url": m["raw"]}} for m in context["menu_links"]]
            raw = dict(values, blocks=link + unique_blocks)
    values = raw if raw is not None else section["values"]
    if name == "header" and not wishlist_installed:
        # The "wishlist" app: the header's own "Wishlist icon" block stays saved, just hidden while uninstalled
        kept = [b for b in (values.get("blocks") or []) if not (isinstance(b, dict) and b.get("type") == "wishlist")]
        if kept != (values.get("blocks") or []):
            values = dict(values, blocks=kept)
    return sync.render_section(
        name, theme_id=store_theme.theme_id, content=section["content"],
        values=values, env=env, env_key=env_key,
        context=context, editor=editor, link=lambda url: _resolve_link(shop_url(store), url),
        menus=menu_resolver(store, shop_url(store)),
    )


def _template_slots(content, page):
    """The page template with its {% section %} lines as slots, or None (not a synced template)."""
    synced = [name for name, config in sync.SYNCED_TEMPLATES.items() if config["page"] == page]
    if not synced or content is None or sync.is_legacy_template(content):
        return None
    try:
        return sync.template_markup(content, sync.template_tags(content))
    except sync.SectionCodeError:
        return None  # unreadable lines (saving refuses them): show the sections the usual way


def _fill_slots(rendered, order, pieces, visible, styles, scripts):
    """
    Each slot takes the next section of the page's order (a hidden one leaves it empty), so the
    page shows the order being edited even before the file is saved. Sections without a slot
    (more sections than lines, or the empty page's default sections) follow the last one.
    """
    queue = list(order)
    placed = set()

    def fill(_match):
        if not queue:
            return ""
        sid = queue.pop(0)
        placed.add(sid)
        return pieces.get(sid, "")

    body = re.sub(re.escape(sync.SLOT), fill, rendered)
    rest = "\n".join(pieces[sid] for sid in visible if sid in pieces and sid not in placed)
    return "\n".join(part for part in (styles, body, rest, scripts) if part)


def render_synced_section_fast(store, name, custom_data):
    """
    One synced section only (the customizer's live preview while editing it):
    a single database read for its code, and its compiled template from the cache.
    Returns None when it can't be done this way (the caller renders it the full way).
    """
    path = sync.SYNCED_SECTIONS[name]["path"]
    files = ThemeFile.objects.filter(file_path=path, theme__store_assignments__store=store)
    editing = _editing_theme.get()
    if editing:
        files = files.filter(theme_id=editing)  # the draft being edited
    else:
        files = files.filter(theme__store_assignments__is_active=True)
    row = files.values("theme_id", "content").first()
    if row is None:
        return None
    data = resolve(custom_data)
    settings = data["settings"]
    settings["currency_symbol"] = currency_symbol(store, settings["currency_symbol"])
    base_url = shop_url(store)
    env = _environment({}, base_url, settings["currency_symbol"])
    context = {
        "shop": {"name": store.store_name, "url": base_url, "api_url": shop_api_url(store)},
        "settings": settings,
        "template": "index",
        "customer_logged_in": False,
        "show_sign_in_links": bool(getattr(store, "show_sign_in_links", True)),
    }
    if "collections" in sync.SYNCED_SECTIONS[name]["context"]:
        context["collections"] = _LazyList(lambda: _nav(store, base_url))
    try:
        return sync.render_section(
            name, theme_id=row["theme_id"], content=row["content"], values=(data.get("sections") or {}).get(name) or {},
            env=env, env_key=("fast", base_url, settings["currency_symbol"]),
            context=context, editor=True, link=lambda url: _resolve_link(base_url, url),
            menus=menu_resolver(store, base_url),
        )
    except Exception:  # e.g. it renders a snippet: the full way has them
        sync.invalidate(row["theme_id"], path)
        return None

