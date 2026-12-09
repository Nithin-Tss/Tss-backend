"""
JWT login tokens (djangorestframework-simplejwt), backed by Django sessions.

After sign-in the client gets two tokens:
- access  (15 min):  sent as "Authorization: Bearer <access>" on every request
- refresh (JWT_REFRESH_DAYS, 7 by default; JWT_REMEMBER_ME_DAYS, 90, with "remember me"): never
  handed to JS. It travels only in an HttpOnly, Secure, SameSite=Lax cookie
  (REFRESH_COOKIE_NAME, set/cleared below) that the browser sends by itself to
  /auth/refresh/ and /auth/logout/.
  The sign-in itself ends at a fixed time after it started (refreshing
  does not extend it).

Every sign-in also gets a row in the django_session table, and both tokens
carry its key ("sid"). That row is what makes tokens revocable:
- sign-out deletes it, so the tokens stop working at once
- it remembers the latest refresh token, so each refresh token works only
  once (a stolen, already-used one is refused)
The row holds no Django login data, so its key is useless as a session cookie.

Both tokens also carry a short fingerprint of the user's password hash
("pwd"), so changing the password signs the user out everywhere.
"""
import time
from datetime import timedelta
from importlib import import_module

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import UpdateError
from django.db import transaction
from django.utils.crypto import constant_time_compare
from rest_framework import exceptions
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from apps.audit import services as audit

PASSWORD_CLAIM = "pwd"
REMEMBER_CLAIM = "remember"
SESSION_CLAIM = "sid"

# The refresh token never reaches JS: it travels only in this cookie, scoped to the auth
# endpoints that need it (refresh, logout). TrustedOrigin (apps/core/origin.py) plus
# SameSite=Lax keep another site from riding it.
REFRESH_COOKIE_NAME = "refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth/"

# Keys inside the session row
SESSION_USER = "jwt_user_id"
SESSION_REFRESH_JTI = "jwt_refresh_jti"
SESSION_PREV_JTI = "jwt_prev_refresh_jti"  # the refresh token just replaced, for a short grace window
SESSION_PREV_AT = "jwt_prev_refresh_at"
SESSION_LAST_PAIR = "jwt_last_pair"  # the pair issued by the last refresh, resent on a replay in the window
REFRESH_REPLAY_GRACE_SECONDS = 30
SESSION_STARTED = "jwt_started_at"  # unix time of sign-in: the fixed limit counts from here

SessionStore = import_module(settings.SESSION_ENGINE).SessionStore


def password_fingerprint(user):
    # HMAC of the password hash keyed with SECRET_KEY: reveals nothing about
    # the password, but changes whenever the password changes.
    return user.get_session_auth_hash()[:16]


def fingerprint_matches(user, token):
    return constant_time_compare(token.get(PASSWORD_CLAIM, ""), password_fingerprint(user))


def token_session(user, token):
    """The live session row behind `token`, or None if signed out / expired."""
    session_key = token.get(SESSION_CLAIM)

    if not session_key:
        return None

    session = SessionStore(session_key=session_key)

    if session.get(SESSION_USER) != str(user.pk):
        return None

    return session


def issue_tokens(user, remember_me=False, session=None):
    """
    {"access": ..., "refresh": ...} for a user who just signed in (new
    session row), or for an existing `session` when refreshing.
    """
    lifetime = (
        settings.JWT_REMEMBER_ME_REFRESH_LIFETIME if remember_me
        else settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"]
    )

    now = time.time()

    if session is None:
        session = SessionStore()
        session[SESSION_USER] = str(user.pk)
        session[SESSION_STARTED] = now
        session.save()  # creates the row and its key

    # Fixed limit: refreshing never extends the sign-in past its first lifetime.
    remaining = session.get(SESSION_STARTED, now) + lifetime.total_seconds() - now
    if remaining <= 0:
        session.delete()
        raise exceptions.AuthenticationFailed("Session expired. Please sign in again.")
    lifetime = timedelta(seconds=remaining)

    refresh = RefreshToken.for_user(user)
    refresh[PASSWORD_CLAIM] = password_fingerprint(user)
    refresh[SESSION_CLAIM] = session.session_key
    refresh.set_exp(lifetime=lifetime)

    if remember_me:
        refresh[REMEMBER_CLAIM] = True

    pair = {"access": str(refresh.access_token), "refresh": str(refresh)}

    # Only this refresh token may be used next; the row lives as long as it.
    # The one it replaces stays replayable for a few seconds: a tab that was closed or lost
    # the response before saving the new pair retries with the old one (see refresh_tokens).
    previous = session.get(SESSION_REFRESH_JTI)
    if previous:
        session[SESSION_PREV_JTI] = previous
        session[SESSION_PREV_AT] = now
        session[SESSION_LAST_PAIR] = pair
    session[SESSION_REFRESH_JTI] = refresh["jti"]
    session.set_expiry(max(1, int(lifetime.total_seconds())))
    session.save()

    # The access token copies the custom claims of the refresh token.
    return pair


def refresh_tokens(raw_refresh):
    """
    Exchange a refresh token for a new access + refresh pair (rotation).
    Raises AuthenticationFailed if it is invalid, expired, an access token,
    already used (which also ends that sign-in), signed out, or the user changed their password since.
    """
    expired = exceptions.AuthenticationFailed("Session expired. Please sign in again.")

    try:
        old = RefreshToken(raw_refresh)
    except TokenError:
        raise expired

    user = get_user_model().objects.filter(pk=old.get("user_id")).first()

    if user is None or not user.is_active or not fingerprint_matches(user, old):
        raise expired

    reused = False

    with transaction.atomic():
        # Lock this sign-in's row until the new token is saved, so two
        # requests with the same refresh token can't both succeed.
        list(
            SessionStore.get_model_class().objects.select_for_update()
            .filter(session_key=old.get(SESSION_CLAIM)).values_list("pk", flat=True)
        )
        session = token_session(user, old)

        if session is None:
            raise expired

        if constant_time_compare(session.get(SESSION_REFRESH_JTI, ""), old["jti"]):
            try:
                return issue_tokens(user, remember_me=bool(old.get(REMEMBER_CLAIM)), session=session)
            except UpdateError:
                # cached_db served a session that still looks live from cache, but its
                # row is already gone from the DB (ended elsewhere - logout, reuse
                # detection, expiry cleanup). Nothing to rotate; it's just signed out.
                raise expired

        # Replay of the token that was just replaced (two tabs, or a lost response):
        # hand back the pair already issued instead of ending the sign-in.
        pair = session.get(SESSION_LAST_PAIR)
        if (
            pair
            and constant_time_compare(session.get(SESSION_PREV_JTI, ""), old["jti"])
            and time.time() - session.get(SESSION_PREV_AT, 0) <= REFRESH_REPLAY_GRACE_SECONDS
        ):
            return pair

        reused = True

    # An older refresh token of a live sign-in: either a client bug or a stolen
    # copy. Can't tell which, so end the whole sign-in (outside the atomic
    # block above, which a raise would roll back).
    if reused:
        session.delete()
        audit.record(
            "auth.refresh_token_reuse", user=user, resource="auth", status_code=401,
            metadata={"sessionEnded": True},
        )
    raise expired


def refresh_cookie_max_age(raw_refresh):
    """Seconds until `raw_refresh` expires, for the cookie's Max-Age."""
    return max(1, int(RefreshToken(raw_refresh)["exp"] - time.time()))


def set_refresh_cookie(response, raw_refresh):
    response.set_cookie(
        REFRESH_COOKIE_NAME,
        raw_refresh,
        max_age=refresh_cookie_max_age(raw_refresh),
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=not settings.DEBUG,
        samesite="Lax",
    )


def clear_refresh_cookie(response):
    response.delete_cookie(REFRESH_COOKIE_NAME, path=REFRESH_COOKIE_PATH, samesite="Lax")


def end_token_session(raw_token):
    """Sign-out: the tokens of this sign-in stop working. Bad tokens are ignored."""
    try:
        token = RefreshToken(raw_token)
    except TokenError:
        return

    session_key = token.get(SESSION_CLAIM)

    if session_key:
        SessionStore(session_key=session_key).delete()
