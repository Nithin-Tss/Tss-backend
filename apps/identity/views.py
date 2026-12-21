from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model, login, logout, update_session_auth_hash
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.audit.services import record as audit_record
from apps.core.origin import TrustedOrigin
from apps.core.tokens import (
    clear_refresh_cookie, REFRESH_COOKIE_NAME, REMEMBER_CLAIM, set_refresh_cookie, SessionStore,
    SESSION_CLAIM, end_token_session, issue_tokens, refresh_tokens,
)
from apps.tenancy.access import accept_invitations
from apps.tenancy.services import ACTIVE, stores_for_user

from .email_links import send_password_reset_email, send_verification_email
from . import lockout, mfa
from .models import HelpdeskAccessRequest, normalize_email
from .serializers import (
    ChangePasswordSerializer, LoginSerializer, PasswordResetConfirmSerializer,
    PasswordResetLinkSerializer, PasswordResetRequestSerializer, ProfileSerializer, SignupSerializer,
    VerifyEmailSerializer,
)


def session_payload(user, access=None):
    payload = {
        "user": {
            "id": str(user.pk),
            "email": user.email,
            "firstName": user.first_name,
            "lastName": user.last_name,
            "mobileNumber": user.phone,
            "emailVerified": user.email_verified_at is not None,
            "isPlatformAdmin": user.is_owner,
            "isSupportAgent": user.is_owner or user.is_support_agent,
            "mfaEnabled": mfa.is_enabled(user),
        },
        "stores": stores_for_user(user),
    }

    if access:
        payload["access"] = access

    return payload


def start_session(request, user, remember_me=False):
    """
    Sign the user in to a Django session too (cookie "sessionid"), for
    browser clients and /admin/. Also records last_login.
    """
    login(request._request, user, backend="django.contrib.auth.backends.ModelBackend")
    # 0 = ends when the browser closes; None = SESSION_COOKIE_AGE (the remember-me lifetime, 90 days by default)
    request.session.set_expiry(None if remember_me else 0)


class PublicAuthView(APIView):
    """Sign-up, sign-in and refresh: no login needed, but rate-limited."""

    authentication_classes = []
    permission_classes = [AllowAny, TrustedOrigin]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def get_authenticate_header(self, request):
        # A rejected refresh token answers 401 (sign in again), not 403.
        return 'Bearer realm="api"'


def mark_email_verified(user):
    if user.email_verified_at is None:
        user.email_verified_at = timezone.now()
        user.save(update_fields=["email_verified_at", "updated_at"])

    # Access offered to this address before it had an account is claimed now
    accept_invitations(user)


class SignupView(PublicAuthView):
    """POST /api/v1/auth/signup/  -> {user, stores, access} + refresh token cookie"""

    def post(self, request):
        serializer = SignupSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = serializer.save()
        start_session(request, user)
        send_verification_email(user)
        audit_record("auth.signup", request=request, user=user, resource="auth")

        self._sync_customer(user, request)

        tokens = issue_tokens(user, remember_me=True)
        response = Response(
            {
                "message": "Account created.",
                **session_payload(user, tokens["access"]),
            },
            status=status.HTTP_201_CREATED,
        )
        set_refresh_cookie(response, tokens["refresh"])
        return response

    def _sync_customer(self, user, request):
        import uuid
        from apps.customers.models import Customer
        from apps.tenancy.models import Store

        raw_store_id = (
            (request.data.get("storeId") if hasattr(request, "data") else None)
            or (request.data.get("store") if hasattr(request, "data") else None)
            or (request.query_params.get("storeId") if hasattr(request, "query_params") else None)
            or (request.query_params.get("store") if hasattr(request, "query_params") else None)
            or request.headers.get("X-Store-Id")
        )
        target_stores = []
        if raw_store_id:
            raw_str = str(raw_store_id).strip()
            try:
                store_uuid = uuid.UUID(raw_str)
                store = Store.objects.filter(pk=store_uuid, status=ACTIVE).first()
                if store:
                    target_stores.append(store)
            except (ValueError, TypeError):
                # Only stores that are open to shoppers get a customer record
                open_stores = Store.objects.filter(status=ACTIVE)
                store = (
                    open_stores.filter(store_slug=raw_str).first()
                    or open_stores.filter(store_name=raw_str).first()
                )
                if store:
                    target_stores.append(store)

        if not target_stores:
            return

        for store in target_stores:
            email = (user.email or "").strip().lower()
            customer = Customer.objects.filter(store=store, email__iexact=email).first()
            if customer is None:
                Customer.objects.create(
                    id=uuid.uuid4(),
                    store=store,
                    email=email,
                    first_name=user.first_name or "",
                    last_name=user.last_name or "",
                    # Marketing email needs the shopper's own opt-in, never a sign-up side effect
                    email_subscription_status="not_subscribed",
                )
            else:
                updated_fields = []
                if not customer.first_name and user.first_name:
                    customer.first_name = user.first_name
                    updated_fields.append("first_name")
                if not customer.last_name and user.last_name:
                    customer.last_name = user.last_name
                    updated_fields.append("last_name")
                if updated_fields:
                    customer.save(update_fields=updated_fields)


class LoginView(PublicAuthView):
    """POST /api/v1/auth/login/  {email, password, rememberMe} -> {user, stores, access, refresh}"""

    @staticmethod
    def locked(request, email):
        audit_record("auth.login_locked", request=request, resource="auth", status_code=429, email=email)
        response = Response({"detail": lockout.locked_message()}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        response["Retry-After"] = str(settings.LOGIN_LOCKOUT_SECONDS)
        return response

    def post(self, request):
        raw_email = request.data.get("email", "") if hasattr(request.data, "get") else ""
        email = raw_email.strip().lower()[:254] if isinstance(raw_email, str) else ""

        if email and lockout.is_locked(email):
            return self.locked(request, email)

        serializer = LoginSerializer(
            data=request.data,
            context={"request": request},
        )

        if not serializer.is_valid():
            if email:
                lockout.record_failure(email)
            # Only the address that was tried is kept, never the password
            audit_record(
                "auth.login_failed", request=request, resource="auth", status_code=400,
                email=str(request.data.get("email", "") if hasattr(request.data, "get") else "")[:254],
            )
            if email and lockout.is_locked(email):
                return self.locked(request, email)  # that was the last allowed attempt
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = serializer.validated_data["user"]
        remember_me = serializer.validated_data["rememberMe"]

        # Right password, but this account also needs its second factor
        if mfa.is_enabled(user):
            code = request.data.get("mfaCode", "")
            if not code:
                return Response(
                    {"mfaRequired": True, "detail": "Enter the code from your authenticator app."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if not isinstance(code, str) or not mfa.verify(user, code):
                lockout.record_failure(email)
                audit_record("auth.mfa_failed", request=request, user=user, resource="auth", status_code=400)
                if lockout.is_locked(email):
                    return self.locked(request, email)
                return Response({"mfaCode": ["Invalid code."]}, status=status.HTTP_400_BAD_REQUEST)

        # The Helpdesk app is for support staff only: refuse before any token or session cookie
        # exists, but record the attempt so a platform administrator can see and approve it.
        if request.data.get("audience") == "helpdesk" and not (user.is_owner or user.is_support_agent):
            req, created = HelpdeskAccessRequest.objects.get_or_create(
                user=user, status=HelpdeskAccessRequest.PENDING,
            )
            if created:
                # A denied request may still exist for this user; this attempt supersedes it.
                HelpdeskAccessRequest.objects.filter(
                    user=user, status=HelpdeskAccessRequest.DENIED,
                ).exclude(pk=req.pk).delete()
            audit_record(
                "auth.login_refused", request=request, user=user, resource="auth", status_code=403,
                metadata={"accessRequestId": str(req.pk)},
            )
            return Response(
                {
                    "detail": "This account doesn't have helpdesk access yet. "
                    "A platform administrator has been notified and can approve it.",
                    "accessPending": True,
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        lockout.clear(user.email)
        start_session(request, user, remember_me=remember_me)
        tokens = issue_tokens(user, remember_me=remember_me)
        audit_record("auth.login", request=request, user=user, resource="auth", status_code=200)

        response = Response(
            {
                "message": "Signed in.",
                **session_payload(user, tokens["access"]),
            },
            status=status.HTTP_200_OK,
        )
        set_refresh_cookie(response, tokens["refresh"])
        return response


class RefreshView(PublicAuthView):
    """POST /api/v1/auth/refresh/  (refresh token cookie) -> {access} + rotated cookie"""

    throttle_scope = "auth_refresh"  # not the 10/min sign-in limit: a throttled refresh would end the session

    def post(self, request):
        raw_refresh = request.COOKIES.get(REFRESH_COOKIE_NAME, "")
        if not raw_refresh:
            return Response({"detail": "Session expired. Please sign in again."}, status=status.HTTP_401_UNAUTHORIZED)

        tokens = refresh_tokens(raw_refresh)
        response = Response({"access": tokens["access"]})
        set_refresh_cookie(response, tokens["refresh"])
        return response


class LogoutView(APIView):
    """
    POST /api/v1/auth/logout/  (refresh token cookie)  -> 204

    Ends this sign-in: its access and refresh tokens stop working at once,
    the refresh cookie and the session cookie (if any) are cleared. Works
    even with an expired access token, so the client can always sign out.
    """

    authentication_classes = []
    permission_classes = [AllowAny, TrustedOrigin]

    def post(self, request):
        raw_refresh = request.COOKIES.get(REFRESH_COOKIE_NAME, "")

        if raw_refresh:
            end_token_session(raw_refresh)

        # This view skips DRF authentication so a dead token can still sign out; the cookie session says who it was
        user = request._request.user if request._request.user.is_authenticated else None
        logout(request._request)
        if user is not None:
            audit_record("auth.logout", request=request, user=user, resource="auth", status_code=204)
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_refresh_cookie(response)
        return response


class ChangePasswordView(APIView):
    """
    POST /api/v1/auth/password/  {currentPassword, newPassword, confirmPassword}
    -> {access, refresh}

    Signs out every other device (their tokens and sessions stop working);
    this one gets fresh tokens and keeps its session.
    """

    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"

    def post(self, request):
        serializer = ChangePasswordSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)

        user = request.user
        user.set_password(serializer.validated_data["newPassword"])
        user.save(update_fields=["password", "updated_at"])

        # Cookie clients: keep this browser's session signed in.
        if request.session.get(SESSION_KEY) == str(user.pk):
            update_session_auth_hash(request._request, user)

        # JWT clients: replace this device's sign-in with a fresh one, keeping
        # "remember me" if it had it.
        remember_me = False

        if request.auth is not None and hasattr(request.auth, "get"):
            remember_me = bool(request.auth.get(REMEMBER_CLAIM))
            SessionStore(session_key=request.auth.get(SESSION_CLAIM)).delete()

        audit_record("auth.password_changed", request=request, user=user, resource="auth", status_code=200)

        tokens = issue_tokens(user, remember_me=remember_me)
        response = Response({
            "message": "Password changed.",
            "access": tokens["access"],
        })
        set_refresh_cookie(response, tokens["refresh"])
        return response


class MFAView(APIView):
    """Base for the two-factor settings endpoints: signed in, rate-limited like password changes."""

    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth"


class MFAStatusView(MFAView):
    """GET /api/v1/auth/mfa/  -> {enabled, recoveryCodesLeft}"""

    def get(self, request):
        device = mfa.get_device(request.user)
        enabled = device is not None and device.confirmed_at is not None
        return Response({"enabled": enabled, "recoveryCodesLeft": len(device.recovery_codes) if enabled else 0})


class MFASetupView(MFAView):
    """POST /api/v1/auth/mfa/setup/  -> {secret, otpauthUri}: scan it, then confirm with /mfa/enable/"""

    def post(self, request):
        try:
            secret, uri = mfa.begin_setup(request.user)
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"secret": secret, "otpauthUri": uri})


class MFAEnableView(MFAView):
    """POST /api/v1/auth/mfa/enable/  {code}  -> {recoveryCodes}  (shown once)"""

    def post(self, request):
        code = request.data.get("code", "")
        codes = mfa.confirm_setup(request.user, code if isinstance(code, str) else "")
        if codes is None:
            return Response({"code": ["Invalid code."]}, status=status.HTTP_400_BAD_REQUEST)
        audit_record("auth.mfa_enabled", request=request, user=request.user, resource="auth", status_code=200)
        return Response({"message": "Two-factor sign-in is on.", "recoveryCodes": codes})


class MFADisableView(MFAView):
    """POST /api/v1/auth/mfa/disable/  {password, code}  -> 200. Needs both, so a stolen token can't turn it off."""

    def post(self, request):
        password = request.data.get("password", "")
        code = request.data.get("code", "")
        if not mfa.is_enabled(request.user):
            return Response({"detail": "Two-factor sign-in is not on."}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(password, str) or not request.user.check_password(password):
            return Response({"password": ["Password is incorrect."]}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(code, str) or not mfa.verify(request.user, code):
            return Response({"code": ["Invalid code."]}, status=status.HTTP_400_BAD_REQUEST)
        mfa.disable(request.user)
        audit_record("auth.mfa_disabled", request=request, user=request.user, resource="auth", status_code=200)
        return Response({"message": "Two-factor sign-in is off."})


class MeView(APIView):
    """
    GET    /api/v1/auth/me/  the signed-in user and their stores
    PATCH /api/v1/auth/me/  {firstName, lastName, email, mobileNumber} (any of them)
                            -> {user, stores}

    A changed email counts as unverified, and a verification link is sent to
    the new address. Changing it also needs {currentPassword}: a stolen access
    token alone must not be enough to move the account to another address
    (and then reset its password).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(session_payload(request.user))

    def patch(self, request):
        user = request.user
        old_email = user.email

        serializer = ProfileSerializer(user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        new_email = serializer.validated_data.get("email", old_email)
        if new_email != normalize_email(old_email):
            current = request.data.get("currentPassword")
            if not isinstance(current, str) or not current:
                raise serializers.ValidationError({"currentPassword": "Enter your current password to change your email."})
            # Shares the sign-in lockout: a stolen token can't be used to guess the password
            if lockout.is_locked(user.email):
                raise serializers.ValidationError({"currentPassword": "Too many failed attempts. Try again later or reset your password."})
            if not user.check_password(current):
                lockout.record_failure(user.email)
                raise serializers.ValidationError({"currentPassword": "Current password is incorrect."})
        user = serializer.save()

        if user.email != old_email:
            send_verification_email(user)

        return Response({
            "message": "Profile updated.",
            **session_payload(user),
        })


# ---------------------------------------------------------------- password reset

class PasswordResetRequestView(PublicAuthView):
    """
    POST /api/v1/auth/password-reset/  {email}  -> 200

    Emails a reset link if an account has this email. The answer is the same
    either way, so it can't be used to find out who has an account.
    """

    throttle_scope = "email"

    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = get_user_model().objects.filter(
            email__iexact=serializer.validated_data["email"],
        ).first()

        if user is not None:
            send_password_reset_email(user)

        return Response({
            "message": "If an account exists for this email, we've sent a link to reset the password.",
        })


class PasswordResetValidateView(PublicAuthView):
    """
    POST /api/v1/auth/password-reset/validate/  {uid, token}  -> 200 or 400

    Lets the reset page say "link expired" before the user types a password.
    """

    def post(self, request):
        serializer = PasswordResetLinkSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response({"valid": True, "email": serializer.validated_data["user"].email})


class PasswordResetConfirmView(PublicAuthView):
    """
    POST /api/v1/auth/password-reset/confirm/
         {uid, token, newPassword, confirmPassword}  -> 200

    Sets the new password. The link then stops working, and every device
    signed in with the old password is signed out. Opening the link also
    proves the email address, so it counts as verified.
    """

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = serializer.validated_data["user"]
        user.set_password(serializer.validated_data["newPassword"])
        user.save(update_fields=["password", "updated_at"])
        mark_email_verified(user)
        lockout.clear(user.email)
        audit_record("auth.password_reset", request=request, user=user, resource="auth", status_code=200)

        return Response({"message": "Your password has been reset. Please sign in."})


# ------------------------------------------------------------ email verification

class VerifyEmailView(PublicAuthView):
    """
    POST /api/v1/auth/verify-email/  {token}  -> 200

    No sign-in needed: the link may be opened on another device.
    """

    def post(self, request):
        serializer = VerifyEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mark_email_verified(serializer.validated_data["user"])
        return Response({"message": "Email verified.", "emailVerified": True})


class ResendVerificationEmailView(APIView):
    """POST /api/v1/auth/verify-email/resend/  -> 200 (signed in)"""

    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "email"

    def post(self, request):
        if request.user.email_verified_at is not None:
            return Response({"message": "Your email is already verified.", "emailVerified": True})

        send_verification_email(request.user)
        return Response({
            "message": f"We've sent a verification link to {request.user.email}.",
            "emailVerified": False,
        })
