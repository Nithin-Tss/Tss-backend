import copy
import json
import re
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt

from markupsafe import escape

from rest_framework import status

from apps.commerce import services as commerce_services
from apps.core.tokens import PASSWORD_CLAIM, fingerprint_matches, password_fingerprint
from apps.currency import storefront as fx_storefront
from apps.customers import services as customer_services
from apps.customers.models import Customer, CustomerAddress
from apps.identity import lockout
from apps.tenancy.models import Store

from .. import cart as cart_data, privacy
from ..rendering import render_page, shop_api_url, shop_url
from ..services import get_store_theme
from .admin_bar import _admin_visit, _with_admin_bar

CUSTOMER_COOKIE_PREFIX = "tss_cust_"
CUSTOMER_COOKIE_AGE = 30 * 24 * 60 * 60  # 30 days
CUSTOMER_SALT = "tss_storefront_cust_session_v1"
CUSTOMER_LINK_PARAM = "ct"
CUSTOMER_LINK_AGE = 24 * 60 * 60  # the token a page passes along in its links and forms


def customer_cookie_name(store):
    return f"{CUSTOMER_COOKIE_PREFIX}{store.store_slug}"


def get_storefront_customer(store, request):
    """
    Returns (customer, user) if a customer session is active for this store, else (None, None).
    """
    # The storefront is sandboxed, so its form posts and frames often cannot send the cookie: the page then
    # carries a short-lived signed token in the link (?ct=) or the form (ct), like the cart id
    sources = (
        (request.COOKIES.get(customer_cookie_name(store)) or request.headers.get("X-Customer-Token"), CUSTOMER_COOKIE_AGE),
        (request.GET.get(CUSTOMER_LINK_PARAM) or request.POST.get(CUSTOMER_LINK_PARAM), CUSTOMER_LINK_AGE),
    )
    user = None
    for token, max_age in sources:
        if not token:
            continue
        try:
            data = signing.loads(token, salt=CUSTOMER_SALT, max_age=max_age)
            if data.get("store_id") == str(store.pk):
                user = get_user_model().objects.filter(pk=data.get("user_id")).first()
                # A token from before the last password change (or without the fingerprint) is dead
                if user is not None and not fingerprint_matches(user, data):
                    user = None
        except Exception:
            user = None
        if user is not None:
            break

    if user is None:
        return None, None

    # Known only by the link's 24-hour token: the browser refused or lost the cookie (the login form is a
    # cross-site POST from the sandboxed page). The page's response gives it again (see _restore_customer_cookie).
    if max_age == CUSTOMER_LINK_AGE:
        request._customer_cookie_user = user

    customer = Customer.objects.filter(store=store, email__iexact=user.email).first()
    if customer is None:
        try:
            customer = Customer.objects.create(
                store=store,
                email=user.email,
                first_name=user.first_name,
                last_name=user.last_name,
                email_subscription_status="not_subscribed",
            )
        except IntegrityError:
            customer = Customer.objects.filter(store=store, email__iexact=user.email).first()
    return customer, user


def customer_link_token(store, user):
    return signing.dumps(
        {"user_id": str(user.pk), "store_id": str(store.pk), PASSWORD_CLAIM: password_fingerprint(user)},
        salt=CUSTOMER_SALT,
    )


def signed_in_url(store, user, url):
    """url with the signed-in customer's token, so the next page knows them without the cookie."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != CUSTOMER_LINK_PARAM]
    query.append((CUSTOMER_LINK_PARAM, customer_link_token(store, user)))
    return urlunsplit(parts._replace(query=urlencode(query)))


ACCOUNT_NOTICES = {
    "profile_saved": "Your details were saved.",
    "address_added": "Address saved.",
    "address_exists": "That address is already in your address book.",
    "address_updated": "Address updated.",
    "address_deleted": "Address deleted.",
    "address_default": "Default address updated.",
}
ACCOUNT_ERRORS = {
    "phone_invalid": "Enter a 10-digit mobile number, using numbers only.",
}
MOBILE_NUMBER = re.compile(r"[0-9]{10}")  # exactly 10 digits: no letters, spaces or symbols


def _account_redirect(store, request, user, notice=None):
    """Back to the account page; a customer who came in by token (no cookie) keeps it."""
    url = f"{shop_url(store)}/account"
    if notice in ACCOUNT_NOTICES:
        url += f"?notice={notice}"
    elif notice in ACCOUNT_ERRORS:
        url += f"?error={notice}"
    if user is not None and (request.GET.get(CUSTOMER_LINK_PARAM) or request.POST.get(CUSTOMER_LINK_PARAM)):
        url = signed_in_url(store, user, url)
    return HttpResponseRedirect(url)


def _sync_customer_location(customer):
    """The customer's city, state and country follow their default address (what the admin Customers list shows)."""
    addr = (
        CustomerAddress.objects.filter(customer=customer).order_by("-is_default", "-created_at").first()
    )
    values = {"city": addr.city, "state": addr.state, "country": addr.country} if addr else {"city": None, "state": None, "country": None}
    if any(getattr(customer, k) != v for k, v in values.items()):
        for k, v in values.items():
            setattr(customer, k, v)
        customer.save(update_fields=[*values, "updated_at"])


def _same_address(first, second):
    return all((x or "").strip().lower() == (y or "").strip().lower() for x, y in zip(first, second))


def _cookie_secure(request=None):
    return request.is_secure() if request is not None else (not settings.DEBUG)


def set_storefront_customer_cookie(response, store, user, request=None):
    token = customer_link_token(store, user)
    response.set_cookie(
        customer_cookie_name(store),
        token,
        max_age=CUSTOMER_COOKIE_AGE,
        path=f"{shop_url(store)}/",
        httponly=True,
        samesite="Lax",
        secure=_cookie_secure(request),
    )
    return token


def clear_storefront_customer_cookie(response, store):
    response.delete_cookie(customer_cookie_name(store), path=f"{shop_url(store)}/")


def _restore_customer_cookie(response, request, store):
    """A shopper signed in only by the link's token gets the 30-day cookie back, so their next visit
    (no token in the address) is still signed in. A top-level GET's cookie is kept even from the sandbox."""
    user = getattr(request, "_customer_cookie_user", None)
    if user is not None:
        set_storefront_customer_cookie(response, store, user, request=request)


_VISIT_BEACON_TEMPLATE = """<script data-visit-beacon data-visit-cart="__CART__">
  (function () {
    if (window.parent !== window || !/^https?:$/.test(location.protocol) || !navigator.sendBeacon) return;
    function sendClick(e) {
      var a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
      if (!a || !/^https?:$/.test(a.protocol) || a.hostname === location.hostname) return;
      navigator.sendBeacon("__API_URL__/track/", new Blob([JSON.stringify({ type: "social_click", url: a.href })], { type: "text/plain;charset=UTF-8" }));
    }
    document.addEventListener("click", sendClick);
    document.addEventListener("auxclick", sendClick);
    var cart = document.currentScript.getAttribute("data-visit-cart") || "";
    var id = "";
    try {
      id = localStorage.getItem("tss_visitor") || "";
      if (!/^[A-Za-z0-9_-]{8,64}$/.test(id)) {
        var bytes = new Uint8Array(16);
        (window.crypto || window.msCrypto).getRandomValues(bytes);
        id = Array.prototype.map.call(bytes, function (b) { return (b < 16 ? "0" : "") + b.toString(16); }).join("");
        localStorage.setItem("tss_visitor", id);
      }
    } catch (e) {
      id = cart;
    }
    if (!id) return;
    var q = new URLSearchParams(location.search);
    var body = JSON.stringify({
      visitor_id: id, path: location.pathname, referrer: document.referrer,
      utm_source: q.get("utm_source") || "", utm_medium: q.get("utm_medium") || "", utm_campaign: q.get("utm_campaign") || "",
      cart_session: cart
    });
    navigator.sendBeacon("__API_URL__/track/", new Blob([body], { type: "text/plain;charset=UTF-8" }));
  })();
  </script>"""


def _with_visit_beacon(html, store, request):
    """Inject the storefront visit-tracking beacon if the theme's layout omitted it."""
    if not isinstance(html, str) or "data-visit-beacon" in html or "/track/" in html:
        return html
    cart_session = getattr(request, "_resolved_cart_session", "") if request is not None else ""
    if not cart_session and request is not None:
        pending = getattr(request, "_cart_session", None)
        cart_session = pending[0] if pending else cart_data.session_for_page(store, request)[0]
    beacon = (
        _VISIT_BEACON_TEMPLATE
        .replace("__CART__", str(escape(cart_session or "")))
        .replace("__API_URL__", str(escape(shop_api_url(store))))
    )
    updated, found = re.subn(r"</body>", lambda m: beacon + m.group(0), html, count=1, flags=re.IGNORECASE)
    return updated if found else html + beacon


_VISIT_BEACON = re.compile(r"<script data-visit-beacon\b.*?</script>", re.S)


def _without_visit_beacon(html):
    """The page without the layout's visit-tracking script, which carries the cart id but is not the cart."""
    return _VISIT_BEACON.sub("", html)


def _set_cart_cookie(response, store, cart_id, request=None):
    response.set_cookie(
        cart_data.cookie_name(store), cart_id, max_age=cart_data.CART_COOKIE_AGE,
        path=f"{shop_url(store)}/", httponly=True, samesite="Lax", secure=_cookie_secure(request),
    )


def _give_cart_cookie(response, request, store, html, markers=("data-cart-session=",)):
    """Give the browser its cart id, but only for a page that has the cart (see cart.py): `markers` tell.

    A new id on a page without the cart is not kept, so the visit-tracking script is given none (it would be a
    different "visitor" on every load): the id is taken out of `response`, and if the browser's storage is blocked
    too, the script skips the visit.
    """
    pending = getattr(request, "_cart_session", None)
    if not (pending and pending[1]):
        return
    page = _without_visit_beacon(html)
    if any(marker in page for marker in markers):
        _set_cart_cookie(response, store, pending[0], request=request)
    else:
        response.content = html.replace(f'data-visit-cart="{pending[0]}"', 'data-visit-cart=""', 1)


_CHECKOUT_AUTOSAVE_MARKER = "data-checkout-root"
_CART_SESSION_RE = re.compile(r'data-cart-session="([^"]*)"')

# Saves the shopper's email onto the checkout as they type it (BUG-047), independent of the theme's
# own files: an existing store's checkout section is its own frozen database copy (installed once
# from the starter - apps/themes/services.py get_store_theme), so editing the starter's .liquid file
# never reaches a store that already has a theme. Injected the same way _with_visit_beacon augments
# every storefront page, gated on the checkout section's own data-checkout-root marker (the same
# attribute the section's own script already depends on to find its root, so it's never missing on
# a real checkout page and never present on any other page).
_CHECKOUT_AUTOSAVE_TEMPLATE = """<script data-checkout-autosave>
(function () {
  var session = "__CART__";
  var url = "__URL__";
  var lastSent = "";
  var EMAIL_PATTERN = /^[A-Za-z0-9.!#$%&'*+\\/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\\.[A-Za-z]{2,}$/;

  function findEmailInput() {
    var form = document.getElementById("checkout-form");
    var scope = form || document;
    return scope.querySelector("#checkout-email")
      || scope.querySelector('input[name="email"][type="email"]')
      || scope.querySelector('input[type="email"]');
  }

  function save(value) {
    value = (value || "").trim().toLowerCase();
    if (!session || !value || value.length > 254 || value === lastSent || !EMAIL_PATTERN.test(value)) return;
    lastSent = value;
    fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json", "X-Cart-Session": session },
      body: JSON.stringify({ action: "save_contact", email: value })
    }).catch(function () {});
  }

  function attach() {
    var input = findEmailInput();
    if (!input || input.getAttribute("data-autosave-bound")) return;
    input.setAttribute("data-autosave-bound", "1");
    var timer = null;
    input.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(function () { save(input.value); }, 800);
    });
    input.addEventListener("blur", function () {
      clearTimeout(timer);
      save(input.value);
    });
    // Browser/password-manager autofill fires "change" (sometimes without "input")
    input.addEventListener("change", function () {
      clearTimeout(timer);
      save(input.value);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", attach);
  } else {
    attach();
  }
})();
</script>"""


def _with_checkout_autosave(html, store, request):
    """Inject the checkout-email autosave script, only into a page that has the checkout section."""
    if not isinstance(html, str) or _CHECKOUT_AUTOSAVE_MARKER not in html or "data-checkout-autosave" in html:
        return html
    match = _CART_SESSION_RE.search(html)
    session = (match.group(1) if match else "").replace('"', "").replace("\\", "")
    url = f"{shop_url(store)}/checkout/".replace('"', "").replace("\\", "")
    script = _CHECKOUT_AUTOSAVE_TEMPLATE.replace("__CART__", session).replace("__URL__", url)
    updated, found = re.subn(r"</body>", lambda m: script + m.group(0), html, count=1, flags=re.IGNORECASE)
    return updated if found else html + script


def _storefront_response(html, status=200, request=None, store=None):
    if isinstance(html, (HttpResponse, JsonResponse)):
        return html
    if request is not None and store is not None:
        visit = _admin_visit(request, store)
        if visit is not None and not visit.get("h") and request.headers.get("Sec-Fetch-Dest") != "iframe":
            html = _with_admin_bar(html, store, visit)
        if status == 200 and visit is None and not getattr(request, "_no_track", False):
            html = _with_visit_beacon(html, store, request)
    if request is not None and store is not None:
        html = privacy.inject(html, store, request)
        html = fx_storefront.inject(html, store, request)
        html = _with_checkout_autosave(html, store, request)
    response = HttpResponse(html, status=status)
    response["Content-Security-Policy"] = (
        "sandbox allow-scripts allow-forms "
        "allow-popups allow-popups-to-escape-sandbox"
    )
    response["Cache-Control"] = "no-store"
    if request is not None and store is not None:
        _restore_customer_cookie(response, request, store)
        fx_storefront.remember(response, request, store)
        _give_cart_cookie(response, request, store, html, markers=("data-cart-session=", "cart_session"))
    return response


def _auth_json(request, ok, redirect=None, error=None):
    """The editor preview (a sandboxed page with no cookies) posts the sign-in and sign-up forms with
    Accept: application/json and shows the outcome itself, instead of following the redirect."""
    if "application/json" not in request.headers.get("Accept", ""):
        return None
    reply = JsonResponse({"ok": ok, "redirect": redirect, "error": error}, status=200 if ok else 400)
    reply["Access-Control-Allow-Origin"] = "*"
    reply["Cache-Control"] = "no-store"
    return reply


def _get_or_create_storefront_customer(store, email, first_name="", last_name=""):
    customer = Customer.objects.filter(store=store, email__iexact=email).first()
    if customer is None:
        try:
            customer = Customer.objects.create(
                store=store,
                email=email,
                first_name=first_name,
                last_name=last_name,
                email_subscription_status="not_subscribed",
            )
        except IntegrityError:
            customer = Customer.objects.filter(store=store, email__iexact=email).first()
    return customer


def _extract_guest_cart_id(request, store, return_to=""):
    pending = getattr(request, "_cart_session", None)
    return_cart = dict(parse_qsl(urlsplit(return_to or "").query)).get("cart", "")
    candidates = (
        pending[0] if pending else "",
        request.POST.get("cart") or request.POST.get("cart_session") or "",
        request.headers.get("X-Cart-Session", ""),
        request.GET.get("cart", ""),
        request.COOKIES.get(cart_data.cookie_name(store), ""),
        return_cart,
    )
    for raw in candidates:
        cleaned = cart_data.clean_id(raw)
        if cleaned:
            return cleaned
    return ""


def _complete_storefront_auth(request, store, user, customer, return_to):
    guest_cart_id = _extract_guest_cart_id(request, store, return_to)
    target_cart = commerce_services.claim_session_cart(store, guest_cart_id, customer)
    if guest_cart_id and guest_cart_id != target_cart.session_id:
        cart_data.migrate_guest_wishlist(store, request, guest_cart_id, customer)
    if target_cart.session_id:
        parts = urlsplit(return_to)
        query = [(k, target_cart.session_id if k == "cart" else v) for k, v in parse_qsl(parts.query)]
        if query:
            return_to = urlunsplit(parts._replace(query=urlencode(query)))

    response = HttpResponseRedirect(signed_in_url(store, user, return_to))
    set_storefront_customer_cookie(response, store, user, request=request)
    if target_cart.session_id:
        _set_cart_cookie(response, store, target_cart.session_id, request=request)
    else:
        _drop_foreign_cart_cookie(response, request, store, customer)
    return _auth_json(request, True, redirect=response["Location"]) or response


@xframe_options_exempt
@csrf_exempt
def storefront_login(request, store_slug):
    """Storefront Customer Login: handles GET (login form) and POST (sign-in)."""
    store = get_object_or_404(Store, store_slug=store_slug)
    base = shop_url(store)
    return_to = request.GET.get("return_to") or request.POST.get("return_to") or f"{base}/account"
    if not return_to.startswith(base) and not return_to.startswith("/"):
        return_to = f"{base}/account"
    elif return_to.startswith("/") and not return_to.startswith(base):
        return_to = f"{base}{return_to}"

    customer, user = get_storefront_customer(store, request)
    stale_session = False
    if customer is not None and request.method == "GET":
        if request.GET.get("switch"):
            # Opened from the theme editor: show the form for a different customer, not the old session's account
            customer, user, stale_session = None, None, True
        else:
            return _account_redirect(store, request, user)

    error = None
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()
        password = request.POST.get("password") or ""

        if not email or not password:
            error = "Email and password are required."
        elif lockout.is_locked(email):
            # Shares the per-email lockout with the API sign-in: refused even with the right password
            error = lockout.locked_message()
        else:
            user = authenticate(request, username=email, password=password)
            if user is None:
                lockout.record_failure(email)
                error = lockout.locked_message() if lockout.is_locked(email) else "Invalid email or password."
            else:
                lockout.clear(email)
                customer = _get_or_create_storefront_customer(store, user.email, user.first_name, user.last_name)
                return _complete_storefront_auth(request, store, user, customer, return_to)

    if error and (reply := _auth_json(request, False, error=error)):
        return reply
    html = render_page(
        store, "login", request=request, customer_page="login",
        customer=customer, customer_user=user, auth_error=error
    )
    response = _storefront_response(html, status=400 if error else 200, request=request, store=store)
    if stale_session:
        clear_storefront_customer_cookie(response, store)
    return response


@xframe_options_exempt
@csrf_exempt
def storefront_register(request, store_slug):
    """Storefront Customer Registration: handles GET (signup form) and POST (account creation)."""
    store = get_object_or_404(Store, store_slug=store_slug)
    base = shop_url(store)
    return_to = request.GET.get("return_to") or request.POST.get("return_to") or f"{base}/account"
    if not return_to.startswith(base) and not return_to.startswith("/"):
        return_to = f"{base}/account"
    elif return_to.startswith("/") and not return_to.startswith(base):
        return_to = f"{base}{return_to}"

    customer, user = get_storefront_customer(store, request)
    if customer is not None and request.method == "GET":
        return _account_redirect(store, request, user)

    error = None
    if request.method == "POST":
        first_name = (request.POST.get("first_name") or "").strip()
        last_name = (request.POST.get("last_name") or "").strip()
        email = (request.POST.get("email") or "").strip().lower()
        phone = (request.POST.get("phone") or "").strip()
        password = request.POST.get("password") or ""
        confirm_password = request.POST.get("confirm_password") or ""
        newsletter = bool(request.POST.get("newsletter"))

        if not first_name or not last_name:
            error = "First name and last name are required."
        elif not email or "@" not in email:
            error = "Please enter a valid email address."
        elif len(password) < 8:
            error = "Password must be at least 8 characters long."
        elif password != confirm_password:
            error = "Passwords do not match."
        else:
            User = get_user_model()
            existing_user = User.objects.filter(email__iexact=email).first()
            if existing_user:
                # Signing up again with an existing email checks its password, so it shares the sign-in lockout
                if lockout.is_locked(email):
                    error = lockout.locked_message()
                elif existing_user.check_password(password):
                    lockout.clear(email)
                    user = existing_user
                    customer = _get_or_create_storefront_customer(
                        store, email, user.first_name or first_name, user.last_name or last_name
                    )
                    if newsletter and customer is not None and customer.email_subscription_status != "subscribed":
                        privacy.record_consent(store, customer, request, email=True)
                    return _complete_storefront_auth(request, store, user, customer, return_to)
                else:
                    lockout.record_failure(email)
                    error = "An account with this email already exists."
            else:
                try:
                    user = User.objects.create_user(
                        email=email,
                        password=password,
                        first_name=first_name,
                        last_name=last_name,
                        phone=phone,
                    )
                    customer = _get_or_create_storefront_customer(store, email, first_name, last_name)
                    if newsletter and customer is not None and customer.email_subscription_status != "subscribed":
                        privacy.record_consent(store, customer, request, email=True)
                    return _complete_storefront_auth(request, store, user, customer, return_to)
                except Exception as e:
                    error = str(e) or "Unable to create account. Please try again."

    if error and (reply := _auth_json(request, False, error=error)):
        return reply
    html = render_page(
        store, "register", request=request, customer_page="register",
        customer=customer, customer_user=user, auth_error=error
    )
    return _storefront_response(html, status=400 if error else 200, request=request, store=store)


@xframe_options_exempt
@csrf_exempt
def storefront_account(request, store_slug):
    """Storefront Customer Account Dashboard: shows orders, profile, and addresses."""
    store = get_object_or_404(Store, store_slug=store_slug)
    base = shop_url(store)
    customer, user = get_storefront_customer(store, request)

    if customer is None:
        login_url = f"{base}/account/login?return_to={quote(request.get_full_path())}"
        return HttpResponseRedirect(login_url)

    html = render_page(
        store, "account", request=request, customer_page="account",
        customer=customer, customer_user=user,
        auth_success=ACCOUNT_NOTICES.get(request.GET.get("notice", "")),
        auth_error=ACCOUNT_ERRORS.get(request.GET.get("error", "")),
    )
    return _storefront_response(html, request=request, store=store)


def _drop_cart_cookie(response, store):
    response.delete_cookie(cart_data.cookie_name(store), path=f"{shop_url(store)}/")


def _drop_foreign_cart_cookie(response, request, store, customer):
    """A cart that already belongs to another customer is never handed to the one who just signed in."""
    cart = cart_data.open_cart(store, cart_data.clean_id(request.COOKIES.get(cart_data.cookie_name(store), "")))
    if cart is not None and cart.customer_id and customer is not None and cart.customer_id != customer.pk:
        _drop_cart_cookie(response, store)


@xframe_options_exempt
@csrf_exempt
def storefront_logout(request, store_slug):
    """Storefront Customer Sign out: clears customer session cookie and redirects."""
    store = get_object_or_404(Store, store_slug=store_slug)
    base = shop_url(store)
    response = HttpResponseRedirect(f"{base}/account/login")
    clear_storefront_customer_cookie(response, store)
    # The cart and wishlist follow the cart cookie: forget it, so the next visitor starts empty
    cart_data.unbind_wishlist(store, request.COOKIES.get(cart_data.cookie_name(store), ""))
    _drop_cart_cookie(response, store)
    response["Cache-Control"] = "no-store"
    return response


@xframe_options_exempt
@csrf_exempt
def storefront_account_profile(request, store_slug):
    """Storefront Customer Profile update: saves first_name, last_name, and phone."""
    store = get_object_or_404(Store, store_slug=store_slug)
    base = shop_url(store)
    customer, user = get_storefront_customer(store, request)
    if customer is None:
        return HttpResponseRedirect(f"{base}/account/login")

    if request.method == "POST":
        first_name = (request.POST.get("first_name") or "").strip()
        last_name = (request.POST.get("last_name") or "").strip()
        phone = (request.POST.get("phone") or "").strip()
        if phone and not MOBILE_NUMBER.fullmatch(phone):
            return _account_redirect(store, request, user, "phone_invalid")
        if first_name and last_name:
            customer.first_name = first_name
            customer.last_name = last_name
            customer.save(update_fields=["first_name", "last_name", "updated_at"])
            if user:
                user.first_name = first_name
                user.last_name = last_name
                user.phone = phone
                user.save(update_fields=["first_name", "last_name", "phone", "updated_at"])
            return _account_redirect(store, request, user, "profile_saved")

    return _account_redirect(store, request, user)


def _customer_address(customer, raw_id):
    """One of this customer's addresses by id, or None (unknown, someone else's, or not an id)."""
    try:
        return CustomerAddress.objects.filter(customer=customer, pk=raw_id).first()
    except (ValueError, DjangoValidationError):
        return None


def _posted_address(post):
    return {
        "first_name": (post.get("first_name") or "").strip(),
        "last_name": (post.get("last_name") or "").strip(),
        "company": (post.get("company") or "").strip(),
        "address_line_1": (post.get("address_line_1") or "").strip(),
        "address_line_2": (post.get("address_line_2") or "").strip(),
        "city": (post.get("city") or "").strip(),
        "state": (post.get("state") or "").strip(),
        "postal_code": (post.get("postal_code") or "").strip(),
        "country": (post.get("country") or "Australia").strip(),
        "phone": (post.get("phone") or "").strip(),
    }


_ADDRESS_KEY = ("address_line_1", "address_line_2", "city", "state", "postal_code", "country")


def _duplicate_address(customer, fields, exclude=None):
    """The customer's other address with the same street, city, state, postcode and country, if any."""
    wanted = tuple(fields[k] for k in _ADDRESS_KEY)
    for existing in CustomerAddress.objects.filter(customer=customer).exclude(pk=getattr(exclude, "pk", None)):
        if _same_address(wanted, tuple(getattr(existing, k) for k in _ADDRESS_KEY)):
            return existing
    return None


@xframe_options_exempt
@csrf_exempt
def storefront_account_address(request, store_slug):
    """Storefront Customer Address action: add, edit, delete, or set default address."""
    store = get_object_or_404(Store, store_slug=store_slug)
    base = shop_url(store)
    customer, user = get_storefront_customer(store, request)
    if customer is None:
        return HttpResponseRedirect(f"{base}/account/login")

    if request.method == "POST":
        action = request.POST.get("action", "add")
        fields = _posted_address(request.POST)
        is_default = bool(request.POST.get("is_default"))
        complete = all(fields[k] for k in ("address_line_1", "city", "state", "postal_code"))
        notice = None

        if action == "add" and complete:
            duplicate = _duplicate_address(customer, fields)
            if duplicate is not None:
                # Saving the same address twice (a double click) does not add it again
                if is_default and not duplicate.is_default:
                    customer_services.set_default_address(duplicate)
                notice = "address_exists"
            else:
                addr = CustomerAddress.objects.create(customer=customer, address_type="shipping", is_default=is_default, **fields)
                if is_default:
                    customer_services.set_default_address(addr)
                elif CustomerAddress.objects.filter(customer=customer).count() == 1:
                    addr.is_default = True
                    addr.save(update_fields=["is_default", "updated_at"])
                notice = "address_added"

        elif action == "edit" and complete:
            addr = _customer_address(customer, request.POST.get("address_id"))
            if addr is not None:
                if _duplicate_address(customer, fields, exclude=addr) is not None:
                    notice = "address_exists"
                else:
                    for key, value in fields.items():
                        setattr(addr, key, value)
                    addr.save()
                    if is_default and not addr.is_default:
                        customer_services.set_default_address(addr)
                    notice = "address_updated"

        elif action == "delete":
            addr = _customer_address(customer, request.POST.get("address_id"))
            if addr is not None:
                customer_services.delete_address(addr)
                notice = "address_deleted"

        elif action == "set_default":
            addr = _customer_address(customer, request.POST.get("address_id"))
            if addr is not None:
                customer_services.set_default_address(addr)
                notice = "address_default"

        _sync_customer_location(customer)
        return _account_redirect(store, request, user, notice)

    return _account_redirect(store, request, user)