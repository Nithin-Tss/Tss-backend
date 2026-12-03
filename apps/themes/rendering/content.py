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

from .nav import shop_url


SAMPLE_POSTS = [
    {
        "title": "Five summer drinks to make at home", "handle": "five-summer-drinks", "days_ago": 2,
        "category": "Recipes", "tags": ["Summer", "Easy"], "author": "Asha Rao",
        "bio": "Asha writes about food, drink and the people who make them.",
        "excerpt": "Bright, cold and ready in minutes: our favourite drinks for warm evenings.",
        "body": "<p>Long days call for something cold. These five drinks need no special tools.</p>"
                "<h2>1. Mint lemonade</h2><p>Crush a handful of mint with sugar, add lemon juice and top up with "
                "sparkling water.</p><blockquote>Make the syrup the night before and keep it in the fridge.</blockquote>"
                "<h2>2. Cold brew tonic</h2><p>Pour cold brew coffee over tonic and ice for a bitter, fizzy pick-me-up.</p>"
                "<ul><li>Use fresh ice</li><li>Chill the glasses</li><li>Taste before you sweeten</li></ul>",
    },
    {
        "title": "How we choose our ingredients", "handle": "how-we-choose-ingredients", "days_ago": 6,
        "category": "Stories", "tags": ["Sourcing"], "author": "Ben Carter",
        "bio": "Ben looks after the people and farms we buy from.",
        "excerpt": "A look behind the scenes at the farms and makers we work with.",
        "body": "<p>Every ingredient starts with a visit. We meet the growers, taste the harvest and ask how it was made.</p>"
                "<h2>Small batches</h2><p>Buying in small batches means fresher stock and fairer prices.</p>",
    },
    {
        "title": "A beginner's guide to tasting notes", "handle": "guide-to-tasting-notes", "days_ago": 11,
        "category": "Guides", "tags": ["Learn"], "author": "Asha Rao",
        "bio": "Asha writes about food, drink and the people who make them.",
        "excerpt": "Sweet, bright, earthy: learn the words that help you find what you like.",
        "body": "<p>Tasting notes are a shared language. Start with three questions: is it sweet, is it sharp, "
                "what does it remind you of?</p>",
    },
    {
        "title": "Hosting a tasting evening", "handle": "hosting-a-tasting-evening", "days_ago": 18,
        "category": "Guides", "tags": ["Events", "Easy"], "author": "Ben Carter",
        "bio": "Ben looks after the people and farms we buy from.",
        "excerpt": "Everything you need for a relaxed evening with friends, from glasses to snacks.",
        "body": "<p>Pick three to five things to taste, go from light to strong, and keep water close by.</p>",
    },
]


def _date_text(value):
    """"October 14, 2026" (no zero padding, on every OS)."""
    return f"{value:%B} {value.day}, {value.year}"


def _slug_link(base_url, path, name):
    """{"name", "handle", "url"} for a category, tag or author, or None when there is no name."""
    handle = slugify(name or "")
    return {"name": name, "handle": handle, "url": f"{base_url}/blog/{path}/{handle}"} if handle else None


def _sample_post_drop(post, base_url):
    """A sample post as the theme sees a post: what article cards and the article page use."""
    published = timezone.now() - timedelta(days=post["days_ago"])
    words = len(re.sub(r"<[^>]+>", " ", post["body"]).split())
    author = _slug_link(base_url, "author", post["author"])
    author.update(bio=post["bio"], avatar=None)
    return {
        "id": post["handle"],
        "title": post["title"],
        "handle": post["handle"],
        # Sample posts have no page of their own: their links open the blog page, not a "Not found"
        "url": f"{base_url}/blog",
        "excerpt": post["excerpt"],
        "body": Markup(sanitize_embed(post["body"])),
        "cover_image": None,
        "published_at": published,
        "date": _date_text(published),
        "reading_time": max(1, round(words / 200)),
        "author": author,
        "category": _slug_link(base_url, "category", post["category"]),
        "tags": [_slug_link(base_url, "tagged", tag) for tag in post["tags"]],
    }


def published_posts(store):
    """The store's posts that shoppers can read: published, newest first."""
    return BlogPost.objects.filter(
        store=store, status=BlogPost.PUBLISHED, published_at__lte=timezone.now(),
    ).order_by("-published_at", "-created_at")


def _post_drop(post, base_url):
    """A saved post as the theme sees a post (same fields as a sample post)."""
    words = len(re.sub(r"<[^>]+>", " ", post.body or "").split())
    author = _slug_link(base_url, "author", post.author)
    if author:
        author.update(bio="", avatar=None)
    tags = [_slug_link(base_url, "tagged", tag) for tag in post.tags or []]
    return {
        "id": str(post.pk),
        "title": post.title,
        "handle": post.handle,
        "url": f"{base_url}/blog/{post.handle}",
        "excerpt": post.excerpt,
        "body": content_html(post.body, post.store),
        "cover_image": post.cover_image or None,
        "published_at": post.published_at,
        "date": _date_text(post.published_at),
        "reading_time": max(1, round(words / 200)),
        "author": author,
        "category": _slug_link(base_url, "category", post.category),
        "tags": [t for t in tags if t],
    }


def blog_posts(store, base_url, editor):
    """Published posts newest first; sample posts in the customizer preview while there are none."""
    posts = [_post_drop(post, base_url) for post in published_posts(store)]
    if not posts and editor:
        posts = [_sample_post_drop(post, base_url) for post in SAMPLE_POSTS]
    return posts


def _filtered(posts, blog_filter):
    """Posts in a category, with a tag or by an author: (posts, the category, tag or author name)."""
    kind, handle = blog_filter["kind"], blog_filter["handle"]
    if kind == "tagged":
        shown = [p for p in posts if any(t["handle"] == handle for t in p["tags"])]
        name = next((t["name"] for p in shown for t in p["tags"] if t["handle"] == handle), handle)
    else:
        key = "author" if kind == "author" else "category"
        shown = [p for p in posts if p[key] and p[key]["handle"] == handle]
        name = shown[0][key]["name"] if shown else handle
    return shown, name


def _blog_drop(posts, settings, base_url, per_page, page_number, blog_filter=None):
    """The blog page: this page's posts, the categories to filter by, and paging."""
    categories = {}
    for post in posts:
        if post["category"]:
            categories.setdefault(post["category"]["handle"], dict(post["category"], active=False))
    url, active = f"{base_url}/blog", None
    if blog_filter:
        posts, name = _filtered(posts, blog_filter)
        url = f"{base_url}/blog/{blog_filter['kind']}/{blog_filter['handle']}"
        active = {"kind": blog_filter["kind"], "handle": blog_filter["handle"], "name": name}
        if blog_filter["kind"] == "category" and blog_filter["handle"] in categories:
            categories[blog_filter["handle"]]["active"] = True
    pages = max(1, -(-len(posts) // per_page))
    page_number = min(max(1, page_number), pages)
    return {
        "title": settings.get("blog_title") or "Blog",
        "description": settings.get("blog_description") or "",
        # Paging links keep the filter
        "url": url,
        "all_url": f"{base_url}/blog",
        "filter": active,
        "articles": posts[(page_number - 1) * per_page:page_number * per_page],
        "articles_count": len(posts),
        "categories": sorted(categories.values(), key=lambda c: c["name"].lower()),
        "page": page_number,
        "pages": pages,
    }


def _article_drop(posts, index):
    """Post `index` of `posts` with its neighbours and related posts (same category first)."""
    post = dict(posts[index])
    post["previous"] = posts[index + 1] if index + 1 < len(posts) else None  # older
    post["next"] = posts[index - 1] if index > 0 else None  # newer
    others = [p for i, p in enumerate(posts) if i != index]
    same = [p for p in others if post["category"] and p["category"] and p["category"]["handle"] == post["category"]["handle"]]
    post["related"] = (same + [p for p in others if p not in same])[:6]
    return post


SAMPLE_PAGE = {
    "title": "About us",
    "handle": "about-us",
    "body": "<p>Tell your customers who you are. This is a sample page: write your own in Pages.</p>"
            "<h2>Our story</h2><p>Share how the store started and what you care about.</p>"
            "<h2>Get in touch</h2><p>Add your contact details, opening hours or shipping policy here.</p>",
}


def published_pages(store):
    """The store's pages that shoppers can read: visible ones."""
    return StorePage.objects.filter(store=store, status=StorePage.VISIBLE)


_CONTENT_FORM_JS = r"""(function(){
var root=document.currentScript&&document.currentScript.parentNode;if(!root)return;
var STORE_TO=__TO__;
function group(btn){var f=btn.closest("form");if(f)return f;var n=btn.parentElement;
while(n&&n!==root&&!n.querySelector("input,textarea,select"))n=n.parentElement;return n&&n!==root?n:null}
function labelOf(f){var l=f.id&&root.querySelector('label[for="'+f.id+'"]');l=l||f.closest("label");
var t=l?l.textContent:(f.getAttribute("placeholder")||f.name||"");return t.replace(/[\s*:]+$/,"").trim()}
function note(g){var n=g.nextElementSibling;if(!n||!n.hasAttribute("data-content-note")){n=document.createElement("p");
n.setAttribute("data-content-note","");n.setAttribute("role","status");g.parentNode.insertBefore(n,g.nextSibling)}return n}
function send(g){var fields=[].slice.call(g.querySelectorAll("input,textarea,select"));var missing=false,bad=false,lines=[],subject="";
fields.forEach(function(f){var v=(f.value||"").trim();if(f.hasAttribute("required")&&!v)missing=true;
if(f.type==="email"&&v&&!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v))bad=true;
if(v)lines.push(labelOf(f)+": "+v);if(/subject/i.test((f.name||"")+(f.id||"")))subject=v});
var n=note(g);n.hidden=false;
if(missing||bad){n.textContent="Please fill in all required fields with a valid email.";return}
var to=((g.getAttribute&&g.getAttribute("action"))||"").replace(/^mailto:/i,"");
if(!to){var w=root.closest("[data-contact-email]");to=(w&&w.getAttribute("data-contact-email"))||STORE_TO}
if(!to){n.textContent="This form has no email address set up yet.";return}
n.textContent="Opening your email app to send the message...";
window.location.href="mailto:"+encodeURIComponent(to).replace("%40","@")+"?subject="+
encodeURIComponent(subject||"Message from "+location.hostname)+"&body="+encodeURIComponent(lines.join("\n"))}
root.addEventListener("submit",function(e){var f=e.target;if(f&&f.hasAttribute&&f.hasAttribute("data-content-form")){e.preventDefault();send(f)}});
root.addEventListener("click",function(e){var b=e.target.closest&&e.target.closest("button");
if(!b||b.type==="button"||b.closest("form"))return;var g=group(b);if(g){e.preventDefault();send(g)}});
})();"""


_PLATFORM_PATHS = ("/media/", "/static/", "/api/", "/admin/", "/s/")


_CONTENT_LINK = re.compile(r'(<(?:a|img)\b[^>]*?\s(?:href|src)=")(/(?!/)[^"]*)"')


def _store_links(html, base_url):
    """Point the content's single-slash links at the store (/s/<slug>/...). A store on its own domain has the
    /s/<slug> prefix removed again from the response by StoreDomainMiddleware, so they come out as "/..."."""
    def fix(match):
        path = match.group(2)
        if path.startswith(_PLATFORM_PATHS):
            return match.group(0)
        return f'{match.group(1)}{base_url}{path}"'

    return _CONTENT_LINK.sub(fix, html)


def content_html(value, store=None):
    """Page or blog content for the storefront: cleaned (sanitize_embed), links pointed inside the store, plus the
    form script if it has form fields."""
    html = sanitize_embed(value or "")
    if store is not None:
        html = _store_links(html, shop_url(store))
    if "<input" not in html and "<textarea" not in html:
        return Markup(html)
    to = (getattr(store, "contact_email", "") or "").strip()
    to = to if re.fullmatch(r"[^\s@<>\"'?&#,;]+@[^\s@<>\"'?&#,;]+", to) else ""
    script = _CONTENT_FORM_JS.replace("__TO__", json.dumps(to).replace("</", "<\\/"))
    return Markup(html + "<script>" + script + "</script>")


def _page_drop(page, base_url, store=None):
    """A saved page as the theme sees `page`."""
    return {
        "id": str(page.pk),
        "title": page.title,
        "handle": page.handle,
        "url": f"{base_url}/pages/{page.handle}",
        "body": content_html(page.body, store or page.store),
        "published_at": page.published_at,
        "updated_at": page.updated_at,
        "date": _date_text(page.updated_at),
        "seo_title": page.seo_title,
        "seo_description": page.seo_description,
    }


def _sample_page_drop(base_url):
    now = timezone.now()
    return {
        "id": SAMPLE_PAGE["handle"], "title": SAMPLE_PAGE["title"], "handle": SAMPLE_PAGE["handle"],
        "url": f"{base_url}/pages/{SAMPLE_PAGE['handle']}",
        "body": Markup(sanitize_embed(SAMPLE_PAGE["body"])),
        "published_at": now, "updated_at": now, "date": _date_text(now), "seo_title": "", "seo_description": "",
    }


def page_content(store, base_url, handle, editor, template="page"):
    """
    The page to show: the visible one with `handle` (else, in the preview, the first one that uses
    `template`, then the first one); a sample if none.
    """
    pages = published_pages(store)
    page = pages.filter(handle=handle).first() if handle else None
    if page is None and editor:
        ordered = pages.order_by("created_at")
        page = ordered.filter(template="" if template == "page" else template).first() or ordered.first()
    if page is not None:
        return _page_drop(page, base_url, store)
    return _sample_page_drop(base_url) if editor else None

