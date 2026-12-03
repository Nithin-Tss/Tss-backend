"""
The storefront side of multi-currency: which currency this visitor sees, how a base-currency price is shown in
it, the header selector, and the cookie that remembers the choice. Everything is off until the store turns on
`multi_currency_enabled`; until then none of this runs and pages render exactly as before.

The storefront is served in a sandbox (no script access to cookies), so the selector is a plain GET form
(?currency=USD) and the server sets the cookie.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from html import escape

from babel import Locale, UnknownLocaleError
from babel.numbers import get_territory_currencies

from . import money, services

PARAM = "currency"
COOKIE_AGE = 60 * 60 * 24 * 365
GEO_HEADERS = ("HTTP_CF_IPCOUNTRY", "HTTP_X_VERCEL_IP_COUNTRY", "HTTP_CLOUDFRONT_VIEWER_COUNTRY", "HTTP_X_COUNTRY_CODE")
SELECTOR_PLACEHOLDER = "<!--currency-selector-->"
# English is written differently per country (₹1,00,000 vs $100,000), so English visitors get their currency's own
ENGLISH_LOCALES = {"INR": "en_IN", "GBP": "en_GB", "AUD": "en_AU", "CAD": "en_CA", "NZD": "en_NZ", "SGD": "en_SG", "ZAR": "en_ZA"}

_active = ContextVar("fx_display", default=None)


@dataclass(frozen=True)
class Display:
    base: str
    code: str
    rate: Decimal  # display units per 1 base unit, markup not included
    markup: Decimal
    locale: str

    @property
    def converted(self):
        return self.code != self.base

    @property
    def effective_rate(self):
        return self.rate * (1 + self.markup / 100) if self.converted else self.rate

    def format_major(self, value):
        """A base-currency amount in major units (Decimal/str/int), converted and formatted."""
        minor = money.to_minor(Decimal(str(value)), self.base)
        return money.format_price(minor, self.base, self.code, self.locale, rate=self.rate, markup_percent=self.markup)


def current():
    return _active.get()


@contextmanager
def active(display):
    token = _active.set(display)
    try:
        yield display
    finally:
        _active.reset(token)


def cookie_name(store):
    return f"tss_currency_{store.store_slug}"


def _locale_for(code, accept_language):
    tag = (accept_language or "").split(",")[0].split(";")[0].strip().replace("-", "_")
    if tag:
        try:
            locale = Locale.parse(tag)
            if locale.language != "en":
                return str(locale)
            if locale.territory and locale.territory != "US":
                return str(locale)
        except (UnknownLocaleError, ValueError):
            pass
    return ENGLISH_LOCALES.get(code, "en_US")


def _geo_currency(request, allowed):
    for header in GEO_HEADERS:
        country = (request.META.get(header) or "").strip().upper()
        if len(country) == 2 and country.isalpha():
            try:
                codes = get_territory_currencies(country, tender=True)
            except (UnknownLocaleError, ValueError):
                continue
            for code in codes:
                if code in allowed:
                    return code
    return None


def build(store, code, accept_language=""):
    """The Display for `code` in this store, or None when multi-currency is off. Falls back to the base."""
    if not store.multi_currency_enabled:
        return None
    allowed = services.storefront_currencies(store)
    base = allowed[0]
    code = (code or base).upper()
    rate = services.resolved_rate(store, code) if code in allowed else None
    if rate is None:
        code, rate = base, Decimal(1)
    return Display(base, code, rate, Decimal(store.fx_markup_percent or 0), _locale_for(code, accept_language))


def resolve(store, request):
    """This visitor's Display: ?currency=, then their cookie, then their country's currency, then the base."""
    if not store.multi_currency_enabled or request is None:
        return None
    cached = getattr(request, "_fx_display", None)
    if cached is not None:
        return cached[0]
    allowed = services.storefront_currencies(store)
    asked = (request.GET.get(PARAM) or "").strip().upper()
    request._fx_chosen = asked if asked in allowed else None
    saved = (request.COOKIES.get(cookie_name(store)) or "").upper()
    code = request._fx_chosen or (saved if saved in allowed else None) or _geo_currency(request, allowed) or allowed[0]
    display = build(store, code, request.headers.get("Accept-Language", ""))
    request._fx_display = (display,)
    return display


@contextmanager
def for_request(store, request):
    display = resolve(store, request)
    if display is None:
        yield None
    else:
        with active(display) as d:
            yield d


def for_cart(store, cart, request=None):
    """The Display a cart's visitor chose (stored on the cart), for the API calls that have no cookie."""
    if cart is None or not store.multi_currency_enabled:
        return active(None)
    return active(build(store, cart.display_currency, request.headers.get("Accept-Language", "") if request else ""))


def remember(response, request, store):
    """Set the cookie when the visitor just picked a currency, and keep their open cart on it."""
    chosen = getattr(request, "_fx_chosen", None)
    display = resolve(store, request) if store.multi_currency_enabled else None
    if display is None:
        return
    from apps.themes.cart import clean_id, cookie_name as cart_cookie
    from apps.themes.rendering import shop_url

    if chosen:
        response.set_cookie(
            cookie_name(store), chosen, max_age=COOKIE_AGE, path=f"{shop_url(store)}/", samesite="Lax",
            secure=not _debug(),
        )
    cart_id = clean_id(request.COOKIES.get(cart_cookie(store), "")) or clean_id(getattr(request, "_cart_session", ("",))[0] or "")
    if cart_id:
        from apps.commerce.models import Cart

        Cart.objects.filter(store=store, session_id=cart_id).exclude(display_currency=display.code).update(display_currency=display.code)


def _debug():
    from django.conf import settings

    return settings.DEBUG


def selector_html(store, request, display, floating=True):
    options = "".join(
        f'<option value="{escape(c)}"{" selected" if c == display.code else ""}>{escape(c)} {escape(money.currency_info(c)["symbol"])}</option>'
        for c in services.storefront_currencies(store)
    )
    keep = "".join(
        f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">'
        for k in request.GET for v in request.GET.getlist(k) if k != PARAM
    )
    select_style = "border:0;background:transparent;font:inherit;font-size:inherit;color:inherit;cursor:pointer"
    label = '<label style="position:absolute;left:-9999px">Currency</label>'
    # The real form control: it alone is submitted. Without JS it's the only UI (paired with the Go button
    # below); with JS, WIDGET_SCRIPT hides it and drives it from the custom listbox instead.
    select = (
        f'<select name="{PARAM}" aria-label="Currency" onchange="this.form.submit()" class="tss-fx-select" '
        f'style="{select_style}">{options}</select>'
    )
    go_button = '<noscript><button type="submit">Go</button></noscript>'

    if not floating:
        # The theme declared <!--currency-selector--> itself, so it already chose where this sits; just
        # keep it small, neutral and positioned so the dropdown below opens correctly.
        style = (
            "position:relative;display:inline-flex;align-items:center;min-height:32px;gap:6px;padding:4px 10px;"
            "font-size:13px;color:inherit;border:1px solid rgba(128,128,128,.35);border-radius:999px;"
            "background:rgba(128,128,128,.08)"
        )
        return (
            f'<form method="get" action="" data-currency-selector style="{style}">{keep}{label}{select}{go_button}'
            f"</form>{WIDGET_STYLE}{WIDGET_SCRIPT}"
        )

    # No theme slot for it: default to a small pill in the bottom-left corner, clear of the header icons.
    # If the page has an announcement/top bar, WIDGET_SCRIPT moves it to that bar's right side instead - the
    # bar's markup differs per theme, so that's checked against the real DOM, not guessed from the HTML string.
    form = (
        f'<form method="get" action="" data-currency-selector class="tss-fx-pill">{keep}{label}{select}{go_button}</form>'
    )
    pill_style = """
<style>
.tss-fx-pill{position:fixed;left:10px;bottom:10px;left:max(10px,env(safe-area-inset-left));
bottom:max(10px,env(safe-area-inset-bottom));z-index:2147483000;display:inline-flex;align-items:center;
min-height:32px;box-sizing:border-box;gap:6px;padding:4px 10px;font:12px system-ui,sans-serif;
color:#18181b;background:rgba(255,255,255,.85);-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px);
border:1px solid rgba(0,0,0,.12);border-radius:999px;box-shadow:0 1px 4px rgba(0,0,0,.15)}
.tss-fx-pill select{font-size:12px}
@media (prefers-color-scheme:dark){.tss-fx-pill{color:#f4f4f5;background:rgba(24,24,27,.82);border-color:rgba(255,255,255,.18)}}
.tss-fx-pill.tss-fx-in-bar{position:relative;left:auto;bottom:auto;margin-left:auto;color:inherit;
background:rgba(128,128,128,.12);-webkit-backdrop-filter:none;backdrop-filter:none;box-shadow:none}
</style>
"""
    bar_script = """
<script>
(function(){
  var f=document.querySelector('[data-currency-selector]');
  if(!f)return;
  var bar=document.querySelector('[data-announcement-bar],.announcement-bar,.announcement');
  if(!bar)return;
  (bar.querySelector('.announcement-bar__inner')||bar).appendChild(f);
  f.classList.add('tss-fx-in-bar');
})();
</script>
"""
    return form + pill_style + WIDGET_STYLE + bar_script + WIDGET_SCRIPT


# The closed control (pill, in-bar, or theme-slot) inherits or sets its own text colour; its opened list,
# however, gets its own fixed dark, blurred, translucent panel with light text so it stays legible no matter
# what is behind or under it (a red announcement bar, a dark theme, a plain white page, ...).
WIDGET_STYLE = """
<style>
.tss-fx-select option{color:#111;background:#fff}
@media (prefers-color-scheme:dark){.tss-fx-select option{color:#f5f5f5;background:#222}}
.tss-fx-btn{all:unset;box-sizing:border-box;cursor:pointer;font:inherit;font-size:inherit;color:inherit;
display:inline-flex;align-items:center;gap:4px;min-height:32px}
.tss-fx-btn::after{content:"";margin-left:2px;border:4px solid transparent;border-top-color:currentColor;
opacity:.75;transform:translateY(2px)}
.tss-fx-btn:focus-visible{outline:2px solid currentColor;outline-offset:2px;border-radius:4px}
.tss-fx-list{position:absolute;top:100%;left:0;margin:6px 0 0;padding:4px;list-style:none;min-width:100%;
max-height:220px;overflow:auto;z-index:2147483000;background:rgba(0,0,0,.45);-webkit-backdrop-filter:blur(8px);
backdrop-filter:blur(8px);border:1px solid rgba(255,255,255,.25);border-radius:10px;
box-shadow:0 4px 16px rgba(0,0,0,.3);color:#fff;font:12px system-ui,sans-serif;text-shadow:0 1px 1px rgba(0,0,0,.4)}
.tss-fx-opt{padding:6px 10px;border-radius:6px;cursor:pointer;white-space:nowrap}
.tss-fx-opt:hover,.tss-fx-opt.tss-fx-active{background:rgba(255,255,255,.22)}
.tss-fx-opt[aria-selected="true"]{background:rgba(255,255,255,.14);font-weight:600}
</style>
"""

# Progressive enhancement only: replaces the native <select> with a custom button + listbox styled like the
# pill (the native popup can't be made transparent). Without JS none of this runs and the <select> (plus the
# <noscript> Go button) is the entire, fully working UI.
WIDGET_SCRIPT = """
<script>
(function(){
  var form=document.querySelector('[data-currency-selector]');
  if(!form)return;
  var select=form.querySelector('.tss-fx-select');
  if(!select||form.querySelector('.tss-fx-btn'))return;

  select.style.cssText='position:absolute;width:1px;height:1px;padding:0;margin:0;border:0;overflow:hidden;opacity:0';
  select.tabIndex=-1;
  select.setAttribute('aria-hidden','true');

  var uid='tss-fx-listbox';
  var btn=document.createElement('button');
  btn.type='button';
  btn.className='tss-fx-btn';
  btn.setAttribute('aria-haspopup','listbox');
  btn.setAttribute('aria-expanded','false');
  btn.setAttribute('aria-controls',uid);
  var current=select.options[select.selectedIndex];
  btn.textContent=current?current.textContent:'';

  var list=document.createElement('ul');
  list.className='tss-fx-list';
  list.id=uid;
  list.setAttribute('role','listbox');
  list.hidden=true;

  var items=[].slice.call(select.options).map(function(opt,i){
    var li=document.createElement('li');
    li.className='tss-fx-opt';
    li.id=uid+'-'+i;
    li.setAttribute('role','option');
    li.setAttribute('data-value',opt.value);
    li.textContent=opt.textContent;
    if(opt.value===select.value)li.setAttribute('aria-selected','true');
    li.addEventListener('click',function(){choose(opt.value);});
    list.appendChild(li);
    return li;
  });

  function activeItem(){return list.querySelector('.tss-fx-active');}
  function setActive(li){
    items.forEach(function(i){i.classList.remove('tss-fx-active');});
    li.classList.add('tss-fx-active');
    btn.setAttribute('aria-activedescendant',li.id);
    li.scrollIntoView({block:'nearest'});
  }
  function choose(value){
    select.value=value;
    closeList();
    form.submit();
  }
  function openList(){
    list.hidden=false;
    btn.setAttribute('aria-expanded','true');
    setActive(list.querySelector('[aria-selected="true"]')||items[0]);
    document.addEventListener('click',onDocClick,true);
    document.addEventListener('keydown',onKeydown,true);
  }
  function closeList(){
    list.hidden=true;
    btn.setAttribute('aria-expanded','false');
    document.removeEventListener('click',onDocClick,true);
    document.removeEventListener('keydown',onKeydown,true);
  }
  function onDocClick(e){
    if(!form.contains(e.target))closeList();
  }
  function onKeydown(e){
    var cur=activeItem(), idx=items.indexOf(cur);
    if(e.key==='Escape'){closeList();btn.focus();}
    else if(e.key==='ArrowDown'){e.preventDefault();setActive(items[(idx+1+items.length)%items.length]);}
    else if(e.key==='ArrowUp'){e.preventDefault();setActive(items[(idx-1+items.length)%items.length]);}
    else if(e.key==='Enter'||e.key===' '){e.preventDefault();if(cur)choose(cur.getAttribute('data-value'));}
    else if(e.key==='Tab'){closeList();}
  }
  btn.addEventListener('click',function(){list.hidden?openList():closeList();});
  btn.addEventListener('keydown',function(e){
    if(list.hidden&&(e.key==='ArrowDown'||e.key==='ArrowUp')){e.preventDefault();openList();}
  });

  select.insertAdjacentElement('afterend',list);
  select.insertAdjacentElement('afterend',btn);
})();
</script>
"""


def _checkout_notice(html, store, display):
    """On the checkout page, say that converted prices are estimates and what the card is charged in."""
    if not display.converted or 'id="checkout-submit-btn"' not in html or "data-currency-notice" in html:
        return html
    _charge, notice = services.charge_currency(store, display.code)
    marker = html.find('id="checkout-submit-btn"')
    marker = html.rfind("<button", 0, marker)
    if not notice or marker == -1:
        return html
    box = f'<p data-currency-notice role="note" style="font:13px/1.4 system-ui,sans-serif;margin:8px 0">{escape(notice)}</p>'
    return html[:marker] + box + html[marker:]


def inject(html, store, request):
    """Add the currency selector to a rendered storefront page (at <!--currency-selector--> if the theme has it)."""
    display = resolve(store, request)
    if display is None or request.method != "GET" or request.headers.get("Sec-Fetch-Dest") == "iframe":
        return html
    html = _checkout_notice(html, store, display)
    if len(services.storefront_currencies(store)) < 2 or "data-currency-selector" in html:
        return html
    if SELECTOR_PLACEHOLDER in html:
        return html.replace(SELECTOR_PLACEHOLDER, selector_html(store, request, display, floating=False), 1)
    end = html.rfind("</body>")
    form = selector_html(store, request, display)
    return html[:end] + form + html[end:] if end != -1 else html + form
