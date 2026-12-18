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


WISHLIST_PREVIEW_JS = """<script>
(function () {
  if (!window.fetch) return;
  var original = window.fetch.bind(window);
  // Runs before the snippet's own handler sees the reply: on "count 0" the grid becomes the empty state, and a
  // hidden stand-in card keeps the snippet from reloading (the reload is what replays the old snapshot)
  window.fetch = function (url, options) {
    var request = original(url, options);
    if (!/\\/wishlist\\/items\\/?$/.test(String(url))) return request;
    return request.then(function (response) {
      return response.clone().json().then(function (data) {
        var grid = document.querySelector(".wishlist-page__grid");
        if (data && data.count === 0 && grid && !grid.classList.contains("wishlist-page__grid--sample")) {
          var template = document.getElementById("tss-wishlist-empty");
          if (!template || !template.content.firstElementChild) return response;
          var empty = template.content.firstElementChild.cloneNode(true);
          var stub = document.createElement("div");
          stub.className = "wishlist-page__grid";
          stub.hidden = true;
          stub.innerHTML = '<div class="product-card-shell"></div>';
          grid.replaceWith(empty);
          empty.after(stub);
        }
        return response;
      }, function () { return response; });
    });
  };
})();
</script>"""


WISHLIST_SAMPLE_CSS = "<style>.wishlist-page__grid--sample{pointer-events:none;opacity:.85}</style>"


FALLBACK_INDEX = [
    ("fallback-hero", {"type": "hero", "settings": {"height": "small"}}),
    ("fallback-products", {"type": "product-grid", "settings": ALL_PRODUCTS_SETTINGS}),
]


SHOWN_REVIEWS = ("approved", "published")


SECTION_CSS = Markup("""<script>document.documentElement.classList.add("tss-js")</script>
<style>
.tss-wrap{padding-top:var(--tss-pt,0);padding-bottom:var(--tss-pb,0);background:var(--tss-bg,transparent);color:var(--tss-color,inherit);border-radius:var(--tss-radius,0);overflow:clip}
.tss-wrap .section{padding-top:0;padding-bottom:0}
.tss-wrap .page-width{padding-left:var(--tss-px,20px);padding-right:var(--tss-px,20px)}
.page-width{max-width:max(var(--page,1200px),1600px)}
.tss-w-narrow .page-width{max-width:800px}.tss-w-full .page-width{max-width:none}
.tss-align-left{text-align:left}.tss-align-center{text-align:center}.tss-align-right{text-align:right}
.tss-div-top,.tss-div-both{border-top:1px solid var(--line,rgba(0,0,0,.12))}
.tss-div-bottom,.tss-div-both{border-bottom:1px solid var(--line,rgba(0,0,0,.12))}
.tss-hs-small .section-heading{font-size:clamp(18px,2vw,22px)}.tss-hs-small .hero :is(h1,h2.hero__title){font-size:clamp(26px,3.5vw,38px)}
.tss-hs-large .section-heading{font-size:clamp(28px,4vw,42px)}.tss-hs-large .hero :is(h1,h2.hero__title){font-size:clamp(40px,6.5vw,76px)}
.tss-hw-regular :is(.section-heading,h1,h2,h3){font-weight:400}.tss-hw-medium :is(.section-heading,h1,h2,h3){font-weight:500}
.tss-hw-semibold :is(.section-heading,h1,h2,h3){font-weight:600}.tss-hw-bold :is(.section-heading,h1,h2,h3){font-weight:700}
@media (max-width:749px){.tss-vis-desktop{display:none!important}}
@media (min-width:750px){.tss-vis-mobile{display:none!important}}
.tss-js .tss-anim-fade{opacity:0;transition:opacity .7s ease}
.tss-js .tss-anim-slide-up{opacity:0;transform:translateY(28px);transition:opacity .7s ease,transform .7s ease}
.tss-js .tss-in{opacity:1;transform:none}
@media (prefers-reduced-motion:reduce){.tss-js .tss-anim-fade,.tss-js .tss-anim-slide-up{opacity:1;transform:none;transition:none}}

/* Hero */
.hero__media{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.hero--full{min-height:100vh}.hero--v-top{align-items:flex-start}.hero--v-bottom{align-items:flex-end}
.hero--parallax{background-size:cover;background-attachment:fixed}
.hero__inner h1,.hero__inner p{max-width:none}
.hero h2.hero__title{font-size:clamp(32px,5vw,56px);max-width:720px}
.hero__label{font-size:13px!important;text-transform:uppercase;letter-spacing:.12em;margin:0 0 12px!important;opacity:.85}
.hero__buttons{display:flex;flex-wrap:wrap;gap:12px}
.hero__buttons{gap:var(--b-gap,12px)}
.align-center .hero__buttons{justify-content:center}.align-right .hero__buttons{justify-content:flex-end}
.tss-ba-left .hero__buttons{justify-content:flex-start}.tss-ba-center .hero__buttons{justify-content:center}.tss-ba-right .hero__buttons{justify-content:flex-end}
.hero .button.button--outline{background:transparent;color:inherit;border-color:currentColor}

/* Slideshow */
.slideshow--fade .slideshow__track{display:grid;transform:none!important}
.slideshow--fade .slideshow__slide{grid-area:1/1;opacity:0;visibility:hidden;transition:opacity .6s ease,visibility .6s}
.slideshow--fade .slideshow__slide.is-active{opacity:1;visibility:visible}

/* Mobile responsiveness */
html,body{overflow-x:clip}
img,video,iframe,svg{max-width:100%}
.hero :is(h1,h2,p,a){overflow-wrap:anywhere}
@media (max-width:749px){
.hero--small{min-height:240px}.hero--medium{min-height:340px}.hero--large{min-height:440px}.hero--full{min-height:70vh}
.hero--parallax{background-attachment:scroll}
.hero .hero__content{padding:28px 52px 44px!important}
.hero .hero__content>div{max-width:100%}
.hero .hero__content .tss-fs{font-size:min(var(--t-fsm,var(--t-fsd)),7vw);line-height:1.2}
.hero .hero__content .tss-fs :is(h1,h2.hero__title){font-size:min(var(--t-fsm,var(--t-fsd),32px),7.5vw);line-height:1.15;margin:0}
.hero .hero__content .tss-fs p,.hero .hero__content p{font-size:clamp(14px,4vw,17px);line-height:1.45;margin:0}
.hero .button{min-height:42px;padding-left:20px;padding-right:20px;font-size:14px}
.slideshow__arrow{width:34px;height:34px;font-size:16px}
.slideshow__arrow--prev{left:8px}.slideshow__arrow--next{right:8px}
.slideshow__dots{bottom:10px}
.tss-wrap .page-width{padding-left:var(--tss-px,16px);padding-right:var(--tss-px,16px)}
.section-heading{font-size:clamp(20px,6vw,28px)}
}

/* Product lists */
.product-list__sub{color:var(--muted);margin:-12px 0 24px}
.product-list__actions{display:flex;align-items:center;gap:16px;margin-bottom:24px}
.product-list__actions .carousel__controls{margin-bottom:0}
.product-list__view-all{font-weight:600;text-decoration:none;white-space:nowrap}
.card-hover--none .product-card:hover .product-card__media img{transform:none}
.card-hover--lift .product-card{transition:transform .2s ease,box-shadow .2s ease}
.card-hover--lift .product-card:hover{transform:translateY(-4px)}.card-hover--lift .product-card:hover .product-card__media img{transform:none}
.product-card__rating{font-size:13px;color:#B7791F}.product-card__rating span{color:var(--muted)}
.product-card__media{position:relative}
.product-card__media img,.product-card__media .placeholder{object-fit:var(--card-media-fit,contain);object-position:center}
.product__main-image img{width:100%;height:100%;object-fit:contain;object-position:center}
.product__thumb img{width:100%;height:100%;object-fit:contain;object-position:center}
.product__main-image--zoom-hover img{transition:transform .22s ease-out;will-change:transform}
@media (hover:none),(pointer:coarse){.product__main-image--zoom-hover.is-zooming img{transform:none}.product__main-image--zoom-hover.is-zooming{cursor:default}}
.product-card__badges{position:absolute;top:10px;left:10px;z-index:1;display:flex;flex-direction:column;align-items:flex-start;gap:6px}.product-card__badge{padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#141b2d;color:#fff}.product-card__badge--new{background:var(--accent)}
.product-card--sold-out .product-card__media img,.product-card--sold-out .product-card__media .placeholder{opacity:.6}
@media (prefers-reduced-motion:reduce){.product-card .product-card__media img{transition:none}.product-card:hover .product-card__media img{transform:none}}
.product__stock{font-size:14px;font-weight:600;margin:-12px 0 16px}
.product__stock--few{color:#B45309}.product__stock--out{color:var(--muted)}
.product-list__more{display:flex;justify-content:center;margin-top:28px}
.pagination{display:flex;align-items:center;justify-content:center;gap:16px;margin-top:32px}
.collection-toolbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;margin-bottom:24px}
.product-card__tags{display:flex;flex-wrap:wrap;gap:6px}
.product-card__tags span{font-size:11px;padding:2px 8px;border-radius:999px;background:var(--soft);color:var(--muted)}
.product-card__cta{min-height:38px;padding:0 16px;font-size:14px;align-self:flex-start}
.product-card-shell{position:relative;min-width:0}.product-card-shell .product-card{width:100%}
.product-card__wishlist-form{position:absolute;z-index:2;top:calc(var(--card-padding,16px) + 9px);right:calc(var(--card-padding,16px) + 9px);margin:0}
.product-card__wishlist-form{display:flex;align-items:center;gap:6px}
.product__cart-icon{margin:-8px 0 16px}.product__cart-icon .site-header__cart{margin-left:0}
.product-card__cart-area{position:absolute;z-index:2;top:calc(var(--card-padding,16px) + 1px);left:calc(var(--card-padding,16px) + 1px);right:calc(var(--card-padding,16px) + 1px);aspect-ratio:1;pointer-events:none}
.product-card__cart-area--portrait{aspect-ratio:3/4}.product-card__cart-area--landscape{aspect-ratio:4/3}
.product-card__cart{position:absolute;right:12px;bottom:12px;display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;padding:0;border:0;border-radius:50%;background:var(--accent);color:var(--bg);cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.25);text-decoration:none;pointer-events:auto;opacity:0;transform:translateY(6px);transition:opacity .2s,transform .2s}
.product-card-shell:hover .product-card__cart,.product-card__cart:focus-visible,.product-card__cart.is-added{opacity:1;transform:none}
@media (hover:none){.product-card__cart{opacity:1;transform:none}}
.product-card__cart svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.product-card__cart.is-added{background:var(--text)}
.product-card__cart:disabled{opacity:.6;cursor:wait}
.product-card__wishlist-add,.product__wishlist-add{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-width:40px;min-height:40px;padding:8px;border:0;border-radius:50%;background:var(--bg);color:var(--text);cursor:pointer;box-shadow:0 1px 5px rgba(0,0,0,.16)}
.product-card__wishlist-add{transition:transform .15s,box-shadow .15s}.product-card__wishlist-add:hover{transform:scale(1.1);box-shadow:0 2px 8px rgba(0,0,0,.25)}.product-card__wishlist-add:hover svg{stroke:#e11d48}
.product-card__wishlist-add svg,.product__wishlist-add svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.product-card__wishlist-add.is-wishlisted svg,.product-card__wishlist-add[aria-pressed="true"] svg,.product__wishlist-add.is-wishlisted svg,.product__wishlist-add[aria-pressed="true"] svg{fill:#e11d48;stroke:#e11d48}
.product__wishlist-form{margin:-8px 0 20px}.product__wishlist-add{border:1px solid var(--line);border-radius:999px}
.site-header__wishlist-count{display:inline-flex;align-items:center;justify-content:center;min-width:18px;height:18px;margin-left:4px;font-size:12px;font-weight:600}
.wishlist-page{padding:48px 0 64px}
.wishlist-page__empty{padding:48px 24px;text-align:center;border:1px solid var(--line);border-radius:var(--radius)}
.wishlist-page__empty p{color:var(--muted)}
.site-header__search,.site-header__account,.site-header__cart{position:relative;display:inline-flex;align-items:center;justify-content:center;min-width:40px;min-height:40px;margin-left:4px;color:inherit;text-decoration:none;border-radius:50%}
.site-header__search svg,.site-header__account svg,.site-header__cart svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.site-header__cart svg{width:24px;height:24px;stroke-width:1.8}
.site-header__search:hover,.site-header__account:hover,.site-header__cart:hover{background:var(--soft)}
.site-header__search-block{position:relative;display:inline-flex;align-items:center;order:-1;overflow:visible}
.site-header__search{padding:0;border:0;background:transparent;color:inherit;cursor:pointer}
.site-header__search:focus-visible,.site-header__search-input:focus-visible,.site-header__search-submit:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.site-header__search-panel{position:absolute;top:100%;right:0;left:auto;z-index:60;width:min(92vw,520px)}
.site-header__search-panel[hidden]{display:none}
@keyframes tss-search-in{from{opacity:0;transform:translateY(-6px) scale(.98)}to{opacity:1;transform:none}}
.tss-search-overlay{position:fixed;inset:0;z-index:50;background:rgba(15,15,20,.38);-webkit-backdrop-filter:blur(3px);backdrop-filter:blur(3px);animation:tss-fade .2s ease both}
@keyframes tss-fade{from{opacity:0}to{opacity:1}}
html body .site-header .site-header__search-panel{display:flex;flex-wrap:wrap;align-items:stretch;gap:0;width:min(92vw,520px);box-sizing:border-box;margin-top:14px;padding:14px;border:1px solid rgba(0,0,0,.06);border-radius:22px;background:var(--bg,#fff);color:var(--text,#1A1916);box-shadow:0 30px 70px -12px rgba(0,0,0,.35),0 8px 20px rgba(0,0,0,.08);animation:tss-search-in .18s ease both}
html body .site-header .site-header__search-panel[hidden]{display:none}
html body .site-header .site-header__search-row{flex:0 0 100%;display:flex;align-items:center;gap:8px}
html body .site-header .site-header__search-input{flex:1;min-width:0;height:auto;min-height:48px;padding:0 16px 0 46px;border:1.5px solid transparent;border-radius:999px;background-color:var(--soft,#f4f1ec);background-image:url("data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%2024%2024'%20fill='none'%20stroke='%23999'%20stroke-width='2.2'%20stroke-linecap='round'%3E%3Ccircle%20cx='11'%20cy='11'%20r='7'/%3E%3Cline%20x1='20'%20y1='20'%20x2='16.2'%20y2='16.2'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:17px center;background-size:18px;color:var(--text,#1A1916);font:inherit;font-size:15px;transition:border-color .15s,box-shadow .15s,background-color .15s}
html body .site-header .site-header__search-input::placeholder{color:rgba(0,0,0,.42)}
html body .site-header .site-header__search-input:focus,html body .site-header .site-header__search-input:focus-visible{outline:0;background-color:var(--bg,#fff);border-color:var(--accent,#A31736);box-shadow:0 0 0 4px color-mix(in srgb,var(--accent,#A31736) 16%,transparent)}
html body .site-header .site-header__search-input::-webkit-search-cancel-button{cursor:pointer}
html body .site-header .site-header__search-submit,html body .site-header .site-header__actions .site-header__search-submit{height:48px;min-height:48px;padding:0 22px;border:0;border-radius:999px;background:var(--accent,#A31736)!important;color:#fff!important;font:inherit;font-size:14px;font-weight:600;letter-spacing:.01em;cursor:pointer;transition:transform .12s,box-shadow .15s}
html body .site-header .site-header__search-submit:hover{transform:translateY(-1px);box-shadow:0 6px 16px color-mix(in srgb,var(--accent,#A31736) 40%,transparent)}
html body .site-header .site-header__search-submit:active{transform:none}
html body .site-header .tss-suggest{flex:0 0 100%;margin:14px -4px 0;padding:0 4px;max-height:min(62vh,440px);overflow-y:auto;overscroll-behavior:contain;scrollbar-width:thin}
html body .site-header .tss-suggest[hidden]{display:none}
html body .site-header .tss-suggest__label{padding:2px 10px 8px;font-size:11px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:rgba(0,0,0,.45)}
html body .site-header .tss-suggest a.tss-suggest__item{display:flex;align-items:center;gap:14px;padding:9px 10px;margin:0 0 2px;border-radius:14px;color:var(--text,#1A1916)!important;background:transparent!important;text-decoration:none;transition:background .12s,transform .12s}
html body .site-header .tss-suggest a.tss-suggest__item:hover,html body .site-header .tss-suggest a.tss-suggest__item.is-active{background:var(--soft,#f4f1ec)!important}
html body .site-header .tss-suggest a.tss-suggest__item.is-active{transform:translateX(2px)}
html body .site-header .tss-suggest__img{flex:0 0 58px;width:58px;height:58px;padding:4px;box-sizing:border-box;border-radius:12px;object-fit:contain;background:#fff;border:1px solid rgba(0,0,0,.06)}
html body .site-header .tss-suggest__text{flex:1;min-width:0;display:flex;flex-direction:column;gap:3px}
html body .site-header .tss-suggest__title{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;font-size:14px;font-weight:500;line-height:1.3;color:var(--text,#1A1916)!important}
html body .site-header .tss-suggest__title mark{display:inline!important;background:color-mix(in srgb,var(--accent,#A31736) 14%,transparent);color:var(--accent,#A31736)!important;font-weight:700;border-radius:4px;padding:0 2px}
html body .site-header .tss-suggest__meta{font-size:12px;color:rgba(0,0,0,.5)!important}
html body .site-header .tss-suggest__price{flex:0 0 auto;font-size:15px;font-weight:700;color:var(--accent,#A31736)!important;white-space:nowrap}
html body .site-header .tss-suggest a.tss-suggest__all{display:flex;align-items:center;justify-content:center;gap:6px;margin:8px 0 2px;padding:13px;border-radius:14px;background:var(--soft,#f4f1ec)!important;color:var(--accent,#A31736)!important;font-size:14px;font-weight:600;text-decoration:none;transition:background .12s,color .12s}
html body .site-header .tss-suggest a.tss-suggest__all:hover,html body .site-header .tss-suggest a.tss-suggest__all.is-active{background:var(--accent,#A31736)!important;color:#fff!important}
html body .site-header .tss-suggest__empty{padding:26px 10px;text-align:center;font-size:14px;color:rgba(0,0,0,.55)}
.tss-wrap:has(.site-header__search-block){overflow:visible;transform:none!important}
.site-header__cart-count{position:absolute;top:2px;right:0;min-width:18px;height:18px;padding:0 5px;border-radius:9px;background:var(--accent);color:var(--bg);font-size:11px;font-weight:600;line-height:18px;text-align:center}
.site-header__cart-count[hidden]{display:none}
.site-header__actions+.site-header__actions{margin-left:0}
/* The cart icon is 24px inside a 40px tap target: pull it out so it lines up with the page edge, like the logo does on the left */
.site-header__actions:last-child{margin-right:-8px}
html.cart-open{overflow:hidden}
.cart-drawer[hidden]{display:none}
.cart-drawer{position:fixed;inset:0;z-index:1000}
.cart-drawer__overlay{position:absolute;inset:0;background:rgba(0,0,0,.45)}
.cart-drawer__panel{position:absolute;top:0;right:0;bottom:0;width:min(420px,100%);display:flex;flex-direction:column;background:var(--bg);color:var(--text);box-shadow:-8px 0 30px rgba(0,0,0,.18)}
.cart-drawer__head{display:flex;align-items:center;justify-content:space-between;padding:18px 20px;border-bottom:1px solid var(--line)}
.cart-drawer__head h2{margin:0;font-size:20px}
.cart-drawer__close{display:inline-flex;flex:none;align-items:center;justify-content:center;width:36px;height:36px;padding:0;position:relative;z-index:10;border:1px solid #9ca3af;background:#f3f4f6;color:#111827;box-shadow:0 1px 4px rgba(0,0,0,.2);cursor:pointer;border-radius:50%}
.cart-drawer__close svg,.cart-line__remove svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.cart-drawer__body{flex:1;overflow-y:auto;padding:0 20px 20px}
.cart-line{display:grid;grid-template-columns:72px 1fr auto;gap:14px;padding:16px 0;border-bottom:1px solid var(--line)}
.cart-line__image{display:block;width:72px;height:90px;background:var(--soft);border-radius:8px;overflow:hidden}
.cart-line__image img{width:100%;height:100%;object-fit:cover}
.cart-line__info{display:flex;flex-direction:column;gap:6px;min-width:0}
.cart-line__title{font-weight:600;text-decoration:none;color:inherit}
.cart-line__price{color:var(--muted);font-size:14px}
.cart-line__warning{color:#b42318;font-size:13px}
.cart-line__controls{display:flex;align-items:center;gap:10px;margin-top:4px}
.cart-qty{display:inline-flex;align-items:center;border:1px solid var(--line);border-radius:999px}
.cart-qty button{width:32px;height:32px;border:0;background:none;color:inherit;font-size:18px;cursor:pointer}
.cart-qty button:disabled{opacity:.35;cursor:not-allowed}
.cart-qty__value{min-width:28px;text-align:center;font-size:14px}
.cart-line__remove{display:inline-flex;align-items:center;justify-content:center;width:32px;height:32px;border:0;background:none;color:var(--muted);cursor:pointer}
.cart-line__total{font-weight:600;white-space:nowrap}
.cart-summary{padding-top:18px}
.cart-summary__row{display:flex;justify-content:space-between;padding:6px 0}
.cart-summary__muted{color:var(--muted)}
.cart-summary__total{font-weight:700;font-size:18px}
.cart-summary__note{color:var(--muted);font-size:13px;margin:8px 0 14px}
.cart-summary__notice{min-height:1.2em;margin:10px 0 0;color:var(--muted);font-size:14px}
.cart-clear{display:block;margin:8px auto 0;border:0;background:none;color:var(--muted);font-size:14px;text-decoration:underline;cursor:pointer}
.cart-checkout{display:block;width:100%;text-align:center}
.cart-empty{padding:56px 0;text-align:center}
.cart-empty__title{margin:0 0 12px;font-size:24px}
.cart-empty__login{color:var(--muted);margin:0 0 20px}
.cart-page{padding:48px 0 64px}
.cart-page .cart-lines,.cart-page .cart-summary{max-width:760px}

/* Rich text */
.rich-text--narrow{max-width:560px}.rich-text--medium{max-width:780px}.rich-text--wide{max-width:none}
.rich-text.align-center{margin-left:auto;margin-right:auto}.rich-text.align-right{margin-left:auto}
.rich-text__body{color:var(--muted)}
.rich-text__body p{white-space:normal;font-size:inherit;color:inherit;margin:0 0 1em}
.rich-text__body ul,.rich-text__body ol{display:inline-block;text-align:left;padding-left:1.25em}
.rich-text--size-small .rich-text__body{font-size:15px}.rich-text--size-medium .rich-text__body{font-size:18px}.rich-text--size-large .rich-text__body{font-size:21px}
.rich-text--lh-tight .rich-text__body{line-height:1.35}.rich-text--lh-normal .rich-text__body{line-height:1.6}.rich-text--lh-relaxed .rich-text__body{line-height:1.9}
.rich-text__body blockquote{margin:1em 0}
.rich-text--quote-bordered blockquote{border-left:3px solid var(--accent);padding-left:16px;text-align:left}
.rich-text--quote-highlighted blockquote{background:var(--soft);padding:16px 20px;border-radius:12px;font-style:italic}
@media (min-width:750px){.rich-text__body--2col{columns:2;column-gap:40px;text-align:left}}
.rich-text--image{display:grid;gap:32px;align-items:center;max-width:none}
.rich-text__image img{display:block;width:100%;height:auto;border-radius:var(--radius,14px);object-fit:var(--img-fit,cover);object-position:var(--img-focus,center)}
.rich-text__image--square img{aspect-ratio:1/1;height:100%}.rich-text__image--portrait img{aspect-ratio:4/5;height:100%}
.rich-text__image--landscape img{aspect-ratio:3/2;height:100%}.rich-text__image--wide img{aspect-ratio:21/9;height:100%}
.rich-text__image--contain{background:var(--soft)}
@media (min-width:750px){.rich-text--image-left,.rich-text--image-right{grid-template-columns:1fr 1fr}.rich-text--image-right .rich-text__image{order:2}}
.rich-text__button{margin-top:8px}
</style>""")


# A render-time patch for the header/footer on phones, for every store, whatever its own saved header.liquid /
# footer.liquid looks like (no two of them match, and none match the starter - see apps/themes/starter). It never
# touches a store's saved section data, so nothing here can conflict with a store owner's own customization; it only
# forces the outcome on screens up to 768px, where the starter's own header already switches to its drawer.
# !important, on every declaration: a store's own header/footer CSS reaches for !important too (see the starter's
# own "height: var(--logo-height-mobile, 42px) !important"), and !important always wins over a plain declaration
# regardless of specificity or source order, so this patch needs it to have any effect on such a store.
# Each selector also starts with "html body" (one element more than the "body .site-header ..." /
# "body .site-footer ..." selectors every known header.liquid and footer.liquid use), so where a store's own rule
# is !important too, this patch's extra specificity still wins the tie-break.
MOBILE_HEADER_FOOTER_FIX_CSS = Markup("""<style>
/* The cart drawer sits inside .site-header__actions and focuses its close button on opening, so a store's
   "header icon button:focus" colours (white, for a dark header) would hide the X on the drawer */
html body .cart-drawer .cart-drawer__head button.cart-drawer__close.cart-drawer__close{color:#111827!important;background:#f3f4f6!important;box-shadow:0 1px 4px rgba(0,0,0,.2)!important}
html body .cart-drawer .cart-drawer__head button.cart-drawer__close.cart-drawer__close svg{stroke:currentColor!important}
@media (max-width:768px){
/* Logo: never lets a long store name or an oversized image squeeze the hamburger / search / cart next to it */
html body .site-header__logo{flex-shrink:0!important;max-width:60vw!important;overflow:hidden!important;white-space:nowrap!important;text-overflow:ellipsis!important}
html body .site-header__logo img{display:block!important;flex-shrink:0!important;width:auto!important;max-width:100%!important;max-height:48px!important;height:auto!important;object-fit:contain!important}
/* Mobile nav drawer: open state actually ends up shown (transform none / visible), even if a store's own CSS
   never got an "is-open" rule of its own */
html body .site-header__drawer{overflow:hidden!important;overflow:clip!important}
html body .site-header__drawer.is-open{transform:none!important;visibility:visible!important}
html body .site-header__drawer-head{position:sticky!important;top:0!important;z-index:2!important;display:flex!important;align-items:center!important;justify-content:space-between!important}
html body .site-header__nav .site-header__item.is-open>.mega-menu,
html body .site-header__nav [data-nav-item].is-open>.mega-menu{transform:none!important;visibility:visible!important;opacity:1!important;pointer-events:auto!important}
html body .site-header .mega-menu__mobile-head{position:sticky!important;top:0!important;display:flex!important;align-items:center!important;justify-content:space-between!important}
html body .site-header .mega-menu__back{display:inline-flex!important}
/* Menu button: same colour as the search / account / wishlist / cart icons next to it (they all inherit the
   header's text colour), never a browser or store default button colour */
html body .site-header .site-header__hamburger{color:inherit!important}
html body .site-header .site-header__hamburger svg{stroke:currentColor!important}
/* Footer columns: always full width, heading above its links, stacked in source order - never overlapping,
   whatever grid or flex the store's own footer.liquid put them in */
html body .site-footer__top{display:block!important}
html body .site-footer__top>*{width:100%!important;max-width:100%!important;margin-left:0!important;margin-right:0!important;grid-column:auto!important;float:none!important;position:static!important}
html body .site-footer__top>*+*{margin-top:20px!important}
html body .site-footer .site-footer__heading{display:block!important;width:100%!important;float:none!important;order:0!important}
html body .site-footer__panel,html body .site-footer__nav{display:block!important;width:100%!important;float:none!important;order:1!important}
html body .site-footer__panel a,html body .site-footer__nav a{display:block!important;width:100%!important;float:none!important}
}
/* Narrow phones (under 400px): logo + menu button + search + account + wishlist + cart must fit in one row.
   The icons get a little smaller, and the LOGO is the one part allowed to shrink (min-width 0), so the icon
   group, cart included, never shrinks and never goes past the right edge */
@media (max-width:399px){
html body .site-header .site-header__inner{gap:4px!important}
html body .site-header .site-header__logo{flex:0 1 auto!important;min-width:36px!important;max-width:28vw!important}
html body .site-header .site-header__logo img{max-height:36px!important}
html body .site-header .site-header__hamburger{flex:0 0 auto!important;width:36px!important;height:36px!important}
html body .site-header .site-header__hamburger svg{width:20px!important;height:20px!important}
html body .site-header .site-header__actions{flex:0 0 auto!important;gap:0!important;margin-right:0!important}
html body .site-header .site-header__search,html body .site-header .site-header__account,html body .site-header .site-header__wishlist,html body .site-header .site-header__cart{min-width:34px!important;min-height:34px!important;margin-left:0!important}
html body .site-header :is(.site-header__search,.site-header__account,.site-header__wishlist) svg{width:18px!important;height:18px!important}
html body .site-header .site-header__cart svg{width:22px!important;height:22px!important}
}
</style>""")


def _build_content_mobile_css():
    """
    Page and blog content (main-page's .page__body and main-article's .article__body) on phones, whatever the owner
    pasted: side-by-side layouts stack, media and tables never pass the screen, big inline sizes shrink, buttons are
    easy to tap. CSS only, scoped to those two wrappers; the saved HTML is not changed.

    sanitize_embed() writes every style="" as normalised "prop: value" pairs, so attribute selectors can find them.
    Inline styles beat any stylesheet, hence !important. A size counts as big by its first digits (40px+, 3rem+);
    the :not() keeps small pixel values (4px..12px) out of it.
    """
    c = "body :is(.page__body,.article__body)"

    def sel(*tails):
        return ",".join(f"{c} {t}" for t in tails)

    def style(text):
        return f'[style*="{text}"]'

    def src(text):
        return f'iframe[src*="{text}"]'

    def big(prop, prefixes, extra=""):
        return [f'{style(f"{prop}: {p}")}:not({style(f"{prop}: {p}px")}){extra}' for p in prefixes]

    sizes = [*"456789", "10", "11", "12"]
    # The editor's video box (height: 0 and a percentage padding-bottom) keeps its 16:9 ratio
    not_ratio_box = ':not(.responsive-video):not([style*="height: 0"])'
    flex = f":is({style('display: flex')},{style('display: inline-flex')})"
    row = f"{flex}:not({style('flex-direction: column')}):not({style('flex-wrap: wrap')})"
    wrapping = f"{flex}{style('flex-wrap: wrap')}"
    grid = f":is({style('display: grid')},{style('display: inline-grid')})"
    vertical, horizontal, margin = "clamp(16px,5vw,24px)", "16px", "clamp(12px,4vw,20px)"

    rules = [
        # Text
        f"{c}{{font-size:16.5px;line-height:1.7;min-width:0}}",
        f"{sel('h1')}{{font-size:clamp(24px,7vw,32px);line-height:1.2}}",
        f"{sel('blockquote')}{{margin-left:0;margin-right:0;padding:16px 18px}}",
        f"{sel('figure')}{{margin-left:0;margin-right:0}}",
        f"{sel('pre')}{{max-width:100%;overflow-x:auto}}",
        # Side-by-side layouts stack: flex rows (rows that wrap by themselves keep wrapping), then grids
        f"{sel(row)}{{flex-direction:column!important;align-items:stretch!important;"
        "justify-content:flex-start!important;gap:16px!important}",
        f"{sel(row + ' > *')}{{width:100%!important;max-width:100%!important;min-width:0!important;flex:0 0 auto!important}}",
        f"{sel(wrapping + ' > *')}{{max-width:100%!important;min-width:0!important}}",
        f"{sel(grid)}{{grid-template-columns:minmax(0,1fr)!important;grid-template-rows:none!important;"
        "grid-auto-flow:row!important;gap:16px!important}",
        f"{sel(grid + ' > *')}{{grid-column:auto!important;grid-row:auto!important;min-width:0!important}}",
        # Nothing wider than the screen
        f"{sel(style('width'))}{{max-width:100%!important;box-sizing:border-box}}",
        f"{sel(':not(td):not(th)' + style('min-width'))}{{min-width:0!important}}",
        f"{sel('img')}{{max-width:100%!important;height:auto!important}}",
        f"{sel('iframe')}{{width:100%!important;max-width:100%!important;height:auto!important;aspect-ratio:16/9}}",
        # ...but a booking page or a form is not a video, and a map is squarer
        f"{sel(src('calendly'), src('docs.google.com'))}{{aspect-ratio:auto!important;height:600px!important}}",
        f"{sel(src('spotify'), src('soundcloud'))}{{aspect-ratio:auto!important;height:352px!important}}",
        f"{sel(src('maps'))}{{aspect-ratio:4/3!important}}",
        f"{sel('table')}{{display:block;max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch}}",
        f"{sel('th', 'td')}{{padding:10px 12px}}",
        # Big inline font sizes (30px+, 2rem+) shrink; small ones are not matched
        f"{sel(*big('font-size', ['3']), style('font-size: 2.'), style('font-size: 2rem'), style('font-size: 2em'))}"
        "{font-size:clamp(22px,6.5vw,30px)!important;line-height:1.25!important}",
        f"{sel(*big('font-size', sizes))}{{font-size:clamp(24px,8vw,34px)!important;line-height:1.2!important}}",
    ]
    # Big inline padding and margins (40px+) shrink
    for prop in ("padding", "padding-top", "padding-bottom"):
        rules.append(f"{sel(*big(prop, sizes, not_ratio_box))}{{{prop}:{vertical}!important}}")
    for prop in ("padding-left", "padding-right"):
        rules.append(f"{sel(*big(prop, sizes, not_ratio_box))}{{{prop}:{horizontal}!important}}")
    for prop in ("margin-top", "margin-bottom"):
        rules.append(f"{sel(*big(prop, sizes))}{{{prop}:{margin}!important}}")
    rules.append(f"{sel(*big('margin', sizes))}{{margin-top:{margin}!important;margin-bottom:{margin}!important}}")
    for prop in ("margin-left", "margin-right"):
        rules.append(f"{sel(*big(prop, sizes))}{{{prop}:0!important}}")
    rules += [
        # Buttons (a.button is the editor's Button block) and form fields are easy to tap
        f"{sel('a.button', 'button.button')}{{display:flex!important;align-items:center;justify-content:center;"
        "width:100%!important;max-width:100%!important;min-height:48px;box-sizing:border-box!important;"
        "margin-left:0!important;margin-right:0!important;text-align:center}",
        f"{sel('a.button + a.button')}{{margin-top:10px!important}}",
        f"{sel('input:not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button])', 'textarea', 'select')}"
        "{width:100%!important;max-width:100%!important;box-sizing:border-box;font-size:16px;min-height:44px}",
        f"{sel('button')}{{min-height:44px}}",
    ]
    return "<style>@media (max-width:749px){" + "".join(rules) + "}</style>"


CONTENT_MOBILE_CSS = Markup(_build_content_mobile_css())


FONT_BY_KEY = {key: (stack, family, weights) for key, _, stack, family, weights in FONTS}


TYPE_CSS = Markup("""<style>
body{font-family:var(--tss-body-font);font-size:var(--tss-base-size,16px)}
@media (max-width:749px){body{font-size:var(--tss-base-size-m,var(--tss-base-size,16px))}}
.button:focus-visible,.tss-btn .button:focus-visible{outline:2px solid var(--b-focus,var(--accent));outline-offset:2px}
h1,h2,h3,h4,h5,.section-heading,.site-header__logo{font-family:var(--tss-heading-font)}
.tss-wrap[data-hfont] :is(h1,h2,h3,h4,h5,.section-heading){font-family:var(--tss-section-hfont)}
.button,.tss-btn .button{background:var(--b-bg);color:var(--b-tx);border:var(--b-bw) solid var(--b-bd);border-radius:var(--b-r);
  min-height:var(--b-mh);padding:0 var(--b-px);text-decoration:var(--b-dec);width:var(--b-w,auto);font-family:var(--b-ff);
  font-size:var(--b-fs);font-weight:var(--b-fw);text-transform:var(--b-tt);box-shadow:var(--b-sh);
  transition:background var(--b-sp) ease,color var(--b-sp) ease,border-color var(--b-sp) ease,transform var(--b-sp) ease,filter var(--b-sp) ease}
.button:hover,.tss-btn .button:hover{background:var(--b-hbg);color:var(--b-htx);border-color:var(--b-hbd);transform:var(--b-ht);filter:var(--b-hf);opacity:1}
.button:disabled,.button[disabled],.button.button--disabled,.button[aria-disabled="true"],.tss-btn .button:disabled,.tss-btn .button[disabled],.tss-btn .button.button--disabled,.tss-btn .button[aria-disabled="true"]{opacity:var(--b-dis-op,.55);cursor:not-allowed;pointer-events:none;transform:none !important;box-shadow:none !important}
body a.button:not(.button--outline){color:var(--b-tx);text-decoration:var(--b-dec,none)}
body a.button:not(.button--outline):hover,body a.button:not(.button--outline):focus-visible{color:var(--b-htx,var(--b-tx))}
.button.button--outline{background:var(--b2-bg,transparent);color:var(--b2-tx,var(--b-bd));border-color:var(--b2-bd,var(--b-bd))}
.hero--image .button.button--outline,.hero .button.button--outline{background:transparent;color:inherit;border-color:currentColor}
.tss-bi .button{gap:.5em}
.tss-bi-right .button::after,.tss-bi-left .button::before{content:"";width:1.1em;height:1.1em;flex:none;background:currentColor;
  -webkit-mask:var(--b-icon) center/contain no-repeat;mask:var(--b-icon) center/contain no-repeat}
.tss-block.tss-ba-left{text-align:left}.tss-block.tss-ba-center{text-align:center}.tss-block.tss-ba-right{text-align:right}
.tss-fs{font-size:var(--t-fsm,var(--t-fsd))}
@media (min-width:750px){.tss-fs{font-size:var(--t-fsd,var(--t-fsm))}}
.tss-fs :is(h1,h2,h3,h4,p,li,blockquote,summary,b){font-size:inherit}
.tss-txt :is(h1,h2,h3,h4,p,li,blockquote,summary,footer,small){font-family:inherit;font-weight:inherit;font-style:inherit;
  text-transform:inherit;letter-spacing:inherit;word-spacing:inherit;line-height:inherit}
.tss-txt-color :is(h1,h2,h3,h4,p,li,blockquote,summary,footer){color:inherit}
.tss-links a{color:var(--t-link,inherit)}
.tss-link-hover a{text-decoration:none}.tss-link-hover a:hover{text-decoration:underline}
</style>""")


SHADOWS = {"soft": "0 4px 12px rgba(0,0,0,.12)", "strong": "0 10px 24px rgba(0,0,0,.25)"}


TEXT_SHADOWS = {"soft": "0 1px 2px rgba(0,0,0,.25)", "strong": "0 2px 8px rgba(0,0,0,.45)"}


RADII = {"square": "0px", "slight": "6px", "rounded": "12px", "pill": "999px"}


SIZES = {"small": ("36px", "18px", "14px"), "medium": ("46px", "26px", "inherit"), "large": ("56px", "34px", "17px")}


HOVERS = {"none": ("none", "none"), "lift": ("translateY(-2px)", "none"), "darken": ("none", "brightness(.9)"), "grow": ("scale(1.04)", "none")}


_ICON_SVG = {
    "arrow": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    "cart": '<circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/><path d="M2 3h3l2.6 12.4a2 2 0 0 0 2 1.6h8.8a2 2 0 0 0 2-1.6L22 7H6"/>',
    "bag": '<path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4ZM3 6h18M16 10a4 4 0 0 1-8 0"/>',
    "heart": '<path d="M20.8 5.6a5.5 5.5 0 0 0-7.8 0L12 6.6l-1-1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 22l7.8-7.6 1-1a5.5 5.5 0 0 0 0-7.8Z"/>',
    "star": '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9Z"/>',
    "check": '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    "external": '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
    "mail": '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 6-10 7L2 6"/>',
    "phone": '<path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2Z"/>',
    "download": '<path d="M12 3v12M7 10l5 5 5-5M5 21h14"/>',
}


def _icon_url(name):
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">{_ICON_SVG[name]}</svg>'
    )
    return f"url('data:image/svg+xml,{quote(svg)}')"


def _font_stack(key, fallback=None):
    return FONT_BY_KEY.get(key, (fallback, None, None))[0] if key else fallback


def _theme_button(settings):
    """The theme's button defaults, as override values the button builder understands."""
    return {
        "b_style": settings.get("button_style") or "filled",
        "b_bg": settings.get("button_bg") or "",
        "b_text": settings.get("button_text") or "",
        "b_radius": settings.get("button_radius") or "pill",
        "b_hover": settings.get("button_hover") or "darken",
        "b_border": settings.get("button_border") or "",
        "b_border_width": settings.get("button_border_width", 1),
        "b_hover_bg": settings.get("button_hover_bg") or "",
        "b_hover_text": settings.get("button_hover_text") or "",
        "b_hover_border": settings.get("button_hover_border") or "",
        "b_size": settings.get("button_size") or "medium",
        "b_padding_x": settings.get("button_padding_x") or 0,
        "b_font": settings.get("button_font") or "",
        "b_font_size": settings.get("button_font_size") or 0,
        "b_weight": settings.get("button_weight") or "",
        "b_transform": settings.get("button_case") or "",
    }


def _button_vars(o, theme):
    """Every button CSS variable for override values `o` on top of the theme's defaults."""
    def pick(key):
        return o.get(key) or theme.get(key) or ""

    style = pick("b_style") or "filled"
    color = pick("b_bg") or "var(--accent)"
    text = o.get("b_text") or ""
    border = pick("b_border")

    if style == "filled":
        bg, tx, bd = color, text or theme.get("b_text") or "var(--bg)", border or color
    elif style == "outline":
        bg, tx, bd = "transparent", text or color, border or color
    elif style == "soft":
        bg, tx, bd = f"color-mix(in srgb, {color} 14%, transparent)", text or color, border or "transparent"
    else:  # text only, link style
        bg, tx, bd = "transparent", text or color, border or "transparent"

    height, padding, font_size = SIZES.get(pick("b_size") or "medium", SIZES["medium"])
    if style in ("text", "link"):
        height, padding = "auto", "0px"
    if o.get("b_height"):
        height = f"{int(o['b_height'])}px"
    if pick("b_padding_x"):
        padding = f"{int(pick('b_padding_x'))}px"
    if pick("b_font_size"):
        font_size = f"{int(pick('b_font_size'))}px"
    # A section's border width "" (its default) follows the theme's
    border_width = o.get("b_border_width")
    if border_width in (None, ""):
        border_width = theme.get("b_border_width", 1)

    hover_t, hover_f = HOVERS.get(pick("b_hover") or "darken", HOVERS["darken"])
    vars_ = {
        "--b-bg": bg, "--b-tx": tx, "--b-bd": bd,
        "--b-hbg": pick("b_hover_bg") or bg, "--b-htx": pick("b_hover_text") or tx, "--b-hbd": pick("b_hover_border") or bd,
        "--b-mh": height, "--b-px": padding, "--b-fs": font_size,
        "--b-r": RADII.get(pick("b_radius") or "pill", "999px"),
        "--b-bw": f"{int(border_width)}px",
        "--b-dec": "underline" if style == "link" else "none",
        "--b-w": "100%" if o.get("b_full_width") else "auto",
        "--b-ff": _font_stack(pick("b_font"), "inherit"),
        "--b-fw": pick("b_weight") or "600",
        "--b-tt": pick("b_transform") or "none",
        "--b-sh": SHADOWS.get(o.get("b_shadow"), "none"),
        "--b-sp": f"{int(o.get('b_speed', 150) if o.get('b_speed') is not None else 150)}ms",
        "--b-ht": hover_t, "--b-hf": hover_f,
    }
    if o.get("b_gap") is not None:
        vars_["--b-gap"] = f"{int(o['b_gap'])}px"
    if o.get("b_icon") in _ICON_SVG:
        vars_["--b-icon"] = _icon_url(o["b_icon"])
    return vars_


def _has_button_overrides(o):
    defaults = {"b_speed": 150, "b_gap": 12, "b_icon_position": "right", "b_shadow": "none"}
    return any(
        value not in ("", 0, False, None) and value != defaults.get(key)
        for key, value in o.items()
        if key.startswith("b_")
    )


def _style_attr(vars_):
    return ";".join(f"{k}:{v}" for k, v in vars_.items())


TOKEN_COLORS = {"primary": "--text", "accent": "--accent", "background": "--bg"}


def _token(value):
    """A saved token value, or None when it is empty or could break out of the CSS (same rule as customizer.py)."""
    value = str(value or "").strip()
    return value if value and not (_UNSAFE_TOKEN & set(value)) else None


HEADING_SPACING = {"tight": "-0.02em", "normal": "0", "wide": "0.05em", "wider": "0.1em"}


_HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


PANEL_KEYS = (
    "heading_color", "link_color", "border_color", "button_focus_color", "button2_bg", "button2_text", "button2_border",
    "link_underline", "body_weight", "body_line_height", "base_font_size_mobile",
    "heading_line_height", "heading_letter_spacing", "heading_case", "heading_size", "heading_size_mobile",
    "button_border", "button_disabled_opacity", "button_border_width", "button_radius",
    "price_color", "price_sale_color", "price_compare_color", "price_show_compare", "price_size", "price_size_mobile",
    "price_weight",
    "card_bg", "card_border_width", "card_border_color", "card_radius", "card_padding", "card_shadow", "card_image_ratio",
    "card_image_fit", "card_image_padding", "card_text_align", "card_title_size", "card_title_size_mobile",
    "card_title_weight", "card_zoom", "card_title_color", "card_title_lines", "card_title_align", "product_card_gap",
    "product_card_hover_image", "product_card_button_bg", "product_card_button_color", "product_card_button_width",
    "product_card_elements", "sale_badge_position", "sale_badge_style",
    "badge_bg", "badge_text", "badge_new_bg", "badge_corners", "sale_badge_show", "sale_badge_bg", "sale_badge_text",
    "logo_height_mobile", "page_width", "animations_enabled", "animation_speed", "button_press",
    "cart_count_bg", "cart_count_text", "drawer_width", "drawer_bg", "drawer_overlay", "search_submit_bg",
    "search_submit_text", "search_panel_width", "icon_size", "icon_stroke", "input_corners", "input_border_color",
    "input_bg", "input_focus_color", "input_height", "popover_radius", "popover_shadow", "popover_border",
)


_FIELD = "body:not(.template-checkout) :is(.form-input,.newsletter__input):not(#tss)"


_MENU = "body .site-header__nav :is(.site-nav__dropdown,.mega-menu,.site-nav__more):not(#tss)"


_HEADER_ICONS = ":is(.site-header__search,.site-header__account,.site-header__wishlist) svg"


_MOTION = "html.tss-js body :is(.tss-anim-fade,.tss-anim-slide-up)"


MENU_SHADOWS = {"none": "none", "strong": "0 18px 40px rgba(0,0,0,.28)"}


REVEAL_SPEEDS = {"fast": ".35s", "slow": "1.2s"}


BADGE_CORNERS = {"rounded": "6px", "square": "0px"}


_FAVICON_URL = re.compile(r"(?:/|https?://)[^\s\x22\x27<>\x5c]+")


_PRICE = "body :is(.product-card,.product__price) .price:not(.price--compare,.price--muted)"


_SALE_PRICE = "body :is(.product-card,.product__price):has(.price--compare) .price:not(.price--compare,.price--muted)"


_COMPARE_PRICE = "body :is(.product-card,.product__price) .price--compare"


_CARD = "body .product-card.product-card"


_CARD_UNBORDERED = "body .product-card.product-card:not(:where(.cards--bordered) *)"


_THEME_RATIO = ":not(.product-card__media--square,.product-card__media--portrait,.product-card__media--landscape)"


CARD_RATIOS = {"square": "1", "portrait": "3/4", "landscape": "4/3"}


CARD_ALIGN = {"left": "flex-start", "center": "center", "right": "flex-end"}


CARD_MAX_WIDTHS = {"narrow": "12em", "normal": "20em"}


CARD_ELEMENT_SELECTORS = {
    "image": ".product-card__media",
    "vendor": ".product-card__vendor",
    "title": ".product-card__title",
    "rating": ".product-card__rating",
    "price": ".product-card .price,.product-card .product-card__tax",
    "stock": ".product-card__stock",
    "button": ".product-card__cta",
    "wishlist": ".product-card__wishlist-form",
}


def _card_elements_css(value):
    """The order and visibility of the card's elements as CSS: flex `order` on the card, display:none for the ones off."""
    names = [part for part in (value or "").split(",") if part]
    if not names:
        return []
    rules = [
        "body .product-card__stock{font-size:12px;color:#2f7d4f}"
        "body .product-card__stock--out{color:#a51c30}",
    ]
    place = 0
    for part in names:
        name = part.lstrip("-")
        selector = CARD_ELEMENT_SELECTORS.get(name)
        if not selector:
            continue
        scoped = ",".join(f"body {sel.strip()}" if name != "wishlist" else f"body {sel.strip()}" for sel in selector.split(","))
        if part.startswith("-"):
            rules.append(f"{scoped}{{display:none!important}}")
            continue
        place += 1
        if name != "wishlist":
            rules.append(f"{scoped}{{order:{place * 10}}}")
            if name == "price":
                rules.append(f"body .product-card__tags{{order:{place * 10 + 1}}}")
    return rules


def _without_card_element(value, name):
    """
    `value` (a theme's "Card elements" setting, e.g. "image,-vendor,title,...,wishlist") with the
    bare `name` token dropped - an already-hidden "-name" token is left alone (it does nothing either
    way). Used to hide the wishlist heart here too when the "wishlist" app isn't installed, without
    touching the store's saved setting: a reinstall shows it exactly where the owner left it.
    """
    if not value:
        return value
    return ",".join(part for part in value.split(",") if part != name)


def _card_css(uid, children):
    """
    The CSS of a section's "Product card" block: one rule per part the owner changed, scoped to that section's
    cards ([data-pcb="<uid>"]), so a setting changes that part on every card of the section. A part left at its
    defaults adds nothing, so an untouched card looks exactly like the plain card. The selectors start with
    "body" and the section's class so they beat the theme's own card rules (_panel_css).
    """
    scope = f'body [data-pcb="{uid}"] .product-card.product-card'
    rules = []

    def num(settings, key):
        value = settings.get(key)
        return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0

    def hexcolor(settings, key):
        value = settings.get(key)
        return value if isinstance(value, str) and _HEX_COLOR.match(value) else ""

    def add(selector, **declarations):
        decl = [f"{prop.replace('_', '-')}:{value}" for prop, value in declarations.items() if value not in ("", None)]
        if decl:
            rules.append(f"{scope} {selector}{{{';'.join(decl)}}}")

    def text(s):
        """Preset (or custom size), colour: the same for every text part."""
        size = num(s, "size") or TEXT_PRESETS.get(s.get("preset"), 0)
        return {"font_size": f"{size}px" if size > 0 else "", "color": hexcolor(s, "color")}

    def box(s, text_align=False):
        """Width, max width, alignment and padding of a part (what Horizon's Layout and Padding groups say)."""
        align = s.get("align") if s.get("align") in CARD_ALIGN else ""
        fit = s.get("width") == "fit"
        max_width = CARD_MAX_WIDTHS.get(s.get("max_width"), "")
        decl = {}
        if fit:
            decl["width"] = "fit-content"
        elif max_width:
            decl["width"] = "100%"
        decl["max_width"] = max_width
        if fit or max_width:
            decl["align_self"] = CARD_ALIGN.get(align, "flex-start")  # a narrower part sits on the left unless told
        elif align:
            decl["align_self"] = CARD_ALIGN[align]
        if text_align and align:
            decl["text_align"] = align
        for side in ("top", "bottom", "left", "right"):
            if num(s, f"padding_{side}") > 0:
                decl[f"padding_{side}"] = f"{num(s, f'padding_{side}')}px"
        return decl

    for child in children:
        kind, s = child["type"], child["settings"]
        if kind == "card_image":
            decl = {"border_radius": f"{num(s, 'radius')}px" if num(s, "radius") > 0 else ""}
            if s.get("border_style") == "solid":
                decl["border"] = f"{max(num(s, 'border_width'), 1)}px solid {hexcolor(s, 'border_color') or 'var(--line,#ddd)'}"
            for side in ("top", "bottom", "left", "right"):
                if num(s, f"padding_{side}") > 0:  # added to the theme's own image padding
                    decl[f"padding_{side}"] = f"calc(var(--card-media-padding,8px) + {num(s, f'padding_{side}')}px)"
            add(".product-card__media", **decl)
            if s.get("hover_image"):
                # Both pictures sit in the same grid cell; the second one fades in over the first
                add(".product-card__media--hover", display="grid", grid_template_columns="100%", grid_template_rows="100%")
                add(".product-card__media--hover img", grid_area="1/1", min_width="0", min_height="0")
                add(".product-card__media--hover .product-card__hover-img", opacity="0", transition="opacity .25s")
                rules.append(f"{scope}:hover .product-card__media--hover .product-card__hover-img{{opacity:1}}")
        elif kind == "card_badge":
            look = text(s)
            add(".product-card__badge, .product-card__ribbon", font_size=look["font_size"], color=look["color"])
            add(".product-card__badge:not(.product-card__badge--new), .product-card__ribbon",
                background=hexcolor(s, "background"))
            pad = {k: v for k, v in box(s).items() if k.startswith("padding_")}
            add(".product-card__badge, .product-card__ribbon", **pad)
            if s.get("align") == "center":
                add(".product-card__badges", left="50%", transform="translateX(-50%)", align_items="center")
            elif s.get("align") == "right":
                add(".product-card__badges", left="auto", right="10px", align_items="flex-end")
        elif kind == "card_vendor":
            add(".product-card__vendor", **text(s), **box(s, text_align=True))
        elif kind == "card_title":
            lines = num(s, "max_lines") or 2
            decl = {**text(s), **box(s, text_align=True)}
            if s.get("background_on"):
                decl["background"] = hexcolor(s, "background")
            add(".product-card__title", **decl)
            if lines != 2:
                add(".product-card__title", **{"-webkit-line-clamp": str(lines), "min_height": f"{lines * 1.3:g}em"})
        elif kind == "card_rating":
            add(".product-card__rating", **text(s), **box(s, text_align=True))
        elif kind == "card_price":
            look, layout = text(s), box(s, text_align=True)
            add(".price:not(.price--compare, .price--muted)", **look)
            add(".price", **layout)
            if s.get("show_tax"):
                add(".product-card__tax", font_size="11px", color="var(--muted,#888)",
                    align_self=layout.get("align_self"), text_align=layout.get("text_align"),
                    padding_left=layout.get("padding_left"), padding_right=layout.get("padding_right"))
        elif kind == "card_tags":
            add(".product-card__tags span", **text(s))
            add(".product-card__tags", **box(s), justify_content=CARD_ALIGN.get(s.get("align"), ""))
        elif kind == "card_button":
            add(".product-card__cta", color=hexcolor(s, "color"), background=hexcolor(s, "background"), **box(s))
        elif kind == "card_cart_icon":
            add(".product-card__cart", color=hexcolor(s, "color"), background=hexcolor(s, "background"))
    return "".join(rules)


CARD_STYLE_SHADOWS = {"none": "none", "soft": "0 2px 8px rgba(0,0,0,.08)", "medium": "0 6px 18px rgba(0,0,0,.16)"}


CARD_STYLE_RATIOS = {"square": "1", "4x5": "4/5", "3x4": "3/4"}


def _card_style_css(uid, settings):
    """
    The section's card styles (the "cs_" settings of the Product card sidebar) as CSS, scoped to that section's
    cards and the grid that holds them. An option left at its default adds nothing.
    """
    shell = f'body [data-pcb="{uid}"]'
    card = f"{shell} .product-card.product-card"
    grid = f'body :is(.product-list__grid,.product-list__track):has([data-pcb="{uid}"])'
    rules = []

    # Values are checked again here: they go into a <style> tag
    def num(key, low=1):
        value = settings.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= low else None

    def color(key):
        value = settings.get(key)
        return value if isinstance(value, str) and _HEX_COLOR.match(value) else ""

    def add(selector, *declarations):
        decl = ";".join(d for d in declarations if d)
        if decl:
            rules.append(f"{selector}{{{decl}}}")

    # Grid
    tablet = num("cs_columns_tablet")
    if tablet:
        gap = "var(--gap,8px)"
        rules.append(
            f"@media (min-width:601px) and (max-width:899px){{{grid}{{grid-template-columns:repeat({tablet},minmax(0,1fr))}}"
            f"{grid}.product-list__track{{grid-template-columns:none;"
            f"grid-auto-columns:calc((100% - {tablet - 1} * {gap}) / {tablet})}}}}"
        )
    margin = {"left": "0 auto", "right": "auto 0"}.get(settings.get("cs_align"), "auto")
    if num("cs_max_width"):
        add(grid, f"max-width:{num('cs_max_width')}px", f"margin-inline:{margin}")
    if num("cs_card_width"):
        add(shell, f"max-width:{num('cs_card_width')}px", f"margin-inline:{margin}")
    elif settings.get("cs_align") in CARD_ALIGN:
        add(shell, f"margin-inline:{margin}")

    # Card
    width, border_color = num("cs_border_width", 0), color("cs_border_color")
    if width is not None:
        add(card, f"border:{width}px solid {border_color or 'var(--line,#ddd)'}")
    elif border_color:
        add(card, "border-style:solid", f"border-color:{border_color}")
    if border_color:
        add(f"{card}:hover", f"border-color:{border_color}")
    if num("cs_radius", 0) is not None:
        add(card, f"border-radius:{num('cs_radius', 0)}px")
    if num("cs_padding", 0) is not None:
        add(shell, f"--card-padding:{num('cs_padding', 0)}px")  # the heart and cart icon follow it
        add(card, f"padding:{num('cs_padding', 0)}px")
    shadow = CARD_STYLE_SHADOWS.get(settings.get("cs_shadow"))
    if shadow:
        add(f"{card},{card}:hover", f"box-shadow:{shadow}")
    if settings.get("card_hover") == "shadow":
        add(f"{card}:hover", "box-shadow:0 10px 24px rgba(0,0,0,.18)")
        add(f"{card}:hover .product-card__media img", "transform:none")
    ratio = CARD_STYLE_RATIOS.get(settings.get("cs_image_ratio"))
    if ratio:
        add(f"{card} .product-card__media", f"aspect-ratio:{ratio}")
        add(f"{shell} .product-card__cart-area", f"aspect-ratio:{ratio}")
    if settings.get("cs_image_fit") in ("cover", "contain"):
        add(f"{card} .product-card__media img", f"object-fit:{settings['cs_image_fit']}")

    # Typography
    for part, selector in (
        ("title", ".product-card__title"),
        ("price", ".price:not(.price--compare,.price--muted)"),
        ("compare", ".price.price--compare"),
    ):
        size, weight, align = num(f"cs_{part}_size"), settings.get(f"cs_{part}_weight"), settings.get(f"cs_{part}_align")
        add(
            f"{card} {selector}",
            f"color:{color(f'cs_{part}_color')}" if color(f"cs_{part}_color") else "",
            f"font-size:{size}px" if size else "",
            f"font-weight:{weight}" if weight in ("400", "500", "600", "700") else "",
            f"text-align:{align};align-self:stretch" if align in CARD_ALIGN else "",
        )

    # Button
    fill, text = color("cs_button_color"), color("cs_button_text_color")
    button = []
    if settings.get("cs_button_style") == "outline":
        button += ["background:transparent", f"border:1px solid {fill or 'currentColor'}"]
        text = text or fill
    elif settings.get("cs_button_style") == "filled":
        button += [f"background:{fill or 'var(--accent)'}", f"border:1px solid {fill or 'var(--accent)'}"]
        text = text or "var(--bg)"
    elif fill:
        button += [f"background:{fill}", f"border-color:{fill}"]
    if text:
        button.append(f"color:{text}")
    if num("cs_button_radius", 0) is not None:
        button.append(f"border-radius:{num('cs_button_radius', 0)}px")
    if settings.get("cs_button_full") is True:
        button.append("align-self:stretch;width:100%;max-width:none;justify-content:center;text-align:center")
    add(f"{card} .product-card__cta", *button)

    # Badges (the sale ribbon too)
    badges = f"{card} .product-card__badge,{card} .product-card__ribbon"
    if color("cs_badge_color"):
        add(badges, f"background:{color('cs_badge_color')}")
    if num("cs_badge_size"):
        add(badges, f"font-size:{num('cs_badge_size')}px")
    position = settings.get("cs_badge_position")
    heart = settings.get("cs_heart_position")
    if heart not in ("top-left", "top-right"):
        heart = ""
    if position in ("top-left", "top-right", "bottom-left", "bottom-right"):
        # An explicit badge position wins: the heart (right unless set) steps aside if they share a corner
        if position.startswith("top-") and position == (heart or "top-right"):
            heart = "top-left" if position == "top-right" else "top-right"
    elif heart == "top-left":
        # Theme badge position with the heart on the left: the diagonal sale ribbon (top-left by default) moves
        # to the top right, along with the badges stacked under it
        add(f"{card} .product-card__ribbon", "left:auto", "right:-34px", "transform:rotate(45deg)")
        add(f"{card} .product-card__ribbon~.product-card__badges", "top:10px")
    if position in ("top-left", "top-right", "bottom-left", "bottom-right"):
        edge, side = position.split("-")
        other_edge, other_side = "bottom" if edge == "top" else "top", "right" if side == "left" else "left"
        place = f"{other_edge}:auto;{side}:10px;{other_side}:auto;transform:none"
        items = "flex-start" if side == "left" else "flex-end"
        add(f"{card} .product-card__badges", f"{edge}:10px", place, f"align-items:{items}")
        # A set position draws the diagonal sale ribbon as a flat label, with the other badges beside it
        add(f"{card} .product-card__ribbon", f"{edge}:10px", place, "width:auto;padding:3px 10px;border-radius:999px")
        add(f"{card} .product-card__ribbon~.product-card__badges", f"{edge}:42px")

    # Wishlist heart
    if heart in ("top-left", "top-right"):
        side = heart.split("-")[1]
        other = "right" if side == "left" else "left"
        add(f"{shell} .product-card__wishlist-form", f"{side}:calc(var(--card-padding,16px) + 9px)", f"{other}:auto")
    if color("cs_heart_color"):
        add(f"{shell} .product-card__wishlist-add", f"color:{color('cs_heart_color')}")
    size = num("cs_heart_size")
    if size:
        add(f"{shell} .product-card__wishlist-add", f"width:{size}px;height:{size}px;min-width:0;min-height:0;padding:0")
        add(f"{shell} .product-card__wishlist-add svg", f"width:{size // 2}px;height:{size // 2}px")
    return "".join(rules)


def _panel_css(settings):
    """
    Theme settings panel: palette, typography and button-state values as (:root variables, rules).
    Only settings changed from their default add anything, so an untouched store renders as before.
    """
    def ok(key):
        # Saved values are validated on save; check again against the schema before they go into <style>
        value, spec = settings.get(key), THEME_SETTINGS[key]
        if spec["type"] == "color_optional":
            return value if isinstance(value, str) and _HEX_COLOR.match(value) else ""
        if spec["type"] == "select":
            return value if value in spec["options"] else spec["default"]
        if spec["type"] == "checkbox":
            return value if isinstance(value, bool) else spec["default"]
        if spec["type"] == "card_elements":
            return value if isinstance(value, str) and re.fullmatch(r"[a-z,\-]*", value) else ""
        return value if isinstance(value, int) and not isinstance(value, bool) else spec["default"]

    settings = {key: ok(key) for key in PANEL_KEYS}
    vars_, rules = {}, []
    for key, var in (
        ("heading_color", "--tss-heading-color"), ("link_color", "--tss-link-color"), ("border_color", "--line"),
        ("button_focus_color", "--b-focus"), ("button2_bg", "--b2-bg"), ("button2_text", "--b2-tx"),
        ("button2_border", "--b2-bd"),
    ):
        if settings.get(key):
            vars_[var] = settings[key]
    if settings.get("heading_color"):
        rules.append(":where(h1,h2,h3,.section-heading):not(:where(.hero,.slideshow,.site-header,.site-footer,.announcement) *)"
                     "{color:var(--tss-heading-color)}")
    if settings.get("link_color"):
        rules.append(":where(main :is(p,li,blockquote)) a:where(:not(.button)){color:var(--tss-link-color)}")
    if settings.get("link_underline") in ("hover", "none"):
        hover = "underline" if settings["link_underline"] == "hover" else "none"
        rules.append(":where(main :is(p,li,blockquote)) a:where(:not(.button)){text-decoration:none}"
                     f":where(main :is(p,li,blockquote)) a:where(:not(.button)):hover{{text-decoration:{hover}}}")

    body = []
    if settings.get("body_weight") not in (None, "", "400"):
        body.append(f"font-weight:{settings['body_weight']}")
    if settings.get("body_line_height") not in (None, "", "1.55"):
        body.append(f"line-height:{settings['body_line_height']}")
    if body:
        rules.append("body{" + ";".join(body) + "}")
    if settings.get("base_font_size_mobile"):
        # A variable: TYPE_CSS (after this <style>) sets the mobile body size from it
        vars_["--tss-base-size-m"] = f"{int(settings['base_font_size_mobile'])}px"

    heading = []
    if settings.get("heading_line_height") not in (None, "", "1.1"):
        heading.append(f"line-height:{settings['heading_line_height']}")
    if settings.get("heading_letter_spacing") in HEADING_SPACING and settings["heading_letter_spacing"] != "tight":
        heading.append(f"letter-spacing:{HEADING_SPACING[settings['heading_letter_spacing']]}")
    if settings.get("heading_case") not in (None, "", "none"):
        heading.append(f"text-transform:{settings['heading_case']}")
    if heading:
        rules.append("h1,h2,h3{" + ";".join(heading) + "}")
    # "body ..." matches a preset's own rules (e.g. Bold's "body .section-heading"); this <style> comes after them.
    # A section's own heading size or button options (two classes) still win.
    if settings.get("heading_size_mobile"):
        rules.append(f"@media (max-width:749px){{body .section-heading{{font-size:{int(settings['heading_size_mobile'])}px}}}}")
    if settings.get("heading_size"):
        rules.append(f"@media (min-width:750px){{body .section-heading{{font-size:{int(settings['heading_size'])}px}}}}")
    button = []
    if settings.get("button_border"):
        button.append("border-color:var(--b-bd)")
    if settings.get("button_border_width") not in (None, 1):
        button.append("border-width:var(--b-bw)")
    if settings.get("button_radius") not in (None, THEME_SETTINGS["button_radius"]["default"]):
        button.append("border-radius:var(--b-r)")
    if button:
        rules.append("body .button{" + ";".join(button) + "}")

    if settings.get("button_disabled_opacity") not in (None, 55):
        vars_["--b-dis-op"] = f"{int(settings['button_disabled_opacity']) / 100:g}"

    price = []
    if settings.get("price_color"):
        price.append(f"color:{settings['price_color']}")
    if settings.get("price_weight"):
        price.append(f"font-weight:{settings['price_weight']}")
    if price:
        rules.append(f"{_PRICE},body .cart-line__price{{{';'.join(price)}}}")
    if settings.get("price_sale_color"):
        rules.append(f"{_SALE_PRICE}{{color:{settings['price_sale_color']}}}")
    if settings.get("price_compare_color"):
        rules.append(f"{_COMPARE_PRICE}{{color:{settings['price_compare_color']}}}")
    if settings.get("price_show_compare") is False:
        rules.append(f"{_COMPARE_PRICE}{{display:none}}")
    if settings.get("price_size_mobile"):
        rules.append(f"@media (max-width:749px){{{_PRICE}{{font-size:{int(settings['price_size_mobile'])}px}}}}")
    if settings.get("price_size"):
        rules.append(f"@media (min-width:750px){{{_PRICE}{{font-size:{int(settings['price_size'])}px}}}}")

    # Product cards. Background through --card-bg, so a section's own card background (set on the section) still wins
    if settings.get("card_bg"):
        vars_["--card-bg"] = settings["card_bg"]
        rules.append(f"{_CARD}{{background:var(--card-bg)}}")
    unbordered = []
    if settings.get("card_border_width") not in (None, 1) or settings.get("card_border_color"):
        vars_["--card-border"] = f"{int(settings['card_border_width'])}px solid {settings.get('card_border_color') or 'var(--line)'}"
        unbordered.append("border:var(--card-border)")
    if settings.get("card_padding") not in (None, 16):
        vars_["--card-padding"] = f"{int(settings['card_padding'])}px"  # the wishlist heart and cart icon follow it
        unbordered.append("padding:var(--card-padding)")
    if unbordered:
        rules.append(f"{_CARD_UNBORDERED}{{{';'.join(unbordered)}}}")
    card = []
    if settings.get("card_radius") not in (None, 6):
        card.append(f"border-radius:{int(settings['card_radius'])}px")
    if settings.get("card_shadow") in SHADOWS:
        card.append(f"box-shadow:{SHADOWS[settings['card_shadow']]}")
    if settings.get("card_text_align") in ("center", "right"):
        card.append(f"text-align:{settings['card_text_align']}")
        rules.append(f"{_CARD} :is(.price,.product-card__cta,.product-card__rating){{align-self:{CARD_ALIGN[settings['card_text_align']]}}}")
    if card:
        rules.append(f"{_CARD}{{{';'.join(card)}}}")
    if settings.get("card_image_padding") not in (None, 8):
        vars_["--card-media-padding"] = f"{int(settings['card_image_padding'])}px"
    if settings.get("card_image_fit") == "cover":
        vars_["--card-media-fit"] = "cover"
    if settings.get("card_image_ratio") in ("portrait", "landscape"):
        ratio = CARD_RATIOS[settings["card_image_ratio"]]
        rules.append(f"body .product-card__media{_THEME_RATIO}{{aspect-ratio:{ratio}}}"
                     f"body .product-card-shell:has(.product-card__media{_THEME_RATIO}) .product-card__cart-area{{aspect-ratio:{ratio}}}")
    if settings.get("card_title_weight"):
        rules.append(f"{_CARD} .product-card__title{{font-weight:{settings['card_title_weight']}}}")
    if settings.get("card_title_size_mobile"):
        rules.append(f"@media (max-width:749px){{{_CARD} .product-card__title{{font-size:{int(settings['card_title_size_mobile'])}px}}}}")
    if settings.get("card_title_size"):
        rules.append(f"@media (min-width:750px){{{_CARD} .product-card__title{{font-size:{int(settings['card_title_size'])}px}}}}")
    if settings.get("card_zoom") not in (None, 104):
        zoom = int(settings["card_zoom"])
        img = ".product-card:hover .product-card__media img"
        rules.append(f"body {img}{{transform:{f'scale({zoom / 100:g})' if zoom > 100 else 'none'}}}"
                     f"body .card-hover--none {img},body .card-hover--lift {img}{{transform:none}}"
                     f"@media (prefers-reduced-motion:reduce){{body {img}{{transform:none}}}}")

    # Title colour, lines and alignment; space between the parts; the second image on hover
    title = []
    if settings.get("card_title_color"):
        title.append(f"color:{settings['card_title_color']}")
    if settings.get("card_title_align") in CARD_ALIGN:
        title.append(f"text-align:{settings['card_title_align']}")
    if settings.get("card_title_lines") in ("1", "3"):
        lines = int(settings["card_title_lines"])
        title.append(f"-webkit-line-clamp:{lines};min-height:{lines * 1.3:g}em")
    if title:
        rules.append(f"{_CARD} .product-card__title{{{';'.join(title)}}}")
    if settings.get("product_card_gap"):
        vars_["--card-gap"] = f"{int(settings['product_card_gap'])}px"
    if settings.get("product_card_hover_image") is True:
        rules.append("body .product-card__media--hover{display:grid;grid-template-columns:100%;grid-template-rows:100%}"
                     "body .product-card__media--hover img{grid-area:1/1;min-width:0;min-height:0}"
                     "body .product-card__media--hover .product-card__hover-img{opacity:0;transition:opacity .25s}"
                     "body .product-card:hover .product-card__media--hover .product-card__hover-img{opacity:1}")
    # The card's button: colours and width (the text is in snippets/product-card.liquid)
    cta = []
    if settings.get("product_card_button_bg"):
        cta += [f"background:{settings['product_card_button_bg']}", f"border-color:{settings['product_card_button_bg']}"]
    if settings.get("product_card_button_color"):
        cta.append(f"color:{settings['product_card_button_color']}")
    if settings.get("product_card_button_width") == "full":
        cta.append("align-self:stretch;width:100%;justify-content:center;text-align:center")
    if cta:
        rules.append(f"{_CARD} .product-card__cta{{{';'.join(cta)}}}")
    rules.extend(_card_elements_css(settings.get("product_card_elements")))

    # The sale badge: where it sits and its shape (its text is in the card's markup)
    badge_at = settings.get("sale_badge_position")
    badge_style = settings.get("sale_badge_style")
    ribbon = "body .product-card .product-card__ribbon"
    if badge_style == "pill":
        side = "left:auto;right:10px" if badge_at == "top-right" else "left:10px;right:auto"
        rules.append(f"{ribbon}{{top:10px;{side};width:auto;padding:3px 10px;border-radius:999px;transform:none;"
                     "text-transform:none;letter-spacing:0}"
                     f"body .product-card__ribbon~.product-card__badges{{top:{10 if badge_at == 'top-right' else 42}px}}")
    elif badge_at == "top-right":
        rules.append(f"{ribbon}{{left:auto;right:-34px;transform:rotate(45deg)}}"
                     "body .product-card__ribbon~.product-card__badges{top:10px}")

    def colours(selector, *pairs):
        decl = [f"{prop}:{settings[key]}" for key, prop in pairs if settings.get(key)]
        if decl:
            rules.append(f"{selector}{{{';'.join(decl)}}}")

    # Badges
    colours("body .product-card__badge:not(.product-card__badge--new)", ("badge_bg", "background"))
    colours("body .product-card__badge", ("badge_text", "color"))
    colours("body .product-card__badge--new", ("badge_new_bg", "background"))
    if settings.get("badge_corners") in ("rounded", "square"):
        rules.append(f"body .product-card__badge{{border-radius:{BADGE_CORNERS[settings['badge_corners']]}}}")
    if settings.get("sale_badge_show") is False:
        rules.append("body .product-card__ribbon{display:none}body .product-card__ribbon~.product-card__badges{top:10px}")
    colours("body .product-card__ribbon", ("sale_badge_bg", "background"), ("sale_badge_text", "color"))

    # Logo (the header sets the image height on the image itself) and page
    if settings.get("logo_height_mobile"):
        rules.append(f"@media (max-width:749px){{body .site-header__logo img{{height:{int(settings['logo_height_mobile'])}px!important}}}}")
    if settings.get("page_width"):
        rules.append(f"body .page-width{{max-width:{max(int(settings['page_width']), 600)}px}}")

    # Animations: reveal speed, or every motion effect off
    if settings.get("animation_speed") in REVEAL_SPEEDS:
        rules.append(f"{_MOTION}{{transition-duration:{REVEAL_SPEEDS[settings['animation_speed']]}}}")
    if settings.get("animations_enabled") is False:
        rules.append(f"{_MOTION}{{opacity:1;transform:none;transition:none}}body .tss-marquee__track{{animation:none}}"
                     "body .product-card:hover .product-card__media img{transform:none}"
                     "body .product-card .product-card__media img{transition:none}")

    # Buttons: pressed state (hover border is a button variable, see _button_vars)
    if settings.get("button_press") == "shrink":
        rules.append('body .button:active:not(:disabled,[aria-disabled="true"]){transform:scale(.97)}'
                     '@media (prefers-reduced-motion:reduce){body .button:active{transform:none}}')

    # Cart, drawers, search
    colours("body .site-header__cart-count", ("cart_count_bg", "background"), ("cart_count_text", "color"))
    drawer = [f"background:{settings['drawer_bg']}"] if settings.get("drawer_bg") else []
    if settings.get("drawer_width") not in (None, 420):
        drawer.append(f"width:min({int(settings['drawer_width'])}px,100%)")
    if drawer:
        rules.append(f"body .cart-drawer__panel{{{';'.join(drawer)}}}")
    if settings.get("drawer_overlay") not in (None, 45):
        rules.append(f"body .cart-drawer__overlay{{background:rgba(0,0,0,{int(settings['drawer_overlay']) / 100:g})}}")
    colours("body .site-header__search-submit", ("search_submit_bg", "background"), ("search_submit_text", "color"))
    if settings.get("search_panel_width") not in (None, 360):
        rules.append(f"body .site-header__search-panel{{width:min(92vw,{int(settings['search_panel_width'])}px)}}")

    # Header icons (the cart icon is drawn 4px larger)
    icons, cart_icon = [], []
    if settings.get("icon_size") not in (None, 20):
        size = int(settings["icon_size"])
        icons += [f"width:{size}px", f"height:{size}px"]
        cart_icon += [f"width:{size + 4}px", f"height:{size + 4}px"]
    if settings.get("icon_stroke") in ("1.5", "2.5"):
        icons.append(f"stroke-width:{settings['icon_stroke']}")
        cart_icon.append(f"stroke-width:{float(settings['icon_stroke']) - .2:g}")
    if icons:
        rules.append(f"body {_HEADER_ICONS}{{{';'.join(icons)}}}body .site-header__cart svg{{{';'.join(cart_icon)}}}")

    # Input fields
    field = []
    if settings.get("input_corners") in RADII:
        field.append(f"border-radius:{RADII[settings['input_corners']]}")
    if settings.get("input_border_color"):
        field.append(f"border-color:{settings['input_border_color']}")
    if settings.get("input_bg"):
        field.append(f"background:{settings['input_bg']}")
    if settings.get("input_height"):
        field.append(f"height:{int(settings['input_height'])}px;min-height:0")
    if field:
        rules.append(f"{_FIELD}{{{';'.join(field)}}}")
    if settings.get("input_focus_color"):
        focus = settings["input_focus_color"]
        rules.append(f"{_FIELD}:is(:focus,:focus-visible){{border-color:{focus};outline-color:{focus}}}")

    # Header menus (dropdown and mega menu)
    menu = []
    if settings.get("popover_radius") not in (None, 8):
        menu.append(f"border-radius:{int(settings['popover_radius'])}px")
    if settings.get("popover_shadow") in MENU_SHADOWS:
        menu.append(f"box-shadow:{MENU_SHADOWS[settings['popover_shadow']]}")
    if settings.get("popover_border") is False:
        menu.append("border-color:transparent")
    if menu:
        rules.append(f"{_MENU}{{{';'.join(menu)}}}")
    return vars_, rules


_SECTION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _section_css(section_id, s):
    """A section's own custom CSS when it is safe to use (checked again: it may come from Edit code)."""
    css = str(s.get("custom_css") or "").strip()
    if css and len(css) <= 500 and _SECTION_ID.fullmatch(str(section_id)) and custom_css_problem(css) is None:
        return css
    return ""


def store_custom_css(settings):
    """Theme settings > Custom CSS as a <style> tag for storefront pages (never checkout or the admin)."""
    css = str(settings.get("custom_css") or "").strip()
    if not css or len(css) > 1500 or custom_css_problem(css):
        return Markup("")
    return Markup(f'<style data-tss-custom-css>{css}</style>')


def theme_css(settings, tokens=None):
    """
    :root variables for the theme's fonts, base size and button defaults. Saved customizer
    tokens (colours, heading/body font, button radius) take the place of the matching Theme
    settings; this <style> comes after styles.liquid's :root, so its --text, --accent and --bg win.
    """
    root = {
        "--tss-heading-font": _font_stack(settings.get("heading_font"), FONT_BY_KEY["system"][0]),
        "--tss-body-font": _font_stack(settings.get("body_font"), FONT_BY_KEY["system"][0]),
        "--tss-base-size": f"{int(settings.get('base_font_size') or 16)}px",
        **_button_vars({}, _theme_button(settings)),
        # The theme's button colour whatever the button style; presets use it for their highlight colour
        "--tss-button-color": settings.get("button_bg") if _HEX_COLOR.match(str(settings.get("button_bg") or "")) else "var(--accent)",
        "--tss-button-text": settings.get("button_text") if _HEX_COLOR.match(str(settings.get("button_text") or "")) else "var(--bg)",
    }
    panel_vars, panel_rules = _panel_css(settings)
    root.update(panel_vars)
    tokens = tokens or {}
    colors, typography, buttons = (tokens.get(g) or {} for g in ("colors", "typography", "buttons"))
    for name, var in TOKEN_COLORS.items():
        if _token(colors.get(name)):
            root[var] = _token(colors[name])
    for name, var in (("heading_font", "--tss-heading-font"), ("body_font", "--tss-body-font")):
        if _token(typography.get(name)):
            # A font key of the theme ("serif", ...) becomes its stack; anything else is used as written
            root[var] = _font_stack(_token(typography[name]), _token(typography[name]))
    if _token(buttons.get("radius")):
        root["--b-r"] = RADII.get(_token(buttons["radius"]), _token(buttons["radius"]))
    # Every value comes from fixed tables, validated colours/numbers or checked tokens, so it can't break out of <style>
    return Markup(f"<style>:root{{{_style_attr(root)}}}{''.join(panel_rules)}</style>")


def _collect_fonts(data):
    keys = {data["settings"].get("heading_font"), data["settings"].get("body_font")}
    for page in data["templates"].values():
        for section in page["sections"].values():
            if section.get("hidden"):
                continue
            for key in ("t_heading_font", "t_body_font", "b_font"):
                keys.add(section["settings"].get(key))
            for block in section.get("blocks", []):
                if not block.get("hidden"):
                    keys.add(block["settings"].get("t_font"))
                    keys.add(block["settings"].get("b_font"))
    return keys


def google_fonts_link(keys):
    """One stylesheet for just the Google fonts in use (others are system fonts)."""
    families = []
    for key in sorted(k for k in keys if k):
        stack, family, weights = FONT_BY_KEY.get(key, (None, None, None))
        if family:
            families.append(f"family={quote(family).replace('%20', '+')}:wght@{weights}")
    if not families:
        return Markup("")
    href = "https://fonts.googleapis.com/css2?" + "&".join(families) + "&display=swap"
    return Markup(
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
        f'<link rel="stylesheet" href="{escape(href)}">'
    )


def text_attrs(t):
    """(classes, inline style) for a block's text options."""
    classes, style = ["tss-txt"], []
    if t.get("t_font"):
        style.append(f"font-family:{_font_stack(t['t_font'], 'inherit')}")
    if t.get("t_size") or t.get("t_size_mobile"):
        classes.append("tss-fs")
        if t.get("t_size"):
            style.append(f"--t-fsd:{int(t['t_size'])}px")
        if t.get("t_size_mobile"):
            style.append(f"--t-fsm:{int(t['t_size_mobile'])}px")
    if t.get("t_weight"):
        style.append(f"font-weight:{t['t_weight']}")
    if t.get("t_italic"):
        style.append("font-style:italic")
    lines = [name for key, name in (("t_underline", "underline"), ("t_strike", "line-through")) if t.get(key)]
    if lines:
        style.append(f"text-decoration:{' '.join(lines)}")
    if t.get("t_transform"):
        style.append(f"text-transform:{t['t_transform']}")
    if t.get("t_color"):
        classes.append("tss-txt-color")
        style.append(f"color:{t['t_color']}")
    if t.get("t_line_height"):
        style.append(f"line-height:{t['t_line_height']}")
    if t.get("t_letter_spacing"):
        style.append(f"letter-spacing:{int(t['t_letter_spacing'])}px")
    if t.get("t_word_spacing"):
        style.append(f"word-spacing:{int(t['t_word_spacing'])}px")
    if t.get("t_align"):
        style.append(f"text-align:{t['t_align']}")
    if t.get("t_shadow") in TEXT_SHADOWS:
        style.append(f"text-shadow:{TEXT_SHADOWS[t['t_shadow']]}")
    if t.get("t_link_color"):
        classes.append("tss-links")
        style.append(f"--t-link:{t['t_link_color']}")
    if t.get("t_link_hover"):
        classes.append("tss-link-hover")
    return classes, style


def button_attrs(o, theme):
    """(classes, inline style) for button options; nothing when no button option was changed."""
    if not _has_button_overrides(o):
        return [], []
    classes = ["tss-btn"]
    if o.get("b_icon") in _ICON_SVG:
        classes += ["tss-bi", f"tss-bi-{o.get('b_icon_position') or 'right'}"]
    if o.get("b_align"):
        classes.append(f"tss-ba-{o['b_align']}")
    return classes, [_style_attr(_button_vars(o, theme))]


ANIMATION_JS = Markup("""<script>
(function () {
  var els = document.querySelectorAll(".tss-anim-fade,.tss-anim-slide-up");
  if (!("IntersectionObserver" in window)) { els.forEach(function (el) { el.classList.add("tss-in"); }); return; }
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add("tss-in"); io.unobserve(e.target); } });
  }, { threshold: 0.12 });
  els.forEach(function (el) { io.observe(el); });
})();
</script>""")


BLOCKS_JS = Markup("""<script>
(function () {
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function tick() {
    document.querySelectorAll("[data-tss-countdown]").forEach(function (el) {
      var left = new Date(el.getAttribute("data-tss-countdown")).getTime() - Date.now();
      var out = el.querySelector(".tss-countdown__time");
      if (isNaN(left)) return;
      if (left <= 0) { out.textContent = el.getAttribute("data-expired"); el.classList.add("is-over"); return; }
      var s = Math.floor(left / 1000), d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
      out.innerHTML = [[d, "days"], [h, "hours"], [m, "min"], [s % 60, "sec"]].map(function (p, i) {
        return "<span><b>" + (i ? pad(p[0]) : p[0]) + "</b><small>" + p[1] + "</small></span>";
      }).join("");
    });
  }
  tick();
  setInterval(tick, 1000);
})();
</script>""")


CUSTOM_CSS = Markup("""<style>
.tss-blocks{display:grid;gap:var(--tss-gap,20px);grid-template-columns:minmax(0,1fr);align-items:var(--tss-valign,start)}
@media (min-width:750px){.tss-blocks{grid-template-columns:repeat(var(--tss-cols,1),minmax(0,1fr))}}
.tss-extra-blocks{margin-top:32px}
.tss-block{padding-top:var(--tss-bpt,0);padding-bottom:var(--tss-bpb,0);min-width:0}
.tss-block.tss-bw-full{grid-column:1/-1}
.tss-block.tss-bw-narrow>*{max-width:480px}
.tss-block.tss-balign-left{text-align:left}.tss-block.tss-balign-center{text-align:center}.tss-block.tss-balign-right{text-align:right}
.tss-balign-center>*{margin-left:auto;margin-right:auto}.tss-balign-right>*{margin-left:auto}
.tss-divider{border:0;border-top:var(--tss-line,1px) var(--tss-line-style,solid) var(--tss-line-color,var(--line,rgba(0,0,0,.15)));margin:0}
.tss-icon-text{display:flex;flex-direction:column;gap:10px}
.tss-icon-text--left{flex-direction:row;align-items:flex-start;gap:14px;text-align:left}
.tss-icon-text svg{width:32px;height:32px;flex:none;color:var(--accent)}
.tss-balign-center .tss-icon-text--top{align-items:center}.tss-balign-right .tss-icon-text--top{align-items:flex-end}
.tss-icon-text h3{font-size:17px;margin:0}.tss-icon-text p{margin:4px 0 0;color:var(--muted)}
.tss-list{margin:0;padding-left:1.3em;text-align:left;display:inline-block}.tss-list li{margin:.3em 0}
.tss-list--checks{list-style:none;padding-left:0}.tss-list--checks li:before{content:"\\2713";color:var(--accent);font-weight:700;margin-right:.6em}
.tss-quote{margin:0;font-size:20px;line-height:1.5}
.tss-quote footer{margin-top:10px;font-size:14px;color:var(--muted)}
.tss-quote--bordered{border-left:3px solid var(--accent);padding-left:18px;text-align:left}
.tss-quote--highlighted{background:var(--soft);padding:22px 26px;border-radius:14px;font-style:italic}
.tss-social{display:flex;flex-wrap:wrap;gap:10px}
.tss-balign-center .tss-social{justify-content:center}.tss-balign-right .tss-social{justify-content:flex-end}
.tss-social a{padding:8px 14px;border:1px solid var(--line,rgba(0,0,0,.15));border-radius:999px;text-decoration:none;font-size:14px;font-weight:600}
.tss-social a:hover{border-color:currentColor}
.tss-countdown__title{margin:0 0 10px;font-weight:600}
.tss-countdown__time{display:flex;gap:12px;flex-wrap:wrap}
.tss-balign-center .tss-countdown__time{justify-content:center}.tss-balign-right .tss-countdown__time{justify-content:flex-end}
.tss-countdown__time span{display:flex;flex-direction:column;align-items:center;min-width:64px;padding:10px 8px;border-radius:12px;background:var(--soft)}
.tss-countdown__time b{font-size:26px;line-height:1.1}.tss-countdown__time small{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.tss-menu ul{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.tss-menu--horizontal ul{flex-direction:row;flex-wrap:wrap;gap:8px 20px}
.tss-balign-center .tss-menu--horizontal ul{justify-content:center}.tss-balign-right .tss-menu--horizontal ul{justify-content:flex-end}
.tss-menu a{color:inherit;text-decoration:none}.tss-menu a:hover{text-decoration:underline}
.tss-menu__heading{font-size:16px;margin:0 0 10px}
.tss-marquee{overflow:hidden;white-space:nowrap}
.tss-marquee__track{display:inline-flex;animation:tss-marquee var(--tss-marquee-s,20s) linear infinite}
.tss-marquee__track span{padding-right:3em;font-weight:600}
.tss-marquee--pause:hover .tss-marquee__track{animation-play-state:paused}
@keyframes tss-marquee{to{transform:translateX(-50%)}}
@media (prefers-reduced-motion:reduce){.tss-marquee__track{animation:none}}
.tss-jumbo{margin:0;font-weight:800;line-height:1.05;font-family:var(--tss-heading-font)}
.tss-jumbo--large{font-size:clamp(32px,6vw,56px)}.tss-jumbo--xlarge{font-size:clamp(44px,9vw,96px)}.tss-jumbo--huge{font-size:clamp(56px,13vw,160px)}
.tss-accordion{text-align:left}
.tss-accordion details{border-bottom:1px solid var(--line,rgba(0,0,0,.12))}
.tss-accordion summary{cursor:pointer;padding:14px 0;font-weight:600;list-style:none;display:flex;justify-content:space-between;gap:12px}
.tss-accordion summary::-webkit-details-marker{display:none}
.tss-accordion summary:after{content:"+";font-size:20px;line-height:1}.tss-accordion details[open] summary:after{content:"\\2212"}
.tss-accordion details p{margin:0 0 14px;color:var(--muted);white-space:pre-line}
.tss-map iframe{width:100%;height:var(--tss-map-h,360px);border:0;border-radius:12px;display:block}
.tss-video video{display:block;width:100%;max-width:960px;border-radius:12px;background:#000}
.tss-align-center{text-align:center}.tss-align-right{text-align:right}
.tss-align-center .tss-media{margin-left:auto;margin-right:auto}
.tss-align-right .tss-media{margin-left:auto}
.tss-block-heading{margin:0;line-height:1.2}
.tss-text>*:first-child{margin-top:0}.tss-text>*:last-child{margin-bottom:0}
.tss-text ul,.tss-text ol{padding-left:1.25em;display:inline-block;text-align:left}
.tss-image img{display:block;max-width:100%;height:auto;border-radius:12px}
.tss-button--outline{background:transparent!important;color:inherit!important;border:1px solid currentColor}
.tss-collections{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:16px;text-align:left}
.tss-collection{display:flex;align-items:flex-end;min-height:120px;padding:16px;border-radius:12px;background:#F1F3F7;color:inherit;text-decoration:none;font-weight:600}
.tss-collection:hover{background:#E7EBF2}
.tss-embed{max-width:100%;overflow-x:auto}.tss-embed iframe{max-width:100%;border:0}.tss-embed img{max-width:100%;height:auto}
.tss-empty{padding:24px;border:1px dashed #D8DFE8;border-radius:12px;color:#53627E;text-align:center}
.tss-pinfo{margin-top:24px;font-size:var(--pi-fs,16px);text-align:left}
.tss-pinfo__heading{margin:0 0 8px;font-size:1.15em}
.tss-pinfo__item{border-top:1px solid var(--pi-line,var(--line,rgba(0,0,0,.12)))}
.tss-pinfo__item:last-child{border-bottom:1px solid var(--pi-line,var(--line,rgba(0,0,0,.12)))}
.tss-pinfo__title{margin:0;font-size:inherit}
.tss-pinfo__toggle{display:flex;width:100%;align-items:center;justify-content:space-between;gap:12px;min-height:48px;padding:12px 0;
  border:0;background:none;color:inherit;font:inherit;font-weight:600;text-align:left;cursor:pointer}
.tss-pinfo__toggle:focus-visible{outline:2px solid currentColor;outline-offset:2px}
.tss-pinfo__icon{flex:none;width:1.1em;height:1.1em;transition:transform .3s ease}
.tss-pinfo__toggle[aria-expanded="true"] .tss-pinfo__icon{transform:rotate(180deg)}
.tss-pinfo__panel{display:grid;grid-template-rows:1fr}
.tss-js .tss-pinfo__panel{grid-template-rows:0fr;visibility:hidden;transition:grid-template-rows .3s ease,visibility 0s .3s}
.tss-js .tss-pinfo__item.is-open .tss-pinfo__panel{grid-template-rows:1fr;visibility:visible;transition:grid-template-rows .3s ease,visibility 0s}
.tss-pinfo__inner{min-height:0;overflow:hidden}
.tss-pinfo__text{padding:0 0 16px;color:var(--muted,inherit);white-space:pre-line;overflow-wrap:anywhere}
@media (prefers-reduced-motion:reduce){.tss-js .tss-pinfo__panel,.tss-pinfo__icon{transition:none}}
</style>""")


PRODUCT_INFO_JS = Markup("""<script>
document.addEventListener("click", function (e) {
  var button = e.target.closest && e.target.closest(".tss-pinfo__toggle");
  if (!button) return;
  var root = button.closest("[data-product-info]");
  var open = button.getAttribute("aria-expanded") !== "true";
  function set(b, on) {
    b.setAttribute("aria-expanded", on ? "true" : "false");
    b.closest(".tss-pinfo__item").classList.toggle("is-open", on);
  }
  if (open && root.getAttribute("data-multiple") !== "true") {
    root.querySelectorAll('.tss-pinfo__toggle[aria-expanded="true"]').forEach(function (b) { set(b, false); });
  }
  set(button, open);
});
</script>""")


SEARCH_JS = Markup(r"""<script>
(function () {
  function initCommonSearch() {
    // 1. Header search block(s) across any theme
    var searchBlocks = document.querySelectorAll('.site-header__search-block, [data-header-' + 'search]');
    searchBlocks.forEach(function (block) {
      if (block._searchBound) return;
      block._searchBound = true;
      var toggle = block.querySelector('.site-header__search');
      var panel = block.querySelector('.site-header__search-panel');
      var input = block.querySelector('.site-header__search-input, input[type="search"], input[name="q"]');
      var form = block.querySelector('form');

      // Live suggestions: matching products appear under the box as the shopper types
      if (input && form && panel) {
        // A saved theme may carry its own older suggestion list: keep it out of sight, this one replaces it
        block.querySelectorAll('.site-header__search-results').forEach(function (old) {
          old.style.setProperty('display', 'none', 'important');
        });
        var box = document.createElement('div');
        box.className = 'tss-suggest';
        box.hidden = true;
        box.setAttribute('role', 'listbox');
        form.appendChild(box);
        var action = (form.getAttribute('action') || '').replace(/\/collections\/all\/?$/, '').replace(/\/$/, '');
        var timer = null, seq = 0, active = -1;
        function items() { return box.querySelectorAll('a.tss-suggest__item, a.tss-suggest__all'); }
        function setActive(n) {
          var list = items();
          if (!list.length) { active = -1; return; }
          active = (n + list.length) % list.length;
          list.forEach(function (el, i) { el.classList.toggle('is-active', i === active); });
          list[active].scrollIntoView({ block: 'nearest' });
        }
        function hideBox() { box.hidden = true; box.textContent = ''; active = -1; }
        function mark(parent, text, q) {
          var low = text.toLowerCase(), at = low.indexOf(q.toLowerCase());
          if (!q || at < 0) { parent.textContent = text; return; }
          parent.appendChild(document.createTextNode(text.slice(0, at)));
          var m = document.createElement('mark');
          m.textContent = text.slice(at, at + q.length);
          parent.appendChild(m);
          parent.appendChild(document.createTextNode(text.slice(at + q.length)));
        }
        function render(q, data) {
          box.textContent = '';
          var list = (data && data.results) || [];
          if (!list.length) {
            var none = document.createElement('div');
            none.className = 'tss-suggest__empty';
            none.textContent = 'No products found for \u201c' + q + '\u201d';
            box.appendChild(none);
          } else {
            var label = document.createElement('div');
            label.className = 'tss-suggest__label';
            label.textContent = 'Suggestions';
            box.appendChild(label);
            list.slice(0, 6).forEach(function (p) {
              var a = document.createElement('a');
              a.className = 'tss-suggest__item';
              a.href = p.url;
              a.setAttribute('role', 'option');
              if (p.featured_image) {
                var img = document.createElement('img');
                img.className = 'tss-suggest__img';
                img.src = p.featured_image;
                img.alt = '';
                img.loading = 'lazy';
                a.appendChild(img);
              }
              var text = document.createElement('span');
              text.className = 'tss-suggest__text';
              var title = document.createElement('span');
              title.className = 'tss-suggest__title';
              mark(title, p.title || '', q);
              text.appendChild(title);
              if (p.vendor || p.available === false) {
                var meta = document.createElement('span');
                meta.className = 'tss-suggest__meta';
                meta.textContent = p.available === false ? 'Sold out' : p.vendor;
                text.appendChild(meta);
              }
              a.appendChild(text);
              if (p.price_display) {
                var price = document.createElement('span');
                price.className = 'tss-suggest__price';
                price.textContent = p.price_display;
                a.appendChild(price);
              }
              box.appendChild(a);
            });
            var all = document.createElement('a');
            all.className = 'tss-suggest__all';
            all.href = action + '/collections/all?q=' + encodeURIComponent(q);
            all.textContent = 'See all ' + (data.total || list.length) + ' results \u2192';
            box.appendChild(all);
          }
          active = -1;
          box.hidden = false;
        }
        function fetchSuggestions() {
          var q = input.value.trim();
          if (q.length < 2) { seq++; hideBox(); return; }
          var mine = ++seq;
          fetch(action + '/search?format=json&q=' + encodeURIComponent(q))
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (data) { if (mine === seq && data && input.value.trim() === q) render(q, data); })
            .catch(function () {});
        }
        input.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(fetchSuggestions, 180); });
        input.addEventListener('focus', function () { if (input.value.trim().length >= 2 && box.hidden) fetchSuggestions(); });
        input.addEventListener('keydown', function (e) {
          if (box.hidden) return;
          if (e.key === 'ArrowDown') { e.preventDefault(); setActive(active + 1); }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(active < 0 ? -1 : active - 1); }
          else if (e.key === 'Enter' && active >= 0) {
            e.preventDefault();
            e.stopImmediatePropagation();
            items()[active].click();
          } else if (e.key === 'Escape') { hideBox(); }
        });
        document.addEventListener('click', function (e) { if (!block.contains(e.target)) hideBox(); });

        // Dim the page behind the open panel; clicking the dimmed area closes it (the header's own outside-click handler does that)
        var overlay = null;
        function syncOverlay() {
          if (!panel.hidden && !overlay) {
            overlay = document.createElement('div');
            overlay.className = 'tss-search-overlay';
            document.body.appendChild(overlay);
          } else if (panel.hidden && overlay) {
            overlay.remove();
            overlay = null;
            hideBox();
          }
        }
        new MutationObserver(syncOverlay).observe(panel, { attributes: true, attributeFilter: ['hidden'] });
        syncOverlay();
      }

      function executeSearch() {
        if (!input) return;
        var q = input.value.trim();
        input.value = q;
        if (form) {
          // If in theme preview iframe, communicate with parent editor
          if (window.parent && window.parent !== window && window.parent.postMessage) {
            var actionUrl = form.getAttribute('action') || '/collections/all';
            var cleanPath = (actionUrl.replace(/^https?:\/\/[^/]+/, '').replace(/^\/s\/[^/]+/, '') || '/collections/all').split('?')[0];
            var path = q ? cleanPath + '?q=' + encodeURIComponent(q) : cleanPath;
            window.parent.postMessage({
              source: 'tss-preview',
              type: 'navigate',
              path: path
            }, '*');
            return;
          }
          if (typeof form.requestSubmit === 'function') {
            form.requestSubmit();
          } else {
            form.submit();
          }
        }
      }

      // If user clicks the magnifying glass when panel is open, execute search!
      if (toggle && panel && input) {
        toggle.addEventListener('click', function (e) {
          if (!panel.hidden) {
            e.preventDefault();
            e.stopPropagation();
            executeSearch();
            return;
          }
        });
      }

      if (input) {
        input.addEventListener('keydown', function (e) {
          if (e.key === 'Enter') {
            e.preventDefault();
            executeSearch();
          }
        });
      }

      if (form) {
        form.addEventListener('submit', function (e) {
          var q = input ? input.value.trim() : '';
          input.value = q;
          if (window.parent && window.parent !== window && window.parent.postMessage) {
            e.preventDefault();
            var actionUrl = form.getAttribute('action') || '/collections/all';
            var cleanPath = (actionUrl.replace(/^https?:\/\/[^/]+/, '').replace(/^\/s\/[^/]+/, '') || '/collections/all').split('?')[0];
            var path = q ? cleanPath + '?q=' + encodeURIComponent(q) : cleanPath;
            window.parent.postMessage({
              source: 'tss-preview',
              type: 'navigate',
              path: path
            }, '*');
          }
        });
      }
    });

    // 2. Collection page search forms across any theme
    var colForms = document.querySelectorAll('.collection-search, form[role="search"]:not(.site-header__search-panel)');
    colForms.forEach(function (form) {
      if (form._searchBound) return;
      form._searchBound = true;
      var input = form.querySelector('input[type="search"], input[name="q"]');
      var btn = form.querySelector('button[type="submit"], button.button');

      function executeColSearch() {
        if (!input) return;
        var q = input.value.trim();
        input.value = q;
        if (window.parent && window.parent !== window && window.parent.postMessage) {
          var actionUrl = form.getAttribute('action') || window.location.pathname;
          var cleanPath = (actionUrl.replace(/^https?:\/\/[^/]+/, '').replace(/^\/s\/[^/]+/, '') || '/collections/all').split('?')[0];
          var path = q ? cleanPath + '?q=' + encodeURIComponent(q) : cleanPath;
          window.parent.postMessage({
            source: 'tss-preview',
            type: 'navigate',
            path: path
          }, '*');
          return;
        }
        if (typeof form.requestSubmit === 'function') {
          form.requestSubmit();
        } else {
          form.submit();
        }
      }

      if (input) {
        input.addEventListener('keydown', function (e) {
          if (e.key === 'Enter') {
            e.preventDefault();
            executeColSearch();
          }
        });
      }

      if (btn) {
        btn.addEventListener('click', function (e) {
          e.preventDefault();
          executeColSearch();
        });
      }

      form.addEventListener('submit', function (e) {
        var q = input ? input.value.trim() : '';
        input.value = q;
        if (window.parent && window.parent !== window && window.parent.postMessage) {
          e.preventDefault();
          var actionUrl = form.getAttribute('action') || window.location.pathname;
          var cleanPath = (actionUrl.replace(/^https?:\/\/[^/]+/, '').replace(/^\/s\/[^/]+/, '') || '/collections/all').split('?')[0];
          var path = q ? cleanPath + '?q=' + encodeURIComponent(q) : cleanPath;
          window.parent.postMessage({
            source: 'tss-preview',
            type: 'navigate',
            path: path
          }, '*');
        }
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initCommonSearch);
  } else {
    initCommonSearch();
  }
})();
</script>""")


def _stock_config_script(settings):
    oos_flag = "true" if settings.get("disable_out_of_stock_add_to_cart", True) else "false"
    oos_label = escape(str(settings.get("sold_out_button_label") or "Sold out"))
    return Markup(f'<script id="tss-stock-config" type="application/json">{{"disable_out_of_stock": {oos_flag}, "sold_out_label": "{oos_label}"}}</script>')

