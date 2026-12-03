"""
Tax rules, shared by checkout, manual orders and drafts.

The rate comes from the most specific TaxRate for the destination (country +
region, then country, then anywhere) and falls back to Store.tax_rate. Tax is
worked out on each line after its share of the order discount, so a line can be
tax-exempt (Product.is_taxable) without disturbing the others, and the cents
always add up: the total is rounded once and then handed out to the lines.

Store.prices_include_tax says whether listed prices already contain the tax. If
so the tax is the part of the price that is tax, and it is not added again.
"""
import json
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from functools import lru_cache

from babel import Locale
import pytz

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
HUNDRED = Decimal(100)


@dataclass
class TaxResult:
    rate: Decimal = ZERO
    total: Decimal = ZERO
    line_taxes: list = field(default_factory=list)
    shipping_tax: Decimal = ZERO


_COUNTRY_ALIASES = {
    "uk": "gb",
    "u.k.": "gb",
    "great britain": "gb",
    "britain": "gb",
    "england": "gb",
    "scotland": "gb",
    "wales": "gb",
    "northern ireland": "gb",
    "usa": "us",
    "u.s.": "us",
    "u.s.a.": "us",
    "united states of america": "us",
    "bharat": "in",
    "deutschland": "de",
    "uae": "ae",
}


def _norm(value):
    return " ".join((value or "").strip().lower().split())


@lru_cache(maxsize=1)
def country_choices():
    """ISO-3166 countries with CLDR English display names, sorted alphabetically."""
    territories = Locale.parse("en").territories
    return tuple(
        {"code": code, "name": territories.get(code, name)}
        for code, name in sorted(
            pytz.country_names.items(),
            key=lambda item: territories.get(item[0], item[1]).lower(),
        )
    )


@lru_cache(maxsize=1)
def country_choices_json():
    """JSON representation of `country_choices()` safe to embed inside a script tag."""
    return json.dumps(list(country_choices()), ensure_ascii=False).replace("</", "<\\/")


@lru_cache(maxsize=1)
def _country_lookup():
    aliases = dict(_COUNTRY_ALIASES)
    by_code = {}
    for entry in country_choices():
        code_lower = entry["code"].lower()
        name_lower = _norm(entry["name"])
        pytz_name = _norm(pytz.country_names.get(entry["code"], ""))
        by_code[code_lower] = entry["name"]
        aliases[code_lower] = code_lower
        aliases[name_lower] = code_lower
        if pytz_name:
            aliases.setdefault(pytz_name, code_lower)
    return aliases, by_code


def normalize_country(value):
    """Canonicalize country names and ISO/postal abbreviations to lowercase ISO-2 codes."""
    cleaned = _norm(value)
    aliases, _ = _country_lookup()
    return aliases.get(cleaned, cleaned)


def canonical_country_name(value):
    """Resolve a country name, ISO-2 code, or common alias to its display country name."""
    cleaned = " ".join((value or "").strip().split())
    if not cleaned:
        return ""
    aliases, by_code = _country_lookup()
    code = aliases.get(cleaned.lower())
    return by_code[code] if code and code in by_code else cleaned


def rate_for(store, country=None, region=None):
    """The tax percentage for a destination."""
    country, region = normalize_country(country), _norm(region)
    best = None
    for rule in store.tax_rates.all():
        rule_country, rule_region = normalize_country(rule.country), _norm(rule.region)
        if rule_country and rule_country != country:
            continue
        if rule_region and (not rule_country or rule_region != region):
            continue
        key = (bool(rule_country), bool(rule_region))
        if best is None or key > best[0]:
            best = (key, rule)
    return Decimal(best[1].rate if best else store.tax_rate or 0)


def allocate(amount, weights):
    """
    Split a money amount across weights in whole cents (largest remainder), so
    the parts add up exactly to the amount. All-zero weights get nothing.
    """
    total_weight = sum(weights, ZERO)
    if amount <= ZERO or total_weight <= ZERO:
        return [ZERO] * len(weights)
    return _spread(amount, [Decimal(w) * amount / total_weight for w in weights])


def _spread(total, raw):
    """Round `raw` shares to cents so that they sum to `total` (already a cent amount)."""
    floors = [(r * 100).to_integral_value(ROUND_FLOOR) for r in raw]
    leftover = int(total * 100 - sum(floors))
    order = sorted(range(len(raw)), key=lambda i: raw[i] * 100 - floors[i], reverse=True)
    for i in order[:max(leftover, 0)]:
        floors[i] += 1
    return [(f / 100).quantize(CENT) for f in floors]


def calculate(store, lines, discount=ZERO, shipping=ZERO, country=None, region=None, exempt=False):
    """
    lines: [{"amount": line total after any line discount, "taxable": bool}]
    discount: order-level discount, shared out over the lines by their amounts.
    Returns a TaxResult: the order total and the tax of each line (and shipping).
    """
    rate = ZERO if exempt else rate_for(store, country, region)
    amounts = [max(Decimal(l["amount"]), ZERO) for l in lines]
    shares = allocate(min(max(Decimal(discount or 0), ZERO), sum(amounts, ZERO)), amounts)
    bases = [a - s if l.get("taxable", True) else ZERO for a, s, l in zip(amounts, shares, lines)]
    bases.append(max(Decimal(shipping or 0), ZERO) if store.tax_shipping else ZERO)

    if rate <= ZERO:
        return TaxResult(rate=rate, line_taxes=[ZERO] * len(lines))

    factor = rate / (HUNDRED + rate) if store.prices_include_tax else rate / HUNDRED
    raw = [b * factor for b in bases]
    total = sum(raw, ZERO).quantize(CENT, ROUND_HALF_UP)
    parts = _spread(total, raw)
    return TaxResult(rate=rate, total=total, line_taxes=parts[:-1], shipping_tax=parts[-1])


def grand_total(store, subtotal, discount, tax, shipping):
    """What the shopper pays. Tax is already inside the prices when the store lists them tax-inclusive."""
    added_tax = ZERO if store.prices_include_tax else tax
    return max(subtotal - discount + added_tax + shipping, ZERO)
