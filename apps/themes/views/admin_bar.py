import copy
import re
import uuid
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.http import HttpResponseRedirect

from markupsafe import escape

from rest_framework import exceptions, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import HasStorePermission, IsStoreMember
from apps.tenancy.models import Store, StoreMembership

from ..models import StoreTheme, UrlRedirect
from ..rendering import redirect_forms, shop_url
from ..services import is_private

# "Back to admin" bar
#
# "View store" in the admin asks StorefrontLinkView for a link with a
# short-lived signed token. The storefront swaps it for a cookie limited to
# that store's pages (this browser session), then shows a slim bar on top of
# every store page - only while the user is still an active member of the
# store (owner, admin or staff). Shoppers and logged-out visitors never have
# the cookie, so they never see the bar.

ADMIN_BAR_SALT = "themes.admin-bar"
ADMIN_BAR_COOKIE = "tss_admin_bar"
ADMIN_BAR_LINK_AGE = 5 * 60  # seconds the "View store" link works
ADMIN_BAR_VISIT_AGE = 12 * 60 * 60  # a visit lasts at most this long
ADMIN_HOME = "/admin/online-store/home"


def _admin_origins():
    return [o.rstrip("/") for o in [settings.FRONTEND_URL, *getattr(settings, "CORS_ALLOWED_ORIGINS", [])] if o]


def _safe_return_url(url):
    """An admin page on this site's frontend; otherwise the admin Home."""
    url = str(url or "")
    if any(url == o or url.startswith(o + "/") for o in _admin_origins()):
        return url
    return settings.FRONTEND_URL.rstrip("/") + ADMIN_HOME


def _member_visit(store, data):
    """The signed visit data if it is for this store and the user still belongs to it."""
    if not isinstance(data, dict) or data.get("s") != str(store.store_id):
        return None
    active = StoreMembership.objects.filter(user_id=data.get("u"), store=store, status="active").exists()
    # A platform admin may visit any store without being a member of it
    active = active or get_user_model().objects.filter(pk=data.get("u"), is_owner=True).exists()
    return data if active else None


def _admin_visit(request, store):
    try:
        data = signing.loads(request.COOKIES.get(ADMIN_BAR_COOKIE, ""), salt=ADMIN_BAR_SALT, max_age=ADMIN_BAR_VISIT_AGE)
    except signing.BadSignature:
        return None
    return _member_visit(store, data)


def _preview_theme_id(store, theme_id):
    """The id of one of this store's own themes, or None (unknown, or not a uuid)."""
    try:
        found = StoreTheme.objects.select_related("theme").filter(store=store, theme_id=theme_id).first()
    except (ValueError, DjangoValidationError):
        return None
    return str(found.theme_id) if found and is_private(store, found.theme) else None


def _admin_bar_redirect(request, store):
    """
    ?admin_bar=<token>: start a visit (sets the cookie). ?admin_bar_hide=1: hide
    the bar for the rest of the visit. Either way, go on to the clean URL.
    """
    params = request.GET.copy()
    token = params.pop("admin_bar", [None])[0]
    hide = params.pop("admin_bar_hide", None) is not None
    response = HttpResponseRedirect(request.path + (f"?{params.urlencode()}" if params else ""))

    if token is not None:
        try:
            visit = _member_visit(store, signing.loads(token, salt=ADMIN_BAR_SALT, max_age=ADMIN_BAR_LINK_AGE))
        except signing.BadSignature:
            visit = None
    else:
        visit = _admin_visit(request, store)

    if visit is not None:
        response.set_cookie(
            ADMIN_BAR_COOKIE,
            signing.dumps({**visit, "h": hide}, salt=ADMIN_BAR_SALT),
            path=f"/s/{store.store_slug}/",  # this store's pages only
            httponly=True,
            samesite="Lax",
            secure=request.is_secure(),
        )
    return response


ADMIN_BAR_HTML = """<div id="tss-admin-bar" role="region" aria-label="Store admin">
<style>
#tss-admin-bar{{position:relative;z-index:2147483000;display:flex;align-items:center;gap:8px;height:40px;padding:0 6px 0 8px;
background:#141b2d;color:#fff;font:500 14px/1 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;box-sizing:border-box}}
#tss-admin-bar a,#tss-admin-bar button{{display:inline-flex;align-items:center;gap:6px;height:30px;padding:0 10px;border:0;border-radius:6px;
background:transparent;color:#fff;font:inherit;text-decoration:none;cursor:pointer;white-space:nowrap;transition:background .15s}}
#tss-admin-bar a:hover,#tss-admin-bar button:hover,#tss-admin-bar a:focus-visible,#tss-admin-bar button:focus-visible{{background:rgba(255,255,255,.14);outline:none}}
#tss-admin-bar span{{min-width:0;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;opacity:.8}}
#tss-admin-bar button{{padding:0 10px;font-size:20px;line-height:1}}
</style>
<a href="{back}"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5M12 19l-7-7 7-7"/></svg>Back to admin</a>
<span>{name}</span>
<button type="button" aria-label="Hide this bar" title="Hide for this visit"
onclick="document.getElementById('tss-admin-bar').remove();var u=new URL(location.href);u.searchParams.set('admin_bar_hide','1');location.replace(u.href)">&times;</button>
</div>"""


def _with_admin_bar(html, store, visit):
    """The bar goes first inside <body>, in the page flow: it pushes the store's own header down."""
    bar = ADMIN_BAR_HTML.format(back=escape(_safe_return_url(visit.get("r"))), name=escape(store.store_name))
    html, found = re.subn(r"<body\b[^>]*>", lambda m: m.group(0) + bar, str(html), count=1, flags=re.IGNORECASE)
    return html if found else bar + html


class StorefrontLinkView(APIView):
    """
    POST /api/v1/themes/storefront-link/  {"path": "/products/<id>", "return_url": "<admin page>"}
    -> {"url": ...}: the active store's storefront, with the "Back to admin" bar for this user.
    """

    permission_classes = [IsAuthenticated, IsStoreMember, HasStorePermission]
    permission_resource = "themes"
    # Looking at the store is for every member, whatever their role (None = any member)
    action_permissions = {"POST": None}

    def post(self, request):
        path = str(request.data.get("path") or "/")
        if not path.startswith("/") or path.startswith("//"):
            path = "/"
        visit = {
            "u": str(request.user.pk),
            "s": str(request.store.store_id),
            "r": _safe_return_url(request.data.get("return_url")),
        }
        # "Open theme" on a draft: this visit sees that draft instead of the published theme
        theme_id = request.data.get("theme_id")
        if theme_id:
            draft = _preview_theme_id(request.store, theme_id)
            if draft is None:
                raise exceptions.NotFound("That theme doesn't exist.")
            visit["t"] = draft
        token = signing.dumps(visit, salt=ADMIN_BAR_SALT)
        url = request.build_absolute_uri(shop_url(request.store) + path)
        return Response({"url": url + ("&" if "?" in url else "?") + urlencode({"admin_bar": token})})


REDIRECT_HOPS = 5  # a redirect that leads to another one is followed this far, then given up on


def _redirect_forms(store, path):
    """The ways a redirect from `path` may have been saved (see rendering.redirect_forms)."""
    return redirect_forms(store, path)


def _store_redirect(store, path, query=""):
    """
    Where a page that was not found should send the shopper: this store's UrlRedirect for the path (301), followed
    through further redirects. None when there is none, it loops, it takes more than REDIRECT_HOPS, or the target
    is not a store path or an http(s) link.
    """
    base = shop_url(store)
    seen, current, hops = {_redirect_forms(store, path)[0]}, path, 0
    while True:
        row = (
            UrlRedirect.objects.filter(store=store, path__in=_redirect_forms(store, current)[1])
            .order_by("-created_at").first()
        )
        if row is None:
            break
        hops += 1
        target = (row.target or "").strip()
        if hops > REDIRECT_HOPS or "\n" in target or "\r" in target:
            return None
        if target.startswith(("http://", "https://")):
            return target  # another site: the end of the road
        if not target.startswith("/") or target.startswith("//"):
            return None
        current = target if target == base or target.startswith(base + "/") else base + target
        key = _redirect_forms(store, current)[0]
        if key in seen:
            return None  # a loop
        seen.add(key)
    if hops == 0:
        return None
    return current + ("?" + query if query and "?" not in current else "")


