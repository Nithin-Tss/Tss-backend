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

from .blocks import SOCIAL_NAMES
from .catalog import collection_url


STOCK_JS = Markup("""<script>
(function () {
  function getStockConfig(sec) {
    var cfgEl = sec ? sec.querySelector("[data-stock-config]") : null;
    if (cfgEl) {
      return {
        disable_out_of_stock: cfgEl.getAttribute("data-disable-oos") !== "false",
        sold_out_label: cfgEl.getAttribute("data-sold-out-label") || "Sold out"
      };
    }
    var globalEl = document.getElementById("tss-stock-config");
    if (globalEl && globalEl.textContent) {
      try {
        var parsed = JSON.parse(globalEl.textContent);
        return {
          disable_out_of_stock: parsed.disable_out_of_stock !== false,
          sold_out_label: parsed.sold_out_label || "Sold out"
        };
      } catch (e) {}
    }
    return { disable_out_of_stock: true, sold_out_label: "Sold out" };
  }

  function syncFormStock(form) {
    if (!form) return;
    var sec = form.closest("[data-tss-" + "section]") || form.closest("section") || document;
    var config = getStockConfig(sec);
    var add = form.querySelector("[data-add]");
    if (!add) return;
    var qty = form.querySelector("[data-quantity]");

    var select = form.querySelector("select[data-variant], select[name='variant']");
    var isOut = false;
    var avail = 99;

    if (select && select.selectedOptions && select.selectedOptions[0]) {
      var opt = select.selectedOptions[0];
      var availAttr = opt.getAttribute("data-variant-available");
      avail = availAttr != null ? Number(availAttr) : 0;
      var contAttr = opt.getAttribute("data-variant-continue");
      var cont = contAttr === "true";
      isOut = (avail <= 0) && !cont;
    } else {
      if (add.hasAttribute("data-sold-out-initial") || add.disabled || add.getAttribute("data-sold-out") === add.textContent.trim()) {
        isOut = true;
      }
    }

    if (config.disable_out_of_stock) {
      if (isOut) {
        add.disabled = true;
        add.setAttribute("aria-disabled", "true");
        add.classList.add("button--disabled");
        var soldOutText = add.getAttribute("data-sold-out") || config.sold_out_label || "Sold out";
        if (add.textContent !== soldOutText) {
          add.textContent = soldOutText;
        }
        if (qty) qty.disabled = true;
      } else {
        add.disabled = false;
        add.removeAttribute("aria-disabled");
        add.classList.remove("button--disabled");
        var labelText = add.getAttribute("data-label") || "Add to cart";
        if (add.textContent !== labelText) {
          add.textContent = labelText;
        }
        if (qty) {
          qty.disabled = false;
          qty.max = (avail > 0 && avail < 99) ? avail : 99;
        }
      }
    } else {
      add.disabled = false;
      add.removeAttribute("aria-disabled");
      add.classList.remove("button--disabled");
      if (qty) qty.disabled = false;
    }
  }

  function initStock() {
    document.querySelectorAll("form[data-cart-add]").forEach(function (form) {
      var add = form.querySelector("[data-add]");
      if (add && add.disabled) {
        add.setAttribute("data-sold-out-initial", "true");
      }
      syncFormStock(form);
    });

    var globalCfg = getStockConfig(null);
    document.querySelectorAll(".product-card__cta[data-sold-out]").forEach(function (cta) {
      if (globalCfg.disable_out_of_stock) {
        cta.setAttribute("aria-disabled", "true");
        cta.classList.add("button--disabled");
      } else {
        cta.removeAttribute("aria-disabled");
        cta.classList.remove("button--disabled");
      }
    });
  }

  document.addEventListener("change", function (e) {
    var select = e.target && e.target.closest && e.target.closest("select[data-variant], select[name='variant']");
    if (select) {
      var form = select.closest("form[data-cart-add]") || select.closest("form");
      if (form) syncFormStock(form);
    }
  });

  document.addEventListener("click", function (e) {
    var tier = e.target && e.target.closest && e.target.closest(".product__tier");
    if (tier) {
      var sec = tier.closest("section") || document;
      var select = sec.querySelector("select[data-variant], select[name='variant']");
      if (select) {
        setTimeout(function () {
          var form = select.closest("form[data-cart-add]") || select.closest("form");
          if (form) syncFormStock(form);
        }, 0);
      }
    }
  });

  document.addEventListener("submit", function (e) {
    var form = e.target && e.target.closest && e.target.closest("form[data-cart-add]");
    if (!form) return;
    var add = form.querySelector("[data-add]");
    if (add && (add.disabled || add.getAttribute("aria-disabled") === "true" || add.classList.contains("button--disabled"))) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return false;
    }
  }, true);

  document.addEventListener("click", function (e) {
    var btn = e.target && e.target.closest && e.target.closest("[data-add], [data-card-add], .product-card__cta[data-sold-out]");
    if (!btn) return;
    if (btn.disabled || btn.getAttribute("aria-disabled") === "true" || btn.classList.contains("button--disabled")) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return false;
    }
  }, true);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initStock);
  } else {
    initStock();
  }

  if (typeof MutationObserver !== "undefined") {
    var timer = null;
    var observer = new MutationObserver(function () {
      if (timer) clearTimeout(timer);
      timer = setTimeout(initStock, 40);
    });
    if (document.body) {
      observer.observe(document.body, { childList: true, subtree: true });
    }
  }

  if (window.addEventListener) {
    window.addEventListener("message", function (event) {
      if (event.data && typeof event.data === "object") {
        if (event.data.type === "section:load" || event.data.type === "settings:change" || (event.data.source && event.data.source.indexOf("editor") !== -1)) {
          setTimeout(initStock, 50);
        }
      }
    });
  }
})();
</script>""")


def shop_url(store):
    return f"/s/{store.store_slug}"


def shop_api_url(store):
    """Where the theme's scripts reach the store's JSON endpoints ({{ shop.api_url }}/cart/add, ...): see storefront_api_urls."""
    return f"/api/v1/storefront/{store.store_slug}"


def _resolve_link(base_url, value):
    """Store-relative links ("/collections/all") point inside this store."""
    value = str(value or "")
    return base_url + value if value.startswith("/") and not value.startswith("//") else value


def _menu_lines(text):
    """[(label, url)] from "Label | /page" lines (already validated by the menu setting)."""
    lines = []
    for line in str(text or "").splitlines():
        label, _, url = line.partition("|")
        label, url = label.strip(), url.strip()
        if label and not url:  # a bare link is its own label
            url = label
        if label and url:
            lines.append((label, url))
    return lines


def _menu_links(text, base_url, dead=()):
    """[{"label", "url"}] from "Label | /page" lines, without the links in `dead`."""
    return [
        {"label": label, "url": _resolve_link(base_url, url)} for label, url in _menu_lines(text) if url not in dead
    ]


def redirect_forms(store, path):
    """(the plain path, every way a redirect from `path` may have been saved): with or without /s/<store> and a final /."""
    base = shop_url(store)
    relative = path[len(base):] if path.startswith(base) else path
    plain = "/" + relative.strip("/")
    forms = {plain} if plain == "/" else {plain, plain + "/"}
    return plain, sorted(forms | {base + f for f in forms})


_PRODUCT_LINK = re.compile(r"^/products/([^/?#]+)/?(?:[?#].*)?$")


_COLLECTION_LINK = re.compile(r"^/collections/([^/?#]+)/?(?:[?#].*)?$")


def dead_menu_urls(store, urls):
    """
    The links among `urls` (as saved in a menu) that go to a product or collection of this store that shoppers
    can't open: deleted, Draft, Archived or off the Online Store. A link whose address has a redirect in this store
    is not dead: following it still ends at a page. Other links are never judged. Two queries for any number of
    links, three when some of them are dead.
    """
    base = shop_url(store)
    products, collections = {}, {}
    for url in set(urls):
        path = str(url or "").strip()
        path = path[len(base):] if path.startswith(base + "/") else path
        found = _PRODUCT_LINK.match(path)
        if found:
            products[url] = found.group(1)
            continue
        found = _COLLECTION_LINK.match(path)
        if found and found.group(1) not in ("all", "promotions"):  # the built-in pages are always there
            collections[url] = found.group(1)

    def as_uuid(value):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None

    dead = set()
    ids = {as_uuid(v) for v in products.values()} - {None}
    live = set(published_products(store).prefetch_related(None).filter(pk__in=ids).values_list("pk", flat=True)) if ids else set()
    dead.update(url for url, value in products.items() if as_uuid(value) not in live)

    if collections:
        ids = {as_uuid(v) for v in collections.values()} - {None}
        handles = {v for v in collections.values() if as_uuid(v) is None}
        rows = list(
            published_collections(store).filter(Q(pk__in=ids) | Q(handle__in=handles)).values_list("pk", "handle")
        )
        live_ids, live_handles = {pk for pk, _ in rows}, {handle for _, handle in rows}
        for url, value in collections.items():
            number = as_uuid(value)
            if (number not in live_ids) if number is not None else (value not in live_handles):
                dead.add(url)

    if dead:
        by_form = {}
        for url in dead:
            path = str(url or "").strip()
            path = path[len(base):] if path.startswith(base + "/") else path
            for form in redirect_forms(store, urlsplit(path).path)[1]:
                by_form.setdefault(form, set()).add(url)
        for form in UrlRedirect.objects.filter(store=store, path__in=list(by_form)).values_list("path", flat=True):
            dead -= by_form[form]
    return dead


def menu_resolver(store, base_url):
    """
    menus(ref) for a synced section's menu picker: [{"label", "url"}] from the menu of Admin > Menus whose id
    or handle is `ref`. It lists the menu's top-level links; a heading with no link of its own lists its
    sub-links in its place. Links to products and collections that shoppers can't open are left out.
    Read on every render, so the section follows the menu when it changes. [] for an unknown menu.
    """
    found = {}

    def resolve_menu(ref):
        ref = str(ref or "").strip()
        if ref in found:
            return found[ref]
        menus = Menu.objects.filter(store=store).prefetch_related("items")
        try:
            menu = menus.filter(pk=uuid.UUID(ref)).first()
        except ValueError:
            menu = menus.filter(handle=ref).first()
        links = []
        if menu is not None:
            items = list(menu.items.all())
            dead = dead_menu_urls(store, [i.url for i in items if i.url])
            by_parent = {}
            for item in sorted(items, key=lambda i: (i.order, i.created_at)):
                by_parent.setdefault(item.parent_id, []).append(item)

            def live(item):
                return bool(item.title and item.url and item.url not in dead)

            for top in by_parent.get(None, []):
                shown = [top] if live(top) else [c for c in by_parent.get(top.id, []) if live(c)]
                links.extend({"label": i.title, "url": _resolve_link(base_url, i.url)} for i in shown)
        found[ref] = links
        return links

    return resolve_menu


NAVBAR_MENU_HANDLES = ("main-menu", "header", "navbar", "main")


NOT_NAVBAR = ("footer", "account")


def navbar_menu_links(store, base_url):
    """
    [{"label", "url", ...}] from the store's navbar menu in Admin > Menus, [] when it has none.
    The menu is the one with handle main-menu/header/navbar/main, else the oldest that is not a
    footer or account menu. Supports 3-level menu hierarchy (main links, columns, sublinks),
    mega menus, badges, and promotional banners.
    """
    menus = list(Menu.objects.filter(store=store).prefetch_related("items").order_by("created_at"))
    menu = next((m for h in NAVBAR_MENU_HANDLES for m in menus if m.handle == h), None) or next(
        (m for m in menus if not any(w in f"{m.name} {m.handle}".lower() for w in NOT_NAVBAR)), None
    )
    if menu is None:
        return []

    all_items = list(menu.items.all())
    urls_to_check = [i.url for i in all_items if i.url]
    urls_to_check += [i.promo_url for i in all_items if getattr(i, "promo_url", None)]
    dead = dead_menu_urls(store, urls_to_check)

    by_parent = {}
    for item in all_items:
        by_parent.setdefault(item.parent_id, []).append(item)
    for pid in by_parent:
        by_parent[pid].sort(key=lambda i: (i.order, i.created_at))

    top_items = by_parent.get(None, [])
    result = []
    for top in top_items:
        if not top.title:
            continue
        children_l2 = by_parent.get(top.id, [])
        top_url_dead = top.url in dead
        if (top_url_dead or not top.url) and not children_l2:
            continue

        top_url = "" if top_url_dead else _resolve_link(base_url, top.url)
        top_raw = "" if top_url_dead else (top.url or "")

        columns = []
        for l2 in children_l2:
            if not l2.title:
                continue
            children_l3 = by_parent.get(l2.id, [])
            l2_url_dead = l2.url in dead
            if (l2_url_dead or not l2.url) and not children_l3:
                continue

            l2_url = "" if l2_url_dead else _resolve_link(base_url, l2.url)
            l2_raw = "" if l2_url_dead else (l2.url or "")

            links = []
            for l3 in children_l3:
                if not l3.title or l3.url in dead:
                    continue
                links.append({
                    "id": l3.id,
                    "label": l3.title,
                    "url": _resolve_link(base_url, l3.url),
                    "raw": l3.url,
                    "badge": l3.badge or "",
                })

            columns.append({
                "id": l2.id,
                "label": l2.title,
                "url": l2_url,
                "raw": l2_raw,
                "badge": l2.badge or "",
                "links": links,
            })

        has_promo = bool(top.promo_image or top.promo_title or top.promo_subtitle)
        promo = None
        if has_promo:
            promo_url = top.promo_url or ""
            resolved_promo_url = "" if promo_url in dead else _resolve_link(base_url, promo_url)
            promo = {
                "image": top.promo_image or "",
                "title": top.promo_title or "",
                "subtitle": top.promo_subtitle or "",
                "url": resolved_promo_url,
                "raw_url": promo_url,
            }

        is_mega = bool(top.is_mega)
        has_dropdown = len(columns) > 0
        result.append({
            "id": top.id,
            "label": top.title,
            "url": top_url,
            "raw": top_raw,
            "badge": top.badge or "",
            "is_mega": is_mega,
            "has_dropdown": has_dropdown,
            "columns": columns,
            "promo": promo,
        })
    return result


def layout_data(settings, base_url, nav, menu_links=None, dead=()):
    """Header links, footer links and footer social links for layout/theme.liquid."""
    header = _menu_links(settings.get("header_menu"), base_url, dead) or list(menu_links or [])
    if not header:
        header = [{"label": "Home", "url": f"{base_url}/"}, {"label": "Shop all", "url": f"{base_url}/collections/all"}]
        # The automatic list: collections with something to buy in them
        filled = [c for c in nav if c.get("has_products", True)]
        header += [{"label": c["name"], "url": c["url"]} for c in filled[: int(settings.get("header_collections") or 0)]]

    footer = _menu_links(settings.get("footer_menu"), base_url, dead) or [
        {"label": "Home", "url": f"{base_url}/"},
        {"label": "Shop all", "url": f"{base_url}/collections/all"},
    ]
    social = [
        {"name": name, "url": settings[f"footer_{key}"]}
        for key, name in SOCIAL_NAMES.items()
        if settings.get(f"footer_{key}")
    ]
    return {"header_links": header, "footer_links": footer, "footer_social": social}


DEFAULT_CURRENCY_SYMBOL = THEME_SETTINGS["currency_symbol"]["default"]  # what the theme setting holds until changed


CURRENCY_SYMBOLS = {
    "INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥", "KRW": "₩", "AUD": "A$", "CAD": "C$",
    "NZD": "NZ$", "SGD": "S$", "HKD": "HK$", "MXN": "MX$", "BRL": "R$", "ZAR": "R", "AED": "AED ", "SAR": "SAR ",
    "RUB": "₽", "TRY": "₺", "THB": "฿", "PHP": "₱", "VND": "₫", "NGN": "₦", "ILS": "₪", "PLN": "zł ",
}


def currency_symbol(store, theme_symbol):
    """
    The symbol prices are shown with. It follows the store's currency. The theme's "Currency symbol" setting
    wins only when the owner changed it from its default, so existing stores look the same.
    """
    if theme_symbol and theme_symbol != DEFAULT_CURRENCY_SYMBOL:
        return theme_symbol
    code = (store.currency or "").strip().upper()
    return CURRENCY_SYMBOLS.get(code, f"{code} " if code else DEFAULT_CURRENCY_SYMBOL)


def _nav(store, base_url):
    """
    The store's published collections that have at least one published product in them (one query; one more only
    when a collection includes others). This is the `collections` the header's automatic menu lists; a menu the
    owner built is not affected by it.
    """
    filled = ProductCollection.objects.filter(
        collection=OuterRef("pk"), product__in=published_products(store).prefetch_related(None).order_by().values("pk")
    )
    published =list(published_collections(store).annotate(own_products=Exists(filled)))
    # A collection that includes others is also filled when one of them is (a second query, only then)
    unfilled = [c for c in published if not c.own_products and c.include_collections]
    reached, with_products = {}, set()
    if unfilled:
        graph = include_graph(store.pk)
        reached = {c.pk: walk_included(c.pk, c.include_collections, graph) for c in unfilled}
        with_products = {
            str(pk) for pk in ProductCollection.objects.filter(
                collection__store=store, collection_id__in={i for ids in reached.values() for i in ids},
                product__in=published_products(store).prefetch_related(None).order_by().values("pk"),
            ).values_list("collection_id", flat=True).distinct()
        }
    shown = [
        c for c in published
        if c.own_products or any(i in with_products for i in reached.get(c.pk, ()))
    ]
    return [
        {"name": c.name, "url": collection_url(base_url, c), "has_products": True}
        for c in shown[:20]
    ]

