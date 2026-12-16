"""App Store subscription verification (StoreKit 2 / App Store Server API).

Signed data is verified against Apple Root CA G3 with Apple's
app-store-server-library. Subscription state always comes from the App Store
Server API, never from the client.
"""
import logging
import os
from functools import lru_cache
from pathlib import Path

from config import get_store_plan, is_saas
from services.store_billing import StoreState, ms_to_datetime

logger = logging.getLogger(__name__)

try:
    from appstoreserverlibrary.api_client import APIException, AppStoreServerAPIClient
    from appstoreserverlibrary.models.Environment import Environment
    from appstoreserverlibrary.signed_data_verifier import (
        SignedDataVerifier,
        VerificationException,
        VerificationStatus,
    )
    APP_STORE_LIBRARY_AVAILABLE = True
except ImportError:  # pragma: no cover - dependency is locked
    APP_STORE_LIBRARY_AVAILABLE = False

ROOT_CERTIFICATE_PATH = Path(__file__).resolve().parent.parent / "certs" / "AppleRootCA-G3.cer"

APPLE_IAP_BUNDLE_ID = os.environ.get("APPLE_IAP_BUNDLE_ID", "com.brdweb.billmanager")
APPLE_IAP_APP_APPLE_ID = os.environ.get("APPLE_IAP_APP_APPLE_ID")
APPLE_IAP_KEY_ID = os.environ.get("APPLE_IAP_KEY_ID")
APPLE_IAP_ISSUER_ID = os.environ.get("APPLE_IAP_ISSUER_ID")
# PEM contents of the In-App Purchase key; "\n" escapes are accepted.
APPLE_IAP_PRIVATE_KEY = os.environ.get("APPLE_IAP_PRIVATE_KEY")
# App Review and TestFlight purchase in the sandbox against production servers.
APPLE_IAP_ALLOW_SANDBOX = os.environ.get("APPLE_IAP_ALLOW_SANDBOX", "true").lower() != "false"
APPLE_IAP_ONLINE_CHECKS = os.environ.get("APPLE_IAP_ONLINE_CHECKS", "true").lower() != "false"

# Status values from Get All Subscription Statuses.
_APPLE_STATUS = {
    1: "active",
    2: "expired",
    3: "past_due",  # billing retry
    4: "in_grace_period",
    5: "revoked",
}


class AppStoreError(Exception):
    """code: invalid_signature, invalid_environment, unknown_product, not_found, unavailable."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def is_configured() -> bool:
    return bool(
        is_saas()
        and APP_STORE_LIBRARY_AVAILABLE
        and APPLE_IAP_BUNDLE_ID
        and APPLE_IAP_APP_APPLE_ID
        and APPLE_IAP_KEY_ID
        and APPLE_IAP_ISSUER_ID
        and APPLE_IAP_PRIVATE_KEY
        and ROOT_CERTIFICATE_PATH.is_file()
    )


def _environments():
    environments = [Environment.PRODUCTION]
    if APPLE_IAP_ALLOW_SANDBOX:
        environments.append(Environment.SANDBOX)
    return environments


def _environment_name(environment) -> str:
    return "sandbox" if environment == Environment.SANDBOX else "production"


@lru_cache(maxsize=4)
def _verifier(environment):
    app_apple_id = int(APPLE_IAP_APP_APPLE_ID) if environment == Environment.PRODUCTION else None
    return SignedDataVerifier(
        [ROOT_CERTIFICATE_PATH.read_bytes()],
        APPLE_IAP_ONLINE_CHECKS,
        environment,
        APPLE_IAP_BUNDLE_ID,
        app_apple_id,
    )


def _api_client(environment):
    key = APPLE_IAP_PRIVATE_KEY.replace("\\n", "\n").encode()
    return AppStoreServerAPIClient(
        key, APPLE_IAP_KEY_ID, APPLE_IAP_ISSUER_ID, APPLE_IAP_BUNDLE_ID, environment
    )


def _decode(method_name, signed):
    if not isinstance(signed, str) or not signed or len(signed) > 20000:
        raise AppStoreError("invalid_signature")
    for environment in _environments():
        try:
            return environment, getattr(_verifier(environment), method_name)(signed)
        except VerificationException as error:
            if error.status == VerificationStatus.INVALID_ENVIRONMENT:
                continue
            if error.status == VerificationStatus.RETRYABLE_VERIFICATION_FAILURE:
                raise AppStoreError("unavailable") from error
            raise AppStoreError("invalid_signature") from error
        except (ValueError, TypeError, KeyError) as error:
            raise AppStoreError("invalid_signature") from error
    raise AppStoreError("invalid_environment")


def verify_signed_transaction(signed_transaction):
    """Return (environment, decoded transaction) for a StoreKit 2 JWS."""
    return _decode("verify_and_decode_signed_transaction", signed_transaction)


def decode_notification(signed_payload):
    """Return (environment, decoded App Store Server Notification V2)."""
    return _decode("verify_and_decode_notification", signed_payload)


def state_from_apple(raw_status, transaction, renewal, environment) -> StoreState:
    plan = get_store_plan("app_store", transaction.productId)
    if not plan:
        raise AppStoreError("unknown_product")
    tier, interval = plan
    status = _APPLE_STATUS.get(raw_status, "expired")
    if transaction.revocationDate:
        status = "revoked"
    expires_at = ms_to_datetime(transaction.expiresDate)
    if status == "in_grace_period" and renewal is not None and renewal.gracePeriodExpiresDate:
        grace = ms_to_datetime(renewal.gracePeriodExpiresDate)
        expires_at = max(expires_at, grace) if expires_at else grace
    auto_renew = None
    if renewal is not None and renewal.rawAutoRenewStatus is not None:
        auto_renew = renewal.rawAutoRenewStatus == 1
    return StoreState(
        provider="app_store",
        store_key=transaction.originalTransactionId,
        product_id=transaction.productId,
        tier=tier,
        interval=interval,
        status=status,
        expires_at=expires_at,
        auto_renew=auto_renew,
        environment=_environment_name(environment),
        account_token=transaction.appAccountToken,
    )


def fetch_state(original_transaction_id, environment) -> StoreState:
    """Read the subscription's current state from the App Store Server API."""
    if not original_transaction_id:
        raise AppStoreError("not_found")
    try:
        response = _api_client(environment).get_all_subscription_statuses(original_transaction_id)
    except APIException as error:
        if error.http_status_code in (400, 404):
            raise AppStoreError("not_found") from error
        logger.error("App Store Server API request failed with HTTP %s", error.http_status_code)
        raise AppStoreError("unavailable") from error
    except Exception as error:  # network failures from requests
        logger.error("App Store Server API request failed: %s", type(error).__name__)
        raise AppStoreError("unavailable") from error

    verifier = _verifier(environment)
    for group in response.data or []:
        for item in group.lastTransactions or []:
            if item.originalTransactionId != original_transaction_id:
                continue
            try:
                transaction = verifier.verify_and_decode_signed_transaction(item.signedTransactionInfo)
                renewal = (
                    verifier.verify_and_decode_renewal_info(item.signedRenewalInfo)
                    if item.signedRenewalInfo
                    else None
                )
            except VerificationException as error:
                raise AppStoreError("invalid_signature") from error
            return state_from_apple(item.rawStatus, transaction, renewal, environment)
    raise AppStoreError("not_found")
