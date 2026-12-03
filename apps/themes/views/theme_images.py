import time

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET

from markupsafe import escape

from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from apps.catalog.models import Product
from apps.media.images import public_image_url
from apps.media.models import MediaAsset
from apps.media.services import upload_image

from ..models import ThemeImage
from .base import StoreThemeView


class ThemeImageView(StoreThemeView):
    """
    POST /api/v1/themes/images/  (multipart, field "image") -> {"url": ...}
    Banner, slide and image-block pictures: JPG, PNG or WEBP up to 2MB,
    checked by their first bytes (same rules as product photos).
    """

    parser_classes = [MultiPartParser]

    def post(self, request):
        # Kept in the database and listed in the store's media assets (product photos are not)
        asset = upload_image(request.store.store_id, request.FILES.get("image"), request.user)
        return Response({"url": public_image_url(request, asset.url)}, status=status.HTTP_201_CREATED)


def _public_image_headers(response):
    """Pictures are public and read-only (found by their random id, no cookies): any page, even a sandboxed one
    whose origin is "null", may load or read them. Only this route; the rest of the API keeps its allow-list."""
    response["Access-Control-Allow-Origin"] = "*"
    response["Cross-Origin-Resource-Policy"] = "cross-origin"
    # Never let a browser treat these bytes as anything but the picture they are, or run them if opened directly
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


THEME_IMAGE_CACHE_SECONDS = 60 * 60
THEME_IMAGE_CACHE_MAX_BYTES = 2 * 1024 * 1024  # bigger pictures are read from the database each time


@require_GET
def theme_image(request, image_id):
    """Public: a picture (a media asset, or a product photo). Bytes are cached in Redis (a picture never changes once uploaded)."""
    key = f"theme-image:{image_id}"
    cached = cache.get(key)
    if cached is None:
        stored = MediaAsset.objects.filter(pk=image_id, storage_key__isnull=False).only("storage_key").first()
        if stored is not None:  # kept in the bucket: older /s/_img/ links keep working by redirecting there
            response = HttpResponseRedirect(stored.url)
            response["Cache-Control"] = "public, max-age=3600"
            return _public_image_headers(response)
        asset = MediaAsset.objects.filter(pk=image_id, data__isnull=False).only("data", "mime_type").first()
        if asset is not None:
            cached = (bytes(asset.data), asset.mime_type)
        else:
            image = get_object_or_404(ThemeImage, pk=image_id)
            cached = (bytes(image.data), image.content_type)
        if len(cached[0]) <= THEME_IMAGE_CACHE_MAX_BYTES:
            cache.set(key, cached, THEME_IMAGE_CACHE_SECONDS)
    data, content_type = cached
    response = HttpResponse(data, content_type=content_type)
    response["Cache-Control"] = "public, max-age=31536000, immutable"
    return _public_image_headers(response)


# Added to the customizer preview only (the Home page). The page has no access to
# the admin (sandboxed iframe), so it can only send messages.
#
# Edit mode, switched by the customizer's "Edit mode" button ({type: "mode"}):
# - Off (the default): the page is the real store. No outlines, labels or drag
#   handles; links, buttons, slideshows and forms work; clicks send nothing.
# - On: hovering a section or block outlines it (sections show their name);
#   a click selects it instead of following links or pressing buttons, and
#   tells the customizer, which opens its settings. Empty space unselects;
#   Escape unselects. Sections can be dragged to a new place by their handle.
PREVIEW_EDITOR = """
<style>
[data-tss-section]{position:relative}
.tss-edit [data-tss-section]:hover{outline:1px solid #141b2d;outline-offset:-1px}
.tss-edit [data-tss-section].tss-selected{outline:2px solid #141b2d;outline-offset:-2px}
.tss-edit [data-tss-section]:hover::before,.tss-edit [data-tss-section].tss-selected::before{
  content:attr(data-tss-label);position:absolute;top:0;left:0;z-index:51;max-width:60%;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;padding:3px 8px;border-bottom-right-radius:6px;
  background:#141b2d;color:#fff;font:600 11px/1.4 system-ui,sans-serif;pointer-events:none}
.tss-edit [data-tss-block]:not([data-tss-card]){position:relative}
.tss-edit [data-tss-block]:hover{outline:1px solid rgba(20,27,45,.55);outline-offset:2px}
.tss-edit [data-tss-block].tss-block-selected{outline:2px solid #141b2d;outline-offset:2px}
/* Parts of a product card (data-tss-card): outlined by the overlay below (one box per card, so the same part shows on every card) */
.tss-edit [data-tss-card]:hover{outline:none}
html:not(.tss-edit) #tss-card-overlay{display:none}
#tss-card-overlay{position:absolute;top:0;left:0;width:0;height:0;z-index:55;pointer-events:none}
.tss-ov-box{position:absolute;box-sizing:border-box;border:1px solid #2563eb;pointer-events:none}
.tss-ov-box.tss-ov-sel{border-width:2px}
.tss-ov-chip{position:absolute;display:flex;align-items:center;gap:5px;height:22px;padding:0 8px;border-radius:5px 5px 0 0;
  background:#2563eb;color:#fff;font:600 11px/1 system-ui,sans-serif;white-space:nowrap;pointer-events:none}
.tss-ov-chip svg{flex:none}
.tss-ov-plus{position:absolute;width:20px;height:20px;margin:-10px 0 0 -10px;padding:0;border:0;border-radius:50%;
  background:#2563eb;color:#fff;font:700 16px/20px system-ui,sans-serif;text-align:center;cursor:pointer;pointer-events:auto;
  box-shadow:0 1px 4px rgba(0,0,0,.3)}
.tss-handle{position:absolute;top:10px;right:10px;z-index:50;display:none;align-items:center;gap:6px;
  padding:6px 10px;border:0;border-radius:8px;background:#141b2d;color:#fff;font:600 12px/1 system-ui,sans-serif;
  cursor:grab;touch-action:none;box-shadow:0 4px 12px rgba(20,27,45,.25)}
.tss-edit [data-tss-section]:hover>.tss-handle,.tss-edit .tss-selected>.tss-handle{display:inline-flex}
@media (hover:none){.tss-edit .tss-handle{display:inline-flex}}
.tss-dragging{opacity:.35}
.tss-drop-line{position:absolute;left:0;right:0;height:4px;margin-top:-2px;background:#141b2d;border-radius:4px;
  box-shadow:0 0 0 3px rgba(20,27,45,.15);z-index:60;pointer-events:none;display:none}
</style>
<script>
(function () {
  var config = __CONFIG__;
  var selected = config.selected;
  var selectedBlock = null;
  var editing = false;
  var pendingImages = {};
  function send(message) { message.source = "tss-preview"; parent.postMessage(message, "*"); }
  function all() { return [].slice.call(document.querySelectorAll("[data-tss-section]")); }
  function byId(id) { return all().filter(function (el) { return el.getAttribute("data-tss-section") === id; })[0]; }
  // The page's own sections; fixed ones (the footer) can be selected but not moved
  function movable() { return all().filter(function (el) { return !el.hasAttribute("data-tss-fixed"); }); }
  // What a section renders before its root element (the header's announcement bar)
  function parts(id) { return [].slice.call(document.querySelectorAll("[data-tss-part]")).filter(function (el) { return el.getAttribute("data-tss-part") === id; }); }
  // The section under a click, also from one of its parts
  function sectionAt(target) {
    var part = target.closest("[data-tss-part]");
    return part ? byId(part.getAttribute("data-tss-part")) : target.closest("[data-tss-section]");
  }
  function findBlock(section, block) {
    var id = section.getAttribute("data-tss-section");
    var scopes = [section].concat(parts(id));
    for (var i = 0; i < scopes.length; i++) {
      var el = scopes[i].querySelector('[data-tss-block="' + block + '"]');
      if (el) return el;
    }
    return null;
  }
  // The product of the card a part belongs to: the id in the card's own link ("/products/<id>")
  function productOf(el) {
    var shell = el && el.closest(".product-card-shell");
    var link = shell && shell.querySelector("a.product-card");
    var parts = link ? (link.getAttribute("href") || "").split("/products/") : [];
    return parts.length > 1 ? parts[1].split(/[?#/]/)[0] : "";
  }
  // Which element of a product card was clicked (image, title, price, ...), for the theme's card settings
  var CARD_ELEMENTS = [
    [".product-card__media", "image"], [".product-card__vendor", "vendor"], [".product-card__title", "title"],
    [".product-card__rating", "rating"], [".price, .product-card__tax", "price"], [".product-card__stock", "stock"],
    [".product-card__cta", "button"], [".product-card__wishlist-form, .product-card__wishlist-add", "wishlist"],
    [".product-card__ribbon, .product-card__badge", "badge"]
  ];
  function cardElementOf(target) {
    for (var i = 0; i < CARD_ELEMENTS.length; i++) if (target.closest(CARD_ELEMENTS[i][0])) return CARD_ELEMENTS[i][1];
    return "";
  }
  // The block under a click. A part of a product card exists once per card, so it is told by its path
  // ("2.1": block 2, part 1; the card itself is "2") instead of by being the first element with that number.
  function blockAt(section, target) {
    var card = target.closest("[data-tss-card]");
    if (card && section.contains(card)) {
      var path = card.getAttribute("data-tss-block");
      return path.indexOf(".") > -1 ? path : Number(path);
    }
    var blockEl = target.closest("[data-tss-block]");
    return blockEl && findBlock(section, blockEl.getAttribute("data-tss-block")) === blockEl ? Number(blockEl.getAttribute("data-tss-block")) : null;
  }

  var line = document.createElement("div");
  line.className = "tss-drop-line";
  document.body.appendChild(line);

  // Product card parts (Edit mode): hovering one outlines that part on EVERY card of the section, with a label on the
  // hovered card and a "+" under it (add a part after this one); a selected part keeps its outlines on every card.
  // Drawn as boxes in one layer over the page, so nothing inside the cards changes and nothing is clipped.
  var overlay = document.createElement("div");
  overlay.id = "tss-card-overlay";
  document.body.appendChild(overlay);
  var hoverEl = null;
  var selectedEl = null;
  var cardPath = null;
  var pendingEl = null;
  var ICONS = {
    card_image: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m3 16 5-5 4 4 3-3 6 6"/>',
    card_badge: '<path d="M3 12V4h8l9 9-8 8z"/><path d="M7.5 8h.01"/>',
    card_vendor: '<path d="M4 9h16l-1 10H5zM4 9l2-5h12l2 5"/>',
    card_title: '<path d="M5 6h14M12 6v13M9 19h6"/>',
    card_rating: '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9z"/>',
    card_price: '<path d="M3 12V4h8l9 9-8 8z"/><path d="M7.5 8h.01"/>',
    card_tags: '<path d="M3 12V4h8l9 9-8 8z"/><path d="M7.5 8h.01"/>',
    card_button: '<rect x="3" y="7" width="18" height="10" rx="3"/>',
    card_cart_icon: '<path d="M6 8h12l1 12H5z"/><path d="M9 8V6.5a3 3 0 0 1 6 0V8"/>',
    card: '<rect x="4" y="3" width="16" height="18" rx="2"/>'
  };
  function esc(text) { return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
  function pageBox(el) {
    var r = el.getBoundingClientRect();
    return { left: r.left + window.scrollX, top: r.top + window.scrollY, width: r.width, height: r.height };
  }
  // The same part on every card of the section
  function peersOf(el) {
    var section = sectionAt(el);
    return section ? [].slice.call(section.querySelectorAll('[data-tss-card][data-tss-block="' + el.getAttribute("data-tss-block") + '"]')) : [];
  }
  function drawOverlay() {
    if (!editing) { overlay.innerHTML = ""; return; }
    var html = "";
    var sel = cardPath && selectedEl && selectedEl.isConnected ? selectedEl : null;
    var hov = hoverEl && hoverEl.isConnected ? hoverEl : null;
    function boxes(el, cls) {
      peersOf(el).forEach(function (peer) {
        var b = pageBox(peer);
        if (b.width > 0 && b.height > 0) {
          html += '<div class="tss-ov-box ' + cls + '" style="left:' + b.left + 'px;top:' + b.top + 'px;width:' + b.width + 'px;height:' + b.height + 'px"></div>';
        }
      });
    }
    function label(el) {
      var b = pageBox(el);
      var path = el.getAttribute("data-tss-block") || "";
      var name = el.getAttribute("data-tss-name") || "";
      var icon = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + (ICONS[el.getAttribute("data-tss-kind")] || ICONS.card) + "</svg>";
      var top = b.top - 22 < window.scrollY ? b.top : b.top - 22;
      html += '<div class="tss-ov-chip" style="left:' + b.left + 'px;top:' + top + 'px">' + icon + esc(name) + "</div>";
      var parts = path.split(".");
      var section = sectionAt(el);
      if (parts.length === 2 && section) {
        html += '<button type="button" class="tss-ov-plus" data-section="' + esc(section.getAttribute("data-tss-section")) + '" data-block="' + esc(parts[0]) + '" data-after="' + esc(parts[1]) + '" style="left:' + (b.left + b.width / 2) + 'px;top:' + (b.top + b.height) + 'px" aria-label="Add a block after ' + esc(name) + '">+</button>';
      }
    }
    if (sel) boxes(sel, "tss-ov-sel");
    if (hov && !(sel && hov.getAttribute("data-tss-block") === sel.getAttribute("data-tss-block"))) boxes(hov, "");
    if (sel) label(sel);
    if (hov && hov !== sel) label(hov);
    overlay.innerHTML = html;
  }
  var redrawQueued = false;
  function redraw() {
    if (redrawQueued) return;
    redrawQueued = true;
    requestAnimationFrame(function () { redrawQueued = false; drawOverlay(); });
  }
  document.addEventListener("mouseover", function (e) {
    if (!editing || !e.target.closest) return;
    if (e.target.closest("#tss-card-overlay")) return; // moving to the "+" keeps the part hovered
    var el = e.target.closest("[data-tss-card]");
    if (el !== hoverEl) { hoverEl = el; drawOverlay(); }
  });
  document.documentElement.addEventListener("mouseleave", function () { if (hoverEl) { hoverEl = null; drawOverlay(); } });
  overlay.addEventListener("click", function (e) {
    var plus = e.target.closest(".tss-ov-plus");
    if (!plus) return;
    e.preventDefault();
    e.stopPropagation();
    send({ type: "add-part", id: plus.getAttribute("data-section"), block: Number(plus.getAttribute("data-block")), after: Number(plus.getAttribute("data-after")) });
  });
  window.addEventListener("resize", redraw);
  if (window.ResizeObserver) new ResizeObserver(redraw).observe(document.body);

  // Outlines, labels and handles only show with the "tss-edit" class (see the styles above)
  function setMode(on) {
    editing = Boolean(on);
    document.documentElement.classList.toggle("tss-edit", editing);
    if (!editing) hoverEl = null;
    drawOverlay();
  }

  function select(id, block, scroll) {
    selected = id || "";
    selectedBlock = block === undefined || block === null ? null : (typeof block === "string" && block.indexOf(".") > -1 ? block : Number(block));
    all().forEach(function (el) { el.classList.toggle("tss-selected", el.getAttribute("data-tss-section") === selected); });
    document.querySelectorAll(".tss-block-selected").forEach(function (el) { el.classList.remove("tss-block-selected"); });
    var section = selected ? byId(selected) : null;
    cardPath = null;
    if (section && selectedBlock !== null) {
      // A product card or one of its parts: the overlay outlines the same part on every card of the section
      var copies = section.querySelectorAll('[data-tss-card][data-tss-block="' + selectedBlock + '"]');
      if (copies.length) {
        cardPath = String(selectedBlock);
        var kept = selectedEl && selectedEl.isConnected && selectedEl.getAttribute("data-tss-block") === cardPath ? selectedEl : null;
        selectedEl = pendingEl && pendingEl.getAttribute("data-tss-block") === cardPath ? pendingEl : (kept || copies[0]);
      } else {
        var blockEl = findBlock(section, selectedBlock);
        if (blockEl) blockEl.classList.add("tss-block-selected");
      }
    }
    pendingEl = null;
    hoverEl = null;
    drawOverlay();
    // Picked in the customizer's sections list: bring it into view
    if (scroll && editing && section) section.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // The store path ("/products/<id>", "/collections/all", "/blog/<handle>", "/") of a plain click on a
  // link to one of this store's pages that has a template, else null
  function storePage(e) {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return null;
    var a = e.target.closest && e.target.closest("a[href], .cart-checkout, [data-cart-checkout-soon]");
    if (!a || (a.target && a.target !== "_self")) return null;
    if (a.matches && a.matches(".cart-checkout, [data-cart-checkout-soon]")) return "/checkout";
    var rawHref = a.getAttribute("href");
    if (!rawHref) return null;
    if (rawHref === "/checkout" || rawHref.endsWith("/checkout")) return "/checkout";
    var url;
    try { url = new URL(rawHref, document.baseURI); } catch (err) { return null; }
    if (url.origin !== new URL(document.baseURI).origin) return null;
    var m = url.pathname.match(/^\\/s\\/[^/]+(\\/.*)?$/);
    var path = m ? (m[1] || "/") : url.pathname;
    path = path.replace(/\\/+$/, "") || "/";
    if (/^\\/(products\\/[0-9a-f-]{36}|collections(\\/[^/]+)?|search|blog(\\/[^/]+){0,2}|pages\\/[^/]+|account(\\/(login|register))?|checkout(\\/.*)?|cart(\\/.*)?|wishlist(\\/)?)?$/i.test(path)) {
      return path + (url.search || "");
    }
    return null;
  }

  // Edit mode: a click selects the section or block under it, and does nothing else -
  // except on a product or blog post link, which opens that page (as does any store link with Edit mode off).
  // The customizer opens the page's template itself, so the preview stays editable.
  document.addEventListener("click", function (e) {
    if (e.target.closest("#tss-card-overlay")) return; // the "+" under a card part (its own handler sends the message)
    if (e.target.closest(".site-header__search-block, .site-header__search, .site-header__search-panel, .collection-search, input[type='search'], input[name='q']")) {
      return;
    }
    // The product page's "< Back": the page is shown in a frame whose own history never grows, so the
    // parent (which keeps the list of pages visited) takes us back. Its href is only the fallback.
    var backLink = e.target.closest && e.target.closest("[data-product-back]");
    if (backLink && !editing && e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)) {
      e.preventDefault();
      e.stopPropagation();
      send({ type: "back", fallback: backLink.getAttribute("data-back") || backLink.getAttribute("href") || "" });
      return;
    }
    var page = storePage(e);
    // Edit mode: a click on a product card selects it (or its part) instead of opening the product
    if (editing && e.target.closest && e.target.closest("[data-tss-card], .product-card-shell")) page = null;
    if (page && (!editing || /^\\/(products|blog|pages|collections|search)(\\/[^/]+)?/.test(page) || /^\\/account/.test(page) || /^\\/(checkout|cart|wishlist)/.test(page))) {
      e.preventDefault();
      e.stopPropagation();
      send({ type: "navigate", path: page });
      return;
    }
    if (!editing) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.target.closest(".tss-handle")) return;
    // A card without its own "Product card" block (the wishlist page, a section with its own code): the theme's
    // card settings open instead, for the part clicked
    var plainCard = e.target.closest(".product-card-shell");
    if (plainCard && !e.target.closest("[data-tss-card]")) {
      var element = cardElementOf(e.target);
      if (element) { send({ type: "card-element", element: element, product: productOf(plainCard) }); return; }
    }
    var section = sectionAt(e.target);
    if (!section) { send({ type: "select", id: "", block: null }); return; }
    var block = blockAt(section, e.target);
    pendingEl = e.target.closest("[data-tss-card]"); // the card clicked keeps the label once it is selected
    send({ type: "select", id: section.getAttribute("data-tss-section"), block: block, product: productOf(pendingEl) });
    // The same part of another card clicked while it is already selected: the customizer has nothing new to say
    if (pendingEl && selected === section.getAttribute("data-tss-section") && cardPath !== null && String(block) === cardPath) { selectedEl = pendingEl; pendingEl = null; drawOverlay(); }
  }, true);

  document.addEventListener("submit", function (e) {
    var form = e.target.closest("form[role='search'], .site-header__search-panel, .collection-search");
    if (form) {
      var input = form.querySelector("input[name='q'], input[type='search']");
      var q = input ? input.value.trim() : "";
      e.preventDefault();
      e.stopPropagation();
      var action = form.getAttribute("action") || "/collections/all";
      var cleanPath = (action.replace(/^https?:\\/\\/[^/]+/, "").replace(/^\\/s\\/[^/]+/, "") || "/collections/all").split("?")[0];
      var path = q ? cleanPath + "?q=" + encodeURIComponent(q) : cleanPath;
      send({ type: "navigate", path: path });
    }
  }, true);
  document.addEventListener("contextmenu", function (e) {
    if (!editing) return;
    e.preventDefault();
    e.stopPropagation();
    var section = sectionAt(e.target);
    if (!section) { send({ type: "context", id: "", block: null, x: e.clientX, y: e.clientY }); return; }
    var block = blockAt(section, e.target);
    send({ type: "context", id: section.getAttribute("data-tss-section"), block: block, x: e.clientX, y: e.clientY });
  }, true);
  // Also stopped from reaching the theme's own submit script (login/register forms), which would
  // disable the button and show "Please wait..." for good, as nothing is ever sent
  document.addEventListener("submit", function (e) { if (editing) { e.preventDefault(); e.stopPropagation(); } }, true);
  document.addEventListener("keydown", function (e) {
    if (editing && e.key === "Escape") send({ type: "escape" });
  });

  // Drag handle (Edit mode only: the handle is hidden otherwise)
  function enhance(el) {
    if (el.__tssReady || el.hasAttribute("data-tss-fixed")) return;
    el.__tssReady = true;
    var id = el.getAttribute("data-tss-section");
    var handle = document.createElement("button");
    handle.type = "button";
    handle.className = "tss-handle";
    handle.setAttribute("aria-label", "Drag to move this section");
    handle.innerHTML = "&#10303; Move";
    el.appendChild(handle);
    handle.addEventListener("pointerdown", function (e) { if (editing) startDrag(e, el, id); });
  }

  function startDrag(e, el, id) {
    e.preventDefault();
    var target = null;
    el.classList.add("tss-dragging");

    function move(ev) {
      target = null;
      var y = ev.clientY;
      var sections = movable();
      for (var i = 0; i < sections.length; i++) {
        var other = sections[i];
        if (other === el) continue;
        var box = other.getBoundingClientRect();
        if (y >= box.top && y <= box.bottom) {
          var after = y > box.top + box.height / 2;
          target = { id: other.getAttribute("data-tss-section"), after: after };
          line.style.top = (after ? box.bottom : box.top) + window.scrollY + "px";
          line.style.display = "block";
          break;
        }
      }
      if (!target) line.style.display = "none";
      if (y < 60) window.scrollBy(0, -12);
      else if (y > window.innerHeight - 60) window.scrollBy(0, 12);
    }

    function end() {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      el.classList.remove("tss-dragging");
      line.style.display = "none";
      if (target) send({ type: "move-section", id: id, target: target.id, after: target.after });
    }

    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
  }

  // ---- small updates from the customizer (no reload) ----

  function swapPending(root) {
    Object.keys(pendingImages).forEach(function (url) {
      root.querySelectorAll('img[src="' + url + '"],video[poster="' + url + '"]').forEach(function (node) {
        node.setAttribute(node.tagName === "VIDEO" ? "poster" : "src", pendingImages[url]);
      });
      root.querySelectorAll('source[srcset="' + url + '"]').forEach(function (node) { node.setAttribute("srcset", pendingImages[url]); });
    });
  }

  // Wait (briefly) for new images so swapping a section never flashes empty
  function preload(root, done) {
    var imgs = [].slice.call(root.querySelectorAll("img[src]"));
    var left = imgs.length, finished = false;
    function finish() { if (!finished) { finished = true; done(); } }
    if (!left) return finish();
    imgs.forEach(function (img) {
      var probe = new Image();
      probe.onload = probe.onerror = function () { if (--left <= 0) finish(); };
      probe.src = img.getAttribute("src");
    });
    setTimeout(finish, 700);
  }

  function runScripts(root) {
    root.querySelectorAll("script").forEach(function (old) {
      var fresh = document.createElement("script");
      fresh.textContent = old.textContent;
      old.replaceWith(fresh);
    });
  }

  function place(el, index) {
    var others = movable().filter(function (x) { return x !== el; });
    if (!others.length) return false;
    if (index >= others.length) others[others.length - 1].after(el);
    else others[Math.max(0, index)].before(el);
    return true;
  }

  function patch(message) {
    var tpl = document.createElement("template");
    tpl.innerHTML = message.html;
    var fresh = tpl.content.querySelector("[data-tss-section]");
    var freshParts = [].slice.call(tpl.content.querySelectorAll("[data-tss-part]"));
    var old = byId(message.id);
    if (!fresh) { if (old) old.remove(); parts(message.id).forEach(function (el) { el.remove(); }); return; }
    swapPending(fresh);
    fresh.querySelectorAll(".tss-anim-fade,.tss-anim-slide-up").forEach(function (x) { x.classList.add("tss-in"); });
    preload(fresh, function () {
      var current = byId(message.id);
      if (current) current.replaceWith(fresh);
      else if (!place(fresh, message.index)) { send({ type: "need-reload" }); return; }
      // The old parts go, the new ones (if any) go just before the section
      parts(message.id).forEach(function (el) { el.remove(); });
      freshParts.forEach(function (el) { fresh.before(el); runScripts(el); });
      runScripts(fresh);
      enhance(fresh);
      select(selected, selectedBlock);
      // The customizer measures "change made -> preview updated" with this
      if (message.token) send({ type: "patched", id: message.id, token: message.token });
    });
  }

  function reorder(ids) {
    var first = movable()[0];
    if (!first) return;
    var marker = document.createComment("tss");
    first.before(marker);
    ids.forEach(function (id) { var el = byId(id); if (el) marker.before(el); });
    marker.remove();
  }

  function addFonts(html) {
    var tpl = document.createElement("template");
    tpl.innerHTML = html || "";
    tpl.content.querySelectorAll("link[rel=stylesheet]").forEach(function (link) {
      var href = link.getAttribute("href");
      var exists = [].some.call(document.querySelectorAll("link[rel=stylesheet]"), function (l) { return l.getAttribute("href") === href; });
      if (!exists) document.head.appendChild(link);
    });
  }

  window.addEventListener("message", function (e) {
    if (e.source !== parent) return;
    var m = e.data;
    if (!m || m.source !== "tss-editor") return;
    if (m.type === "patch") patch(m);
    else if (m.type === "remove") { var el = byId(m.id); if (el) el.remove(); parts(m.id).forEach(function (p) { p.remove(); }); }
    else if (m.type === "order") reorder(m.ids || []);
    // A reorder or removal the customizer timed: "change made -> preview updated"
    if ((m.type === "remove" || m.type === "order") && m.token) send({ type: "patched", id: m.id || "", token: m.token });
    else if (m.type === "select") select(m.id, m.block, m.scroll);
    else if (m.type === "mode") setMode(m.edit);
    else if (m.type === "fonts") addFonts(m.html);
    else if (m.type === "pending-image") { pendingImages[m.url] = m.dataUrl; swapPending(document); }
  });

  all().forEach(enhance);
  select(selected);

  // Keep the scroll position when the preview fully reloads
  if (config.scroll) window.scrollTo(0, config.scroll);
  var timer = null;
  window.addEventListener("scroll", function () {
    clearTimeout(timer);
    timer = setTimeout(function () { send({ type: "scroll", y: Math.round(window.scrollY) }); }, 80);
  }, { passive: true });

  // Edit mode off, a link opened another store page inside the preview: the customizer is told
  window.addEventListener("pagehide", function () { send({ type: "leaving" }); });

  send({ type: "ready" });
})();
</script>
"""


