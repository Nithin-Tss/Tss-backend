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

from .content import _date_text
from .engine import _environment
from .nav import currency_symbol, shop_api_url, shop_url


def render_cart_html(store, data, opts):
    """The cart's lines and totals as HTML (the drawer's body, and the cart page), from snippets/cart.liquid."""
    store_theme = get_store_theme(store)
    files = theme_files(store_theme)
    base_url = shop_url(store)
    currency = currency_symbol(store, resolve(store_theme.custom_data)["settings"]["currency_symbol"])
    env = _environment(files, base_url, currency)
    return env.from_string("{% render 'cart', mode: 'lines', cart: cart, settings: opts %}").render(
        shop={"name": store.store_name, "url": base_url, "api_url": shop_api_url(store)}, cart=data, opts=opts,
    )


def _customer_drop(customer, user, store, base_url):
    """A customer drop for Liquid: name, email, phone, addresses, orders."""
    if customer is None:
        return None
    addresses = list(CustomerAddress.objects.filter(customer=customer).order_by("-is_default", "-created_at"))
    orders_qs = Order.objects.filter(store=store, customer=customer).prefetch_related("items", "items__product").order_by("-created_at")

    def format_address(addr):
        return {
            "id": str(addr.pk),
            "address_type": addr.address_type,
            "first_name": addr.first_name or "",
            "last_name": addr.last_name or "",
            "name": f"{addr.first_name or ''} {addr.last_name or ''}".strip(),
            "company": addr.company or "",
            "address1": addr.address_line_1,
            "address2": addr.address_line_2 or "",
            "city": addr.city,
            "state": addr.state,
            "postal_code": addr.postal_code,
            "country": addr.country,
            "phone": addr.phone or "",
            "is_default": addr.is_default,
        }

    def format_order(ord_obj):
        items = []
        for itm in ord_obj.items.all():
            items.append({
                "id": str(itm.pk),
                "title": itm.product.title if itm.product else "Product",
                "quantity": itm.quantity,
                "price": itm.unit_price,
                "total_price": itm.total,
                "product_url": f"{base_url}/products/{itm.product.pk}" if itm.product else "#",
            })
        return {
            "id": str(ord_obj.pk),
            "order_number": ord_obj.order_number,
            "created_at": ord_obj.created_at,
            "date": _date_text(ord_obj.created_at),
            "status": ord_obj.status,
            "fulfillment_status": ord_obj.fulfillment_status,
            "total": ord_obj.total,
            "items": items,
            "items_count": sum(i["quantity"] for i in items),
        }

    addr_drops = [format_address(a) for a in addresses]
    default_addr = next((a for a in addr_drops if a["is_default"]), addr_drops[0] if addr_drops else None)
    order_drops = [format_order(o) for o in orders_qs]

    return {
        "id": str(customer.pk),
        "name": f"{customer.first_name or ''} {customer.last_name or ''}".strip() or "Customer",
        "first_name": customer.first_name or "",
        "last_name": customer.last_name or "",
        "email": customer.email,
        "phone": (user.phone if user else "") or "",
        "addresses": addr_drops,
        "addresses_count": len(addr_drops),
        "default_address": default_addr,
        "orders": order_drops,
        "orders_count": len(order_drops),
    }


_STORE_COUNTRY_BY_CURRENCY = {
    "INR": ("India", "+91"),
    "AUD": ("Australia", "+61"),
    "USD": ("United States", "+1"),
    "GBP": ("United Kingdom", "+44"),
    "CAD": ("Canada", "+1"),
    "NZD": ("New Zealand", "+64"),
    "SGD": ("Singapore", "+65"),
    "AED": ("United Arab Emirates", "+971"),
}


def _sample_customer_drop(base_url):
    """Realistic customer data for the theme customizer preview."""
    sample_address = {
        "id": "sample-addr-1",
        "address_type": "shipping",
        "first_name": "Jane",
        "last_name": "Doe",
        "name": "Jane Doe",
        "company": "",
        "address1": "123 Market Street",
        "address2": "Suite 400",
        "city": "Sydney",
        "state": "NSW",
        "postal_code": "2000",
        "country": "Australia",
        "phone": "+61 400 000 000",
        "is_default": True,
    }
    sample_orders = [
        {
            "id": "sample-order-1",
            "order_number": "#1001",
            "created_at": timezone.now(),
            "date": _date_text(timezone.now()),
            "status": "paid",
            "fulfillment_status": "fulfilled",
            "total": Decimal("145.00"),
            "items": [
                {
                    "id": "sample-item-1",
                    "title": "Signature Canvas Tote",
                    "quantity": 1,
                    "price": Decimal("85.00"),
                    "total_price": Decimal("85.00"),
                    "product_url": "#",
                },
                {
                    "id": "sample-item-2",
                    "title": "Minimalist Water Bottle",
                    "quantity": 1,
                    "price": Decimal("60.00"),
                    "total_price": Decimal("60.00"),
                    "product_url": "#",
                },
            ],
            "items_count": 2,
        }
    ]
    return {
        "id": "sample-customer",
        # Preview-only account data: forms (checkout) must never pre-fill from it
        "is_sample": True,
        "name": "Jane Doe",
        "first_name": "Jane",
        "last_name": "Doe",
        "email": "jane.doe@example.com",
        "phone": "+61 400 000 000",
        "addresses": [sample_address],
        "addresses_count": 1,
        "default_address": sample_address,
        "orders": sample_orders,
        "orders_count": 1,
    }


CUSTOMER_LINK_SCRIPT = r"""<script>
(function () {
  // The page is sandboxed and may not send the sign-in cookie: carry the signed-in token in the store's own links and forms
  var token = %(token)s, base = %(base)s, here = new URL(location.href);
  function ours(url) {
    try {
      var u = new URL(url, here);
      return u.origin === here.origin && (u.pathname === base || u.pathname.indexOf(base + "/") === 0) ? u : null;
    } catch (e) { return null; }
  }
  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("a[href]");
    if (!link) return;
    var href = link.getAttribute("href");
    if (href.charAt(0) === "#") return;
    var u = ours(href);
    if (!u || u.searchParams.has("ct") || /\/account\/logout\/?$/.test(u.pathname)) return;
    u.searchParams.set("ct", token);
    link.setAttribute("href", u.pathname + u.search + u.hash);
  }, true);
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || !form.getAttribute || (form.method || "get").toLowerCase() !== "post") return;
    var u = ours(form.getAttribute("action") || here.href);
    if (!u || form.querySelector('input[name="ct"]')) return;
    var input = document.createElement("input");
    input.type = "hidden"; input.name = "ct"; input.value = token;
    form.appendChild(input);
  }, true);
  try {
    if (here.searchParams.has("ct")) {
      here.searchParams.delete("ct");
      history.replaceState(null, "", here.pathname + here.search + here.hash);
    }
  } catch (e) { /* keep the token in the address bar */ }
})();
</script>"""


GUEST_CART_LINK_SCRIPT = r"""<script>
(function () {
  // Preserve the guest cart session across login/register navigation and form submits inside the sandbox
  var cartId = %(cart)s, base = %(base)s, here = new URL(location.href);
  function authUrl(url) {
    try {
      var u = new URL(url, here);
      var prefix = base === "/" ? "" : base;
      if (u.origin !== here.origin) return null;
      if (prefix && u.pathname.indexOf(prefix + "/") !== 0) return null;
      return /\/account\/(?:login|register)\/?$/.test(u.pathname) ? u : null;
    } catch (e) { return null; }
  }
  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("a[href]");
    if (!link) return;
    var u = authUrl(link.getAttribute("href"));
    if (!u || u.searchParams.has("cart")) return;
    u.searchParams.set("cart", cartId);
    link.setAttribute("href", u.pathname + u.search + u.hash);
  }, true);
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || !form.getAttribute || (form.method || "get").toLowerCase() !== "post") return;
    var u = authUrl(form.getAttribute("action") || here.href);
    if (!u || form.querySelector('input[name="cart"]')) return;
    var input = document.createElement("input");
    input.type = "hidden"; input.name = "cart"; input.value = cartId;
    form.appendChild(input);
  }, true);
})();
</script>"""


def _append_body_script(html, script):
    index = html.lower().rfind("</body>")
    return html + script if index < 0 else html[:index] + script + html[index:]


def _with_customer_link(html, token, base_url):
    """A signed-in shopper's token goes along in links and forms (see CUSTOMER_LINK_SCRIPT)."""
    script = CUSTOMER_LINK_SCRIPT % {
        "token": json.dumps(token).replace("</", "<\\/"),
        "base": json.dumps(base_url).replace("</", "<\\/"),
    }
    return _append_body_script(html, script)


def _with_guest_cart_link(html, cart_id, base_url):
    """Carry the guest cart session id into storefront login/register transitions."""
    script = GUEST_CART_LINK_SCRIPT % {
        "cart": json.dumps(cart_id).replace("</", "<\\/"),
        "base": json.dumps(base_url).replace("</", "<\\/"),
    }
    return _append_body_script(html, script)

