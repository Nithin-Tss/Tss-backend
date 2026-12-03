import re
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rest_framework import serializers

from apps.catalog.models import EXTRA_FIELDS
from apps.core.rbac import TAX_VIEW
from apps.currency import money, services as fx

from .access import member_roles, membership_permissions
from .models import Store
from .services import platform_membership

UNIT_SYSTEMS = ["metric", "imperial"]
WEIGHT_UNITS = ["kg", "g", "lb", "oz"]
AUTO_FULFILL = ["all", "gift_cards", "none"]
RETURN_STARTS_FROM = ["delivery", "fulfillment", "order"]
RETURN_SHIPPING = ["free", "customer_pays"]
PRIVACY_MODES = ["automated", "always", "off"]
CONSENT_MODES = ["hidden", "unchecked", "prechecked"]
FIELD_MODES = ["hidden", "optional", "required"]
FULL_NAME_MODES = ["first_last", "last_only"]
MAX_CANCELLATION_MINUTES = 60 * 24 * 30
MAX_RETURN_DAYS = 365
MAX_FX_RATE_OVERRIDE = Decimal("1000000")


class StoreSerializer(serializers.ModelSerializer):
    storeId = serializers.UUIDField(source="store_id", read_only=True)
    storeName = serializers.CharField(source="store_name", max_length=200)
    storeSlug = serializers.SlugField(
        source="store_slug",
        max_length=100,
        required=False,
    )
    domain = serializers.CharField(read_only=True)
    createdAt = serializers.DateTimeField(source="created_at", read_only=True)
    fieldLabels = serializers.JSONField(source="field_labels", required=False)
    contactEmail = serializers.EmailField(source="contact_email", required=False, allow_blank=True, max_length=254)
    phone = serializers.CharField(required=False, allow_blank=True, max_length=30)
    address = serializers.CharField(required=False, allow_blank=True, max_length=500)
    currency = serializers.CharField(required=False, max_length=3)
    baseCurrency = serializers.CharField(source="base_currency", read_only=True)
    enabledCurrencies = serializers.ListField(
        source="enabled_currencies", child=serializers.CharField(max_length=3), required=False, max_length=200
    )
    multiCurrencyEnabled = serializers.BooleanField(source="multi_currency_enabled", required=False)
    rateCurrencies = serializers.SerializerMethodField()  # currencies with a live exchange rate
    fxMarkupPercent = serializers.DecimalField(
        source="fx_markup_percent", max_digits=5, decimal_places=2, min_value=0, max_value=50, required=False
    )
    # BUG-070: manual rate per enabled currency, e.g. {"EUR": "0.95"}; overrides the automatic rate for this
    # store only. A missing/blank entry means "use the automatic rate."
    fxRateOverrides = serializers.JSONField(source="fx_rate_overrides", required=False)
    fxAutoRates = serializers.SerializerMethodField()  # the automatic rate per currency, for reference only
    backupRegion = serializers.CharField(source="backup_region", required=False, allow_blank=True, max_length=60)
    unitSystem = serializers.ChoiceField(source="unit_system", choices=UNIT_SYSTEMS, required=False)
    weightUnit = serializers.ChoiceField(source="weight_unit", choices=WEIGHT_UNITS, required=False)
    timezone = serializers.CharField(required=False, max_length=64)
    orderPrefix = serializers.CharField(source="order_prefix", required=False, allow_blank=True, max_length=10)
    orderSuffix = serializers.CharField(source="order_suffix", required=False, allow_blank=True, max_length=10)
    autoFulfill = serializers.ChoiceField(source="auto_fulfill", choices=AUTO_FULFILL, required=False)
    autoArchive = serializers.BooleanField(source="auto_archive", required=False)
    cancellationsEnabled = serializers.BooleanField(source="cancellations_enabled", required=False)
    cancellationWindowMinutes = serializers.IntegerField(
        source="cancellation_window_minutes", required=False, min_value=1, max_value=MAX_CANCELLATION_MINUTES
    )
    returnsEnabled = serializers.BooleanField(source="returns_enabled", required=False)
    returnWindowDays = serializers.IntegerField(
        source="return_window_days", required=False, allow_null=True, min_value=1, max_value=MAX_RETURN_DAYS
    )
    returnWindowStartsFrom = serializers.ChoiceField(
        source="return_window_starts_from", choices=RETURN_STARTS_FROM, required=False
    )
    returnWindowExtendWeekends = serializers.BooleanField(source="return_window_extend_weekends", required=False)
    returnShipping = serializers.ChoiceField(source="return_shipping", choices=RETURN_SHIPPING, required=False)
    restockingFeePercent = serializers.DecimalField(
        source="restocking_fee_percent", max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False
    )
    cookieBanner = serializers.ChoiceField(source="cookie_banner", choices=PRIVACY_MODES, required=False)
    dataSharingOptOut = serializers.ChoiceField(source="data_sharing_opt_out", choices=PRIVACY_MODES, required=False)
    networkIntelligence = serializers.BooleanField(source="network_intelligence", required=False)
    checkoutEmailMarketing = serializers.ChoiceField(
        source="checkout_email_marketing", choices=CONSENT_MODES, required=False
    )
    checkoutSmsMarketing = serializers.ChoiceField(
        source="checkout_sms_marketing", choices=CONSENT_MODES, required=False
    )
    doubleOptInEmail = serializers.BooleanField(source="double_opt_in_email", required=False)
    doubleOptInSms = serializers.BooleanField(source="double_opt_in_sms", required=False)
    showSignInLinks = serializers.BooleanField(source="show_sign_in_links", required=False)
    storeCreditEnabled = serializers.BooleanField(source="store_credit_enabled", required=False)
    checkoutRequireLogin = serializers.BooleanField(source="checkout_require_login", required=False)
    checkoutFullName = serializers.ChoiceField(source="checkout_full_name", choices=FULL_NAME_MODES, required=False)
    checkoutCompany = serializers.ChoiceField(source="checkout_company", choices=FIELD_MODES, required=False)
    checkoutAddress2 = serializers.ChoiceField(source="checkout_address2", choices=FIELD_MODES, required=False)
    checkoutPhone = serializers.ChoiceField(source="checkout_phone", choices=FIELD_MODES, required=False)
    taxRate = serializers.DecimalField(source="tax_rate", max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False)
    pricesIncludeTax = serializers.BooleanField(source="prices_include_tax", required=False)
    taxShipping = serializers.BooleanField(source="tax_shipping", required=False)
    shippingFlatRate = serializers.DecimalField(source="shipping_flat_rate", max_digits=10, decimal_places=2, min_value=0, required=False)
    freeShippingThreshold = serializers.DecimalField(
        source="free_shipping_threshold", max_digits=12, decimal_places=2, min_value=0, required=False, allow_null=True
    )
    role = serializers.SerializerMethodField()
    roles = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()

    class Meta:
        model = Store
        fields = [
            "storeId", "storeName", "storeSlug", "domain", "status", "createdAt", "fieldLabels",
            "contactEmail", "phone", "address", "currency", "baseCurrency", "enabledCurrencies",
            "multiCurrencyEnabled", "rateCurrencies", "fxMarkupPercent", "fxRateOverrides", "fxAutoRates",
            "backupRegion", "unitSystem",
            "weightUnit", "timezone", "orderPrefix", "orderSuffix", "autoFulfill", "autoArchive",
            "cancellationsEnabled", "cancellationWindowMinutes", "returnsEnabled", "returnWindowDays",
            "returnWindowStartsFrom", "returnWindowExtendWeekends", "returnShipping", "restockingFeePercent",
            "cookieBanner", "dataSharingOptOut", "networkIntelligence", "checkoutEmailMarketing",
            "checkoutSmsMarketing", "doubleOptInEmail", "doubleOptInSms", "showSignInLinks", "storeCreditEnabled",
            "checkoutRequireLogin", "checkoutFullName", "checkoutCompany", "checkoutAddress2", "checkoutPhone",
            "taxRate", "pricesIncludeTax", "taxShipping", "shippingFlatRate", "freeShippingThreshold",
            "role", "roles", "permissions",
        ]
        read_only_fields = ["status"]

    def to_representation(self, store):
        data = super().to_representation(store)
        # The tax rate is only shown to people who may view tax configuration
        if "taxRate" in data and self.context.get("request") is not None:
            if TAX_VIEW not in data["permissions"]:
                del data["taxRate"]
        return data

    def get_rateCurrencies(self, store):
        return sorted(fx.load_rates())

    def get_fxAutoRates(self, store):
        base = fx.base_currency(store)
        return {code: str(fx.get_rate(base, code)) for code in fx.load_rates() if code != base}

    def validate_fxRateOverrides(self, value):
        """Reject non-positive/unreasonable rates; a blank or missing entry resets that currency to automatic."""
        if not isinstance(value, dict):
            raise serializers.ValidationError("Rate overrides must be an object.")

        cleaned = {}
        for key, raw in value.items():
            code = str(key).strip().upper()
            if not money.is_valid(code):
                raise serializers.ValidationError(f"{code or '(blank)'} is not an ISO 4217 currency code.")
            if raw in (None, ""):
                continue
            try:
                rate = Decimal(str(raw))
            except (InvalidOperation, ValueError):
                raise serializers.ValidationError(f"Rate for {code} must be a number.")
            if rate <= 0:
                raise serializers.ValidationError(f"Rate for {code} must be greater than 0.")
            if rate > MAX_FX_RATE_OVERRIDE:
                raise serializers.ValidationError(f"Rate for {code} is too large.")
            cleaned[code] = str(rate)
        return cleaned

    def validate(self, attrs):
        overrides = attrs.get("fx_rate_overrides")
        if overrides:
            enabled = attrs.get("enabled_currencies", self.instance.enabled_currencies if self.instance else [])
            allowed = {str(c).strip().upper() for c in enabled}
            unknown = sorted(code for code in overrides if code not in allowed)
            if unknown:
                raise serializers.ValidationError(
                    {"fxRateOverrides": f"Enable {', '.join(unknown)} before setting a manual rate for it."}
                )
        return attrs

    def validate_currency(self, value):
        value = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", value):
            raise serializers.ValidationError("Use a 3-letter currency code, e.g. INR.")
        return value

    def validate_enabledCurrencies(self, value):
        codes = []
        for code in value:
            code = code.strip().upper()
            if not money.is_valid(code):
                raise serializers.ValidationError(f"{code or '(blank)'} is not an ISO 4217 currency code.")
            if code not in codes:
                codes.append(code)
        return codes

    def update(self, store, validated_data):
        old_currency = store.currency
        store = super().update(store, validated_data)
        if store.currency != old_currency:
            # A new base currency can have a different number of decimals (INR 2, JPY 0): redo the minor units
            fx.resync_store_prices(store)
        return store

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise serializers.ValidationError("Unknown time zone.")
        return value

    def validate_phone(self, value):
        value = value.strip()
        if value and not re.fullmatch(r"[0-9+()\-.\s]{5,30}", value):
            raise serializers.ValidationError("Enter a valid phone number.")
        return value

    def validate_address(self, value):
        return " ".join(value.split())

    def validate_orderPrefix(self, value):
        return self._order_affix(value)

    def validate_orderSuffix(self, value):
        return self._order_affix(value)

    @staticmethod
    def _order_affix(value):
        # Order numbers are read back by their trailing digits, so an affix can't hold digits
        value = value.strip()
        if any(c.isdigit() for c in value):
            raise serializers.ValidationError("Can't contain numbers.")
        return value

    def _membership(self, store):
        request = self.context.get("request")
        if request is None or not request.user.is_authenticated:
            return None
        membership = store.memberships.filter(user=request.user, status="active").first()
        if membership is None and request.user.is_owner:
            membership = platform_membership(request.user, store)
        return membership

    def get_role(self, store):
        """The signed-in user's role in this store ("owner", "staff", ...)."""
        membership = self._membership(store)
        return membership.role if membership else None

    def get_roles(self, store):
        """Names of the roles they hold (owners hold none: they skip the role check)."""
        membership = self._membership(store)
        return [r.name for r in member_roles(membership)] if membership else []

    def get_permissions(self, store):
        membership = self._membership(store)
        return sorted(membership_permissions(membership)) if membership else []

    def validate_fieldLabels(self, value):
        """Only the generic "columnN" fields can be renamed; blank resets to the default."""
        if not isinstance(value, dict):
            raise serializers.ValidationError("Field labels must be an object.")

        allowed = [f for f in EXTRA_FIELDS if f.startswith("column")]
        cleaned = {}
        for key, label in value.items():
            if key not in allowed:
                raise serializers.ValidationError(f"{key} can't be renamed.")
            if not isinstance(label, str):
                raise serializers.ValidationError("Each label must be text.")
            label = " ".join(label.split())
            if len(label) > 60:
                raise serializers.ValidationError("A field name can be at most 60 characters.")
            if label:
                cleaned[key] = label

        if len({v.lower() for v in cleaned.values()}) != len(cleaned):
            raise serializers.ValidationError("Each field needs a different name.")

        return cleaned

    def validate_storeName(self, value):
        value = value.strip()

        if not value:
            raise serializers.ValidationError("Store name is required.")

        return value

    def validate_storeSlug(self, value):
        value = value.lower()

        taken = Store.objects.filter(store_slug=value)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)

        if taken.exists():
            raise serializers.ValidationError("This store URL is already taken.")

        return value
