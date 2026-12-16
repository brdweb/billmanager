"""Google Play subscription verification (Play Developer API, RTDN via Pub/Sub).

Subscription state always comes from purchases.subscriptionsv2, never from
the client. Real-time developer notifications arrive as authenticated Pub/Sub
push requests and only trigger a refresh.
"""
import base64
import json
import logging
import os
import threading
from datetime import datetime, timezone
from urllib.parse import quote

from config import get_store_plan, is_saas
from services.store_billing import StoreState

logger = logging.getLogger(__name__)

try:
    import google.auth.transport.requests as google_requests
    from google.oauth2 import id_token, service_account
    GOOGLE_AUTH_AVAILABLE = True
except ImportError:  # pragma: no cover - dependency is locked
    GOOGLE_AUTH_AVAILABLE = False

GOOGLE_PLAY_PACKAGE_NAME = os.environ.get("GOOGLE_PLAY_PACKAGE_NAME", "com.brdweb.billmanagermobile")
# Service account JSON with access to the Play Developer API (financial data).
GOOGLE_PLAY_SERVICE_ACCOUNT_JSON = os.environ.get("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON")
# Pub/Sub push authentication: the subscription's audience and its service account.
GOOGLE_PLAY_PUBSUB_AUDIENCE = os.environ.get("GOOGLE_PLAY_PUBSUB_AUDIENCE")
GOOGLE_PLAY_PUBSUB_SERVICE_ACCOUNT = os.environ.get("GOOGLE_PLAY_PUBSUB_SERVICE_ACCOUNT")

API_BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications"
SCOPES = ["https://www.googleapis.com/auth/androidpublisher"]
REQUEST_TIMEOUT = 15

_STATE_MAP = {
    "SUBSCRIPTION_STATE_ACTIVE": "active",
    # Canceled keeps access until expiry; entitlement checks expires_at.
    "SUBSCRIPTION_STATE_CANCELED": "active",
    "SUBSCRIPTION_STATE_IN_GRACE_PERIOD": "in_grace_period",
    "SUBSCRIPTION_STATE_ON_HOLD": "past_due",
    "SUBSCRIPTION_STATE_PAUSED": "paused",
    "SUBSCRIPTION_STATE_PENDING": "pending",
    "SUBSCRIPTION_STATE_EXPIRED": "expired",
    "SUBSCRIPTION_STATE_PENDING_PURCHASE_CANCELED": "expired",
}

_session = None
_session_lock = threading.Lock()


class GooglePlayError(Exception):
    """code: invalid_token, unknown_product, not_found, unavailable, unauthorized."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def is_configured() -> bool:
    return bool(
        is_saas()
        and GOOGLE_AUTH_AVAILABLE
        and GOOGLE_PLAY_PACKAGE_NAME
        and GOOGLE_PLAY_SERVICE_ACCOUNT_JSON
    )


def notifications_configured() -> bool:
    return bool(is_configured() and GOOGLE_PLAY_PUBSUB_AUDIENCE and GOOGLE_PLAY_PUBSUB_SERVICE_ACCOUNT)


def _authorized_session():
    global _session
    with _session_lock:
        if _session is None:
            info = json.loads(GOOGLE_PLAY_SERVICE_ACCOUNT_JSON)
            credentials = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
            _session = google_requests.AuthorizedSession(credentials)
        return _session


def _valid_token(purchase_token) -> bool:
    return isinstance(purchase_token, str) and 0 < len(purchase_token) <= 4096


def _request(method, path, body=None):
    url = f"{API_BASE}/{quote(GOOGLE_PLAY_PACKAGE_NAME, safe='')}/{path}"
    try:
        response = _authorized_session().request(method, url, json=body, timeout=REQUEST_TIMEOUT)
    except Exception as error:  # network or credential refresh failures
        logger.error("Google Play API request failed: %s", type(error).__name__)
        raise GooglePlayError("unavailable") from error
    if response.status_code in (400, 404, 410):
        raise GooglePlayError("not_found")
    if response.status_code >= 300:
        logger.error("Google Play API request failed with HTTP %s", response.status_code)
        raise GooglePlayError("unavailable")
    return response.json() if response.content else {}


def _parse_time(value):
    if not value:
        return None
    # RFC 3339 with optional fractional seconds, e.g. 2026-12-16T20:00:00.123Z
    text = value.replace("Z", "+00:00")
    if "." in text:
        head, rest = text.split(".", 1)
        digits = "".join(ch for ch in rest if ch.isdigit())
        offset = rest[len(digits):]
        text = f"{head}.{digits[:6].ljust(6, '0')}{offset}"
    return datetime.fromisoformat(text).astimezone(timezone.utc).replace(tzinfo=None)


def state_from_google(purchase_token, purchase) -> StoreState:
    """Map a SubscriptionPurchaseV2 resource to store state."""
    items = purchase.get("lineItems") or []
    plan = None
    item = None
    for candidate in items:
        base_plan = (candidate.get("offerDetails") or {}).get("basePlanId")
        plan = get_store_plan("google_play", candidate.get("productId"), base_plan)
        if plan:
            item = candidate
            break
    if not plan:
        raise GooglePlayError("unknown_product")
    tier, interval = plan
    identifiers = purchase.get("externalAccountIdentifiers") or {}
    auto_renewing = item.get("autoRenewingPlan")
    return StoreState(
        provider="google_play",
        store_key=purchase_token,
        product_id=item.get("productId"),
        tier=tier,
        interval=interval,
        status=_STATE_MAP.get(purchase.get("subscriptionState"), "expired"),
        expires_at=_parse_time(item.get("expiryTime")),
        auto_renew=bool(auto_renewing.get("autoRenewEnabled")) if isinstance(auto_renewing, dict) else None,
        environment="sandbox" if purchase.get("testPurchase") is not None else "production",
        account_token=identifiers.get("obfuscatedExternalAccountId"),
        replaces_key=purchase.get("linkedPurchaseToken"),
    )


def fetch_purchase(purchase_token):
    """Return (state, needs_acknowledgement) from purchases.subscriptionsv2."""
    if not _valid_token(purchase_token):
        raise GooglePlayError("invalid_token")
    purchase = _request("GET", f"purchases/subscriptionsv2/tokens/{quote(purchase_token, safe='')}")
    state = state_from_google(purchase_token, purchase)
    needs_ack = purchase.get("acknowledgementState") == "ACKNOWLEDGEMENT_STATE_PENDING"
    return state, needs_ack


def acknowledge(product_id, purchase_token):
    """Acknowledge within three days, or Google refunds the purchase."""
    _request(
        "POST",
        f"purchases/subscriptions/{quote(product_id, safe='')}/tokens/{quote(purchase_token, safe='')}:acknowledge",
        body={},
    )


def cancel(product_id, purchase_token):
    """Stop renewal; access continues until the paid period ends."""
    _request(
        "POST",
        f"purchases/subscriptions/{quote(product_id, safe='')}/tokens/{quote(purchase_token, safe='')}:cancel",
    )


def verify_push_authorization(authorization_header):
    """Verify the Google-signed OIDC token on a Pub/Sub push request."""
    if not isinstance(authorization_header, str) or not authorization_header.startswith("Bearer "):
        raise GooglePlayError("unauthorized")
    token = authorization_header[len("Bearer "):].strip()
    try:
        claims = id_token.verify_oauth2_token(
            token, google_requests.Request(), audience=GOOGLE_PLAY_PUBSUB_AUDIENCE
        )
    except Exception as error:  # invalid signature, audience, expiry or fetch failure
        raise GooglePlayError("unauthorized") from error
    if claims.get("email") != GOOGLE_PLAY_PUBSUB_SERVICE_ACCOUNT or not claims.get("email_verified"):
        raise GooglePlayError("unauthorized")
    return claims


def decode_push_message(body):
    """Return (message_id, developer notification dict) from a Pub/Sub push body."""
    message = (body or {}).get("message") if isinstance(body, dict) else None
    if not isinstance(message, dict):
        raise GooglePlayError("invalid_token")
    message_id = message.get("messageId") or message.get("message_id")
    data = message.get("data")
    if not isinstance(message_id, str) or not message_id or not isinstance(data, str):
        raise GooglePlayError("invalid_token")
    try:
        notification = json.loads(base64.b64decode(data, validate=True))
    except (ValueError, TypeError) as error:
        raise GooglePlayError("invalid_token") from error
    if not isinstance(notification, dict):
        raise GooglePlayError("invalid_token")
    return message_id, notification
