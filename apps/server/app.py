import os
import secrets
import hashlib
import datetime
import logging
import json
import calendar
import re
import uuid
from datetime import date, timedelta
from functools import wraps

import jwt
from flask import (
    Flask,
    request,
    jsonify,
    send_from_directory,
    g,
    Blueprint,
    redirect,
)
from werkzeug.utils import safe_join
from werkzeug.security import generate_password_hash, check_password_hash
from flask_cors import CORS
from flask_migrate import Migrate
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_talisman import Talisman
from sqlalchemy import func, extract, desc, or_, text
from sqlalchemy.exc import IntegrityError

from services import app_store_service, google_play_service
from services.store_billing import (
    StoreOwnershipError,
    find_store_subscription,
    notification_already_handled,
    record_notification_and_commit,
    store_state_response,
    tokens_match,
    upsert_store_subscription,
    user_for_account_token,
)
from models import (
    db,
    User,
    Database,
    Bill,
    Payment,
    RefreshToken,
    Subscription,
    StoreSubscription,
    StripeWebhookEvent,
    UserInvite,
    UserDevice,
    BillShare,
    CategoryBudget,
    ShareAuditLog,
    OAuthAccount,
    OAuthStateUse,
    TwoFAConfig,
    TwoFAChallenge,
    WebAuthnCredential,
    ClientMutation,
    TelemetrySettings,
    SecurityConfirmation,
    user_database_access,
)
from migration import migrate_sqlite_to_pg
from db_migrations import run_pending_migrations
from services.email import (
    send_verification_email,
    send_password_reset_email,
    send_welcome_email,
    send_invite_email,
)
from services.stripe_service import (
    create_checkout_session,
    create_portal_session,
    is_portal_configured,
    construct_webhook_event,
    get_subscription,
    cancel_subscription,
    update_subscription,
    STRIPE_PUBLISHABLE_KEY,
    get_billing_readiness,
    log_missing_billing_configuration,
)
from services.crash_reporting import init_crash_reporting
from services.telemetry import telemetry
from services.scheduler import scheduler
from services.product_analytics import analytics_sources
from services.logging_config import (
    setup_logging,
    get_logger,
    request_logging_middleware,
    log_auth_event,
    log_security_event,
    log_audit_event,
)
from config import (
    DEPLOYMENT_MODE,
    ENABLE_REGISTRATION,
    REQUIRE_EMAIL_VERIFICATION,
    ENABLE_BILLING,
    EMAIL_ENABLED,
    is_saas,
    is_self_hosted,
    get_public_config,
    get_mobile_capabilities,
    get_plan_for_stripe_price_id,
    SERVER_VERSION,
    OAUTH_PROVIDER_PUBLIC_INFO,
    get_oauth_provider_config,
    get_enabled_oauth_providers,
    get_oauth_redirect_uris,
    OAUTH_AUTO_REGISTER,
    ENABLE_2FA,
    ENABLE_PASSKEYS,
    WEBAUTHN_RP_ID,
    WEBAUTHN_RP_NAME,
    WEBAUTHN_EXPECTED_ORIGINS,
    DEFAULT_USER_CURRENCY,
    SUPPORTED_CURRENCIES,
)
from currency import currency_amount_value, quantize_currency_amount
from percentage import validate_percentage
from validation import (
    validate_email,
    validate_username,
    validate_password,
    validate_amount,
    validate_date,
    validate_frequency,
    validate_bill_name,
    validate_category,
    validate_notes,
    validate_database_name,
)

# Backwards-compatible export for tests that patch provider config in-place.
OAUTH_PROVIDERS = __import__("config").OAUTH_PROVIDERS

# --- JWT Configuration ---
# In production, JWT_SECRET_KEY must be explicitly set
_jwt_secret = os.environ.get("JWT_SECRET_KEY") or os.environ.get("FLASK_SECRET_KEY")

_INSECURE_SECRET_VALUES = {
    "change-me",
    "change-me-generate-with-openssl",
    "changeme",
    "secret",
}


def _validate_configured_secret(name, value):
    """Reject public placeholders and weak configured signing secrets."""
    if not value:
        return
    normalized = value.strip().lower()
    if normalized in _INSECURE_SECRET_VALUES or normalized.startswith("change-me"):
        raise RuntimeError(f"{name} uses an insecure placeholder value")
    if len(value) < 32 and os.environ.get("FLASK_ENV") != "testing":
        raise RuntimeError(f"{name} must contain at least 32 characters")


_validate_configured_secret("JWT_SECRET_KEY", _jwt_secret)

# --- Initialize Structured Logging ---
# Environment variables: LOG_LEVEL, LOG_FORMAT, LOG_REQUESTS, LOG_SQL
setup_logging()
logger = get_logger(__name__)

if not _jwt_secret:
    if (
        os.environ.get("FLASK_ENV") == "production"
        or os.environ.get("ENVIRONMENT") == "production"
        or os.environ.get("DEPLOYMENT_MODE") in {"self-hosted", "saas"}
    ):
        raise RuntimeError(
            "JWT_SECRET_KEY or FLASK_SECRET_KEY must be set in production"
        )
    # Development only - generate ephemeral key with warning
    _jwt_secret = secrets.token_hex(32)
    logger.warning(
        "No JWT_SECRET_KEY set - using ephemeral key. Tokens will be invalid after restart."
    )
JWT_SECRET_KEY = _jwt_secret
JWT_ACCESS_TOKEN_EXPIRES = timedelta(minutes=15)
JWT_REFRESH_TOKEN_EXPIRES = timedelta(days=7)
CHANGE_TOKEN_EXPIRES = timedelta(minutes=15)
REFRESH_TOKEN_COOKIE_NAME = "bm_refresh_token"  # nosec B105

# --- Blueprints ---
api_v2_bp = Blueprint("api_v2", __name__, url_prefix="/api/v2")
spa_bp = Blueprint("spa", __name__)

# --- Rate Limiter (initialized in create_app) ---
# No default limits - only apply rate limiting to sensitive endpoints (auth)
# Set RATE_LIMIT_ENABLED=false to disable rate limiting (for testing)
RATE_LIMIT_ENABLED = os.environ.get("RATE_LIMIT_ENABLED", "true").lower() != "false"

limiter = Limiter(
    key_func=get_remote_address,
    storage_uri="memory://",
    enabled=RATE_LIMIT_ENABLED,
)


def _is_production_security_mode():
    """Return True when strict cookie/security defaults should be used."""
    if os.environ.get("FLASK_ENV") == "testing":
        return False
    return (
        os.environ.get("FLASK_ENV") == "production"
        or os.environ.get("ENVIRONMENT") == "production"
        or os.environ.get("DEPLOYMENT_MODE") in {"self-hosted", "saas"}
        or "billmanager.app" in os.environ.get("APP_URL", "")
    )


def _set_refresh_cookie(response, refresh_token):
    """Attach an HttpOnly refresh-token cookie to a response."""
    response.set_cookie(
        REFRESH_TOKEN_COOKIE_NAME,
        refresh_token,
        max_age=int(JWT_REFRESH_TOKEN_EXPIRES.total_seconds()),
        httponly=True,
        secure=_is_production_security_mode(),
        samesite="Lax",
        path="/api/v2/auth",
    )
    return response


def _clear_refresh_cookie(response):
    """Delete refresh-token cookie."""
    response.delete_cookie(
        REFRESH_TOKEN_COOKIE_NAME,
        path="/api/v2/auth",
        secure=_is_production_security_mode(),
        httponly=True,
        samesite="Lax",
    )
    return response


def _get_refresh_token_from_request():
    """Resolve refresh token from JSON body first, then HttpOnly cookie."""
    data = request.get_json(silent=True) or {}
    return data.get("refresh_token") or request.cookies.get(REFRESH_TOKEN_COOKIE_NAME)


# --- JWT Helper Functions ---


def create_access_token(user_id, role):
    """Create a short-lived access token."""
    payload = {
        "user_id": user_id,
        "role": role,
        "type": "access",
        "exp": datetime.datetime.now(datetime.timezone.utc) + JWT_ACCESS_TOKEN_EXPIRES,
        "iat": datetime.datetime.now(datetime.timezone.utc),
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm="HS256")


def create_refresh_token(user_id, device_info=None):
    """Create a long-lived refresh token and store hash in database."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expires_at = (
        datetime.datetime.now(datetime.timezone.utc) + JWT_REFRESH_TOKEN_EXPIRES
    )

    refresh = RefreshToken(
        user_id=user_id,
        token_hash=token_hash,
        expires_at=expires_at,
        device_info=device_info,
    )
    try:
        db.session.add(refresh)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        logger.error(f"Failed to create refresh token for user {user_id}: {e}")
        raise

    return token


def verify_access_token(token):
    """Verify and decode an access token."""
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=["HS256"])
        if payload.get("type") != "access":
            return None
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def consume_refresh_token(token):
    """Atomically validate and revoke a refresh token."""
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    consumed = db.session.execute(
        db.update(RefreshToken)
        .where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked.is_(False),
            RefreshToken.expires_at > now,
        )
        .values(revoked=True)
        .returning(RefreshToken.user_id, RefreshToken.device_info)
    ).first()
    if not consumed:
        db.session.rollback()
        return None
    return {
        "user_id": consumed.user_id,
        "device_info": consumed.device_info,
    }


def check_bill_access(bill):
    """Check if the current JWT user can access a bill's database.

    In '_all_' mode, verifies the bill's database is in the user's accessible list.
    In single-database mode, verifies the bill belongs to the target database.

    Returns:
        True if access is granted, or a (response, status_code) tuple on failure.
    """
    if g.jwt_db_name == "_all_":
        user = db.session.get(User, g.jwt_user_id)
        bill_db = db.session.get(Database, bill.database_id)
        if not bill_db or bill_db not in user.accessible_databases:
            return jsonify({"success": False, "error": "Access denied"}), 403
    else:
        target_db = Database.query.filter_by(name=g.jwt_db_name).first()
        if not target_db or bill.database_id != target_db.id:
            return jsonify({"success": False, "error": "Access denied"}), 403
    return True


def _error_response(code, message, status_code, details=None):
    """Build the additive common API error shape without breaking legacy fields."""
    payload = {"success": False, "error": message, "code": code}
    if details is not None:
        payload["details"] = details
    response = jsonify(payload)
    response.status_code = status_code
    return response


def _normalize_utc_naive(value):
    """Normalize database/client timestamps for safe optimistic comparisons."""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return value


def _isoformat_utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    else:
        value = value.astimezone(datetime.timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def _parse_base_updated_at(data):
    # Omitting the field preserves compatibility with older clients that did
    # not implement optimistic concurrency. Once a client sends the field, it
    # must be a valid RFC3339 version token; null/empty/malformed values must
    # never silently disable the stale-write check.
    if "base_updated_at" not in data:
        return None, None

    parsed, timestamp_error = _parse_sync_timestamp(data.get("base_updated_at"))
    if timestamp_error:
        return None, _error_response(
            "invalid_base_updated_at",
            "base_updated_at must be an RFC3339 timestamp with a UTC offset",
            400,
        )
    return parsed, None


_RFC3339_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}"
    r"(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$"
)


def _parse_sync_timestamp(value):
    """Parse a required RFC3339 sync timestamp into naive UTC."""
    if value in (None, ""):
        return None, "missing_base_updated_at"
    if not isinstance(value, str) or not _RFC3339_TIMESTAMP.fullmatch(value):
        return None, "invalid_base_updated_at"
    try:
        normalized_value = value[:-1] + "+00:00" if value[-1] in "Zz" else value
        parsed = datetime.datetime.fromisoformat(normalized_value)
        return _normalize_utc_naive(parsed), None
    except (ValueError, OverflowError):
        return None, "invalid_base_updated_at"


def _is_positive_integer_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _duplicate_sync_entity_ids(changes, deletions):
    """Find existing entity IDs referenced more than once in one batch."""
    counts = {}

    for change in changes:
        if not isinstance(change, dict):
            continue
        entity_id = change.get("id")
        if not _is_positive_integer_id(entity_id):
            continue
        counts[entity_id] = counts.get(entity_id, 0) + 1

    for deletion in deletions:
        if not isinstance(deletion, dict):
            continue
        entity_id = deletion.get("id")
        if not _is_positive_integer_id(entity_id):
            continue
        counts[entity_id] = counts.get(entity_id, 0) + 1

    return {entity_id for entity_id, count in counts.items() if count > 1}


def _sync_timestamp_conflicts(client_time, server_time):
    """Treat the normalized timestamp as an exact server version token."""
    normalized_client = _normalize_utc_naive(client_time)
    normalized_server = _normalize_utc_naive(server_time)
    return normalized_client != normalized_server


def _bill_conflict_data(bill):
    return {
        "id": bill.id,
        "database_id": bill.database_id,
        "name": bill.name,
        "amount": bill.amount,
        "varies": bill.is_variable,
        "frequency": bill.frequency,
        "frequency_type": bill.frequency_type,
        "frequency_config": bill.frequency_config,
        "next_due": bill.due_date,
        "auto_payment": bill.auto_pay,
        "icon": bill.icon,
        "type": bill.type,
        "account": bill.account,
        "category": bill.category,
        "notes": bill.notes,
        "reminder_enabled": bill.reminder_enabled,
        "reminder_days": parse_reminder_days(bill.reminder_days),
        "archived": bill.archived,
        "last_updated": _isoformat_utc(bill.last_updated),
    }


def _payment_conflict_data(payment):
    return {
        "id": payment.id,
        "bill_id": payment.bill_id,
        "amount": payment.amount,
        "payment_date": payment.payment_date,
        "notes": payment.notes,
        "updated_at": _isoformat_utc(payment.updated_at),
    }


def _share_conflict_data(share):
    return {
        "id": share.id,
        "bill_id": share.bill_id,
        "owner_user_id": share.owner_user_id,
        "shared_with_user_id": share.shared_with_user_id,
        "shared_with_identifier": share.shared_with_identifier,
        "identifier_type": share.identifier_type,
        "status": share.status,
        "split_type": share.split_type,
        "split_value": float(share.split_value)
        if share.split_value is not None
        else None,
        "recipient_paid_date": _isoformat_utc(share.recipient_paid_date),
        "updated_at": _isoformat_utc(share.updated_at),
    }


def _optimistic_conflict(data, entity, entity_id, server_updated_at, server_data):
    base_updated_at, error = _parse_base_updated_at(data)
    if error:
        return error
    normalized_server = _normalize_utc_naive(server_updated_at)
    if (
        base_updated_at is None
        or (
            normalized_server is not None
            and base_updated_at == normalized_server
        )
    ):
        return None

    response = jsonify(
        {
            "success": False,
            "error": "Resource has changed since it was last read",
            "code": "resource_conflict",
            "conflict": {
                "entity": entity,
                "entity_id": entity_id,
                "reason": "modified",
                "base_updated_at": data.get("base_updated_at"),
                "server_updated_at": _isoformat_utc(server_updated_at),
                "server": server_data,
            },
        }
    )
    response.status_code = 409
    return response


def _client_mutation_request_hash(data):
    serialized = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _replay_client_mutation(record):
    response = jsonify(json.loads(record.response_body))
    response.status_code = record.response_status
    response.headers["Idempotency-Replayed"] = "true"
    return response


def _mutation_replay_database_ids():
    """Resolve database IDs the current request may use for an early replay.

    A concrete ``X-Database`` value is an exact idempotency scope. ``_all_`` is
    intentionally broader and returns ``None`` so the caller can search all
    durable records owned by the authenticated user. That is required for
    share-authorized payments whose bill database is not in the recipient's
    normal database access list.
    """
    if g.jwt_db_name == "_all_":
        return None

    target_db = Database.query.filter_by(name=g.jwt_db_name).first()
    return [target_db.id] if target_db else []


def _replay_client_mutation_before_resource(data, operation):
    """Replay a completed mutation before post-state resource checks.

    Deletes remove the resource and bill moves change which ``X-Database``
    value can access it. Looking up the durable replay record first preserves
    retries while still enforcing the original user/database idempotency scope.
    """
    if "client_mutation_id" not in data:
        return None
    raw_mutation_id = data.get("client_mutation_id")
    if not isinstance(raw_mutation_id, str):
        return _error_response(
            "invalid_client_mutation_id",
            "client_mutation_id must be a UUID",
            400,
        )
    try:
        mutation_id = str(uuid.UUID(raw_mutation_id))
    except ValueError:
        return _error_response(
            "invalid_client_mutation_id",
            "client_mutation_id must be a UUID",
            400,
        )

    database_ids = _mutation_replay_database_ids()
    if database_ids == []:
        return None

    replay_query = ClientMutation.query.filter(
        ClientMutation.user_id == g.jwt_user_id,
        ClientMutation.client_mutation_id == mutation_id,
    )
    if database_ids is not None:
        replay_query = replay_query.filter(
            ClientMutation.database_id.in_(database_ids)
        )
    existing_records = replay_query.all()
    if not existing_records:
        return None

    request_hash = _client_mutation_request_hash(data)
    exact_match = next(
        (
            record
            for record in existing_records
            if record.operation == operation and record.request_hash == request_hash
        ),
        None,
    )
    if exact_match:
        return _replay_client_mutation(exact_match)

    # A UUID is scoped by user and database. Reusing it for a different
    # operation or request body in any matching scope is always an error.
    if existing_records:
        return _error_response(
            "client_mutation_id_reused",
            "client_mutation_id was already used for a different request",
            409,
        )
    return None


def _prepare_client_mutation(data, database_id, operation):
    """Validate an optional mutation UUID and replay a completed request."""
    if "client_mutation_id" not in data:
        return None, None
    raw_mutation_id = data.get("client_mutation_id")
    if not isinstance(raw_mutation_id, str):
        return None, _error_response(
            "invalid_client_mutation_id",
            "client_mutation_id must be a UUID",
            400,
        )
    try:
        mutation_id = str(uuid.UUID(raw_mutation_id))
    except ValueError:
        return None, _error_response(
            "invalid_client_mutation_id",
            "client_mutation_id must be a UUID",
            400,
        )

    request_hash = _client_mutation_request_hash(data)
    existing = ClientMutation.query.filter_by(
        user_id=g.jwt_user_id,
        database_id=database_id,
        client_mutation_id=mutation_id,
    ).first()
    if existing:
        if existing.operation != operation or existing.request_hash != request_hash:
            return None, _error_response(
                "client_mutation_id_reused",
                "client_mutation_id was already used for a different request",
                409,
            )
        return None, _replay_client_mutation(existing)

    return {
        "user_id": g.jwt_user_id,
        "database_id": database_id,
        "client_mutation_id": mutation_id,
        "operation": operation,
        "request_hash": request_hash,
    }, None


def _commit_with_client_mutation(mutation, response_payload, status_code=200):
    """Commit a mutation and replay the winner if a concurrent duplicate won."""
    if mutation:
        db.session.add(
            ClientMutation(
                **mutation,
                response_status=status_code,
                response_body=json.dumps(response_payload, sort_keys=True),
            )
        )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if mutation:
            existing = ClientMutation.query.filter_by(
                user_id=mutation["user_id"],
                database_id=mutation["database_id"],
                client_mutation_id=mutation["client_mutation_id"],
            ).first()
            if (
                existing
                and existing.operation == mutation["operation"]
                and existing.request_hash == mutation["request_hash"]
            ):
                return _replay_client_mutation(existing)
        raise
    return None


def _get_bill_for_mutation(bill_id, *, required=True, refresh=False, no_key_update=False):
    """Lock a bill row so a timestamp check and write are atomic."""
    query = Bill.query.filter_by(id=bill_id).with_for_update(key_share=no_key_update)
    if refresh:
        query = query.populate_existing()
    return query.first_or_404() if required else query.first()


def _get_payment_for_mutation(payment_id, *, required=True):
    """Lock a payment row so a timestamp check and write are atomic."""
    query = Payment.query.filter_by(id=payment_id).with_for_update()
    return query.first_or_404() if required else query.first()


def _get_share_for_mutation(share_id, *, refresh=False):
    """Lock a share row so a timestamp check and write are atomic."""
    query = BillShare.query.filter_by(id=share_id).with_for_update()
    if refresh:
        query = query.populate_existing()
    return query.first_or_404()


def resolve_accessible_db_ids():
    """Resolve the list of accessible database IDs for the current JWT user.

    In '_all_' mode, returns all databases the user can access.
    In single-database mode, returns just the target database.

    Returns:
        (accessible_db_ids, db_name_lookup) on success, or a (response, status_code) tuple on failure.
    """
    if g.jwt_db_name == "_all_":
        user = db.session.get(User, g.jwt_user_id)
        accessible_dbs = user.accessible_databases
        accessible_db_ids = [d.id for d in accessible_dbs]
        db_name_lookup = {d.id: d.display_name for d in accessible_dbs}
    else:
        target_db = Database.query.filter_by(name=g.jwt_db_name).first()
        if not target_db:
            return jsonify({"success": False, "error": "Database not found"}), 404
        accessible_db_ids = [target_db.id]
        db_name_lookup = {target_db.id: target_db.display_name}
    return accessible_db_ids, db_name_lookup


def normalize_category(value):
    """Normalize user-entered categories while preserving readable casing."""
    if value is None:
        return None
    category = str(value).strip()
    return category or None


def normalize_notes(value):
    """Normalize optional notes fields."""
    if value is None:
        return None
    notes = str(value).strip()
    return notes or None


def parse_bill_due_date(value):
    """Parse stored bill due dates without raising on legacy invalid values."""
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def serialize_settlement_share(share, direction, currency, db_name_lookup=None):
    """Serialize a shared bill as a settlement ledger row."""
    bill = share.bill
    due_date = parse_bill_due_date(bill.due_date)
    today = datetime.date.today()
    days_until_due = (due_date - today).days if due_date else None

    if share.recipient_paid_date:
        due_status = "paid"
    elif days_until_due is None:
        due_status = "unknown"
    elif days_until_due < 0:
        due_status = "overdue"
    elif days_until_due == 0:
        due_status = "due_today"
    else:
        due_status = "upcoming"

    counterparty = share.shared_with if direction == "owed_to_me" else share.owner
    counterparty_name = (
        counterparty.username
        if counterparty
        else share.shared_with_identifier
    )

    portion = share.calculate_portion(currency)
    amount = float(portion) if portion is not None else 0.0
    total_amount = float(bill.amount) if bill.amount is not None else None

    return {
        "share_id": share.id,
        "direction": direction,
        "bill_id": bill.id,
        "bill_name": bill.name,
        "bill_icon": bill.icon,
        "bill_type": bill.type,
        "database_id": bill.database_id,
        "database_name": (db_name_lookup or {}).get(bill.database_id),
        "counterparty_user_id": counterparty.id if counterparty else None,
        "counterparty_name": counterparty_name,
        "counterparty_identifier": share.shared_with_identifier,
        "amount": amount,
        "total_amount": total_amount,
        "due_date": bill.due_date,
        "days_until_due": days_until_due,
        "due_status": due_status,
        "split_type": share.split_type,
        "split_value": float(share.split_value) if share.split_value is not None else None,
        "paid": share.recipient_paid_date is not None,
        "paid_date": share.recipient_paid_date.isoformat()
        if share.recipient_paid_date
        else None,
        "created_at": share.created_at.isoformat() if share.created_at else None,
        "accepted_at": share.accepted_at.isoformat() if share.accepted_at else None,
        "share_updated_at": _isoformat_utc(share.updated_at),
        "bill_updated_at": _isoformat_utc(bill.last_updated),
    }


def resolve_budget_target_database(data):
    """Resolve a target database for budget writes from X-Database or database_id."""
    user = db.session.get(User, g.jwt_user_id)

    if data.get("database_id") is not None:
        target_db = db.session.get(Database, data["database_id"])
        if not target_db:
            return None, (jsonify({"success": False, "error": "Target database not found"}), 404)
        if target_db not in user.accessible_databases:
            return None, (jsonify({"success": False, "error": "Access denied to target database"}), 403)
        return target_db, None

    if g.jwt_db_name == "_all_":
        return None, (
            jsonify(
                {
                    "success": False,
                    "error": "database_id is required when managing budgets from All Buckets view",
                }
            ),
            400,
        )

    target_db = Database.query.filter_by(name=g.jwt_db_name).first()
    if not target_db:
        return None, (jsonify({"success": False, "error": "Database not found"}), 404)
    if target_db not in user.accessible_databases:
        return None, (jsonify({"success": False, "error": "Access denied"}), 403)
    return target_db, None


def serialize_category_budget(budget, db_name_lookup=None):
    """Convert a CategoryBudget model to API JSON."""
    return {
        "id": budget.id,
        "database_id": budget.database_id,
        "database_name": (db_name_lookup or {}).get(budget.database_id),
        "category": budget.category,
        "monthly_limit": float(budget.monthly_limit),
        "created_at": budget.created_at.isoformat() if budget.created_at else None,
        "updated_at": budget.updated_at.isoformat() if budget.updated_at else None,
    }


def parse_month_range(month):
    """Return string date bounds for a YYYY-MM month."""
    if not month:
        today = datetime.date.today()
        month = f"{today.year}-{today.month:02d}"

    try:
        year_str, month_str = month.split("-")
        year = int(year_str)
        month_number = int(month_str)
        start = datetime.date(year, month_number, 1)
    except (ValueError, AttributeError):
        return None, None, None

    if month_number == 12:
        end = datetime.date(year + 1, 1, 1)
    else:
        end = datetime.date(year, month_number + 1, 1)

    return month, start.isoformat(), end.isoformat()


DEFAULT_REMINDER_DAYS = [0, 1, 3, 7]
ALLOWED_REMINDER_DAYS = [0, 1, 3, 7, 14, 30]
INVALID_REMINDER_DAYS_ERROR = "Invalid reminder_days value"


def parse_reminder_days(value):
    """Parse reminder day offsets from API/DB values into a sorted int list."""
    if value is None or value == "":
        return DEFAULT_REMINDER_DAYS.copy()

    if isinstance(value, str):
        raw_values = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, list):
        raw_values = value
    else:
        raw_values = [value]

    days = []
    for raw_value in raw_values:
        try:
            day = int(raw_value)
        except (TypeError, ValueError):
            raise ValueError("Reminder days must be whole numbers")
        if day not in ALLOWED_REMINDER_DAYS:
            raise ValueError(
                f"Reminder days must be one of: {', '.join(str(d) for d in ALLOWED_REMINDER_DAYS)}"
            )
        if day not in days:
            days.append(day)

    return sorted(days)


def serialize_reminder_days(value):
    """Serialize reminder day offsets for storage."""
    return ",".join(str(day) for day in parse_reminder_days(value))


def jwt_required(f):
    """Decorator for JWT-protected endpoints. Sets g.jwt_user_id and g.jwt_role."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            return jsonify(
                {"success": False, "error": "Missing or invalid Authorization header"}
            ), 401

        token = auth_header.split(" ")[1]
        payload = verify_access_token(token)
        if not payload:
            return jsonify({"success": False, "error": "Invalid or expired token"}), 401

        user = db.session.get(User, payload["user_id"])
        if not user:
            return jsonify(
                {"success": False, "error": "User no longer exists"}
            ), 401

        if not _has_managed_seat_entitlement(user):
            return jsonify({"success": False, "error": "Managed seat requires an active Pro plan"}), 403

        g.jwt_user_id = user.id
        g.jwt_role = user.role

        # Get database from X-Database header for mobile clients
        # Account identity/preferences must recover even when a saved group was revoked.
        db_name = None if f.__name__ == "jwt_me" else request.headers.get("X-Database")
        if db_name:
            if db_name == "_all_":
                # Special value for all-databases view
                g.jwt_db_name = "_all_"
            else:
                target_db = Database.query.filter_by(name=db_name).first()
                if target_db and target_db in user.accessible_databases:
                    g.jwt_db_name = db_name
                else:
                    return jsonify(
                        {"success": False, "error": "Access denied to database"}
                    ), 403
        else:
            g.jwt_db_name = None

        return f(*args, **kwargs)

    return decorated_function


def jwt_admin_required(f):
    """Decorator for JWT-protected admin-only endpoints."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            return jsonify(
                {"success": False, "error": "Missing or invalid Authorization header"}
            ), 401

        token = auth_header.split(" ")[1]
        payload = verify_access_token(token)
        if not payload:
            return jsonify({"success": False, "error": "Invalid or expired token"}), 401

        user = db.session.get(User, payload["user_id"])
        if not user:
            return jsonify(
                {"success": False, "error": "User no longer exists"}
            ), 401

        if not _has_managed_seat_entitlement(user):
            return jsonify({"success": False, "error": "Managed seat requires an active Pro plan"}), 403

        if user.role != "admin":
            return jsonify({"success": False, "error": "Admin access required"}), 403

        g.jwt_user_id = user.id
        g.jwt_role = user.role
        return f(*args, **kwargs)

    return decorated_function


def _is_instance_operator(user):
    """Separate instance operators from SaaS tenant administrators."""
    if not user:
        return False
    if not is_saas():
        return user.role in {"admin", "operator"}
    configured_ids = {
        int(value)
        for value in os.environ.get("INSTANCE_OPERATOR_USER_IDS", "").split(",")
        if value.strip().isdigit()
    }
    return user.id in configured_ids


def jwt_operator_required(f):
    """Require current database-backed instance-operator authorization."""

    @wraps(f)
    @jwt_required
    def decorated_function(*args, **kwargs):
        user = db.session.get(User, g.jwt_user_id)
        if not _is_instance_operator(user):
            return jsonify({"success": False, "error": "Operator access required"}), 403
        return f(*args, **kwargs)

    return decorated_function


# --- Subscription & Tier Helpers ---


def _get_account_owner(user):
    """Resolve a tenant owner through at most the supported six-seat chain."""
    account_owner = user
    seen_user_ids = set()
    for _ in range(6):
        if account_owner is None or account_owner.id in seen_user_ids:
            return None
        seen_user_ids.add(account_owner.id)
        if account_owner.created_by_id is None:
            return account_owner
        account_owner = db.session.get(User, account_owner.created_by_id)
    return None


def _has_managed_seat_entitlement(user):
    """Return whether a user may use a managed SaaS seat right now."""
    if not is_saas() or user.created_by_id is None:
        return True
    account_owner = _get_account_owner(user)
    return bool(account_owner and get_user_effective_tier(account_owner) == "pro")


def get_user_effective_tier(user):
    """
    Get the effective tier for a user based on their subscription status.
    Returns 'free' or 'pro'.
    """
    from config import is_saas

    # Self-hosted mode: everyone gets unlimited (Pro tier)
    if not is_saas():
        return "pro"

    if any(store.entitles_pro for store in user.store_subscriptions):
        return "pro"

    if not user.subscription:
        return "free"

    return user.subscription.effective_tier


def _entitling_store_subscription(user):
    """The store subscription currently granting Pro, latest expiry first."""
    active = [store for store in user.store_subscriptions if store.entitles_pro]
    if not active:
        return None
    return max(active, key=lambda store: store.expires_at)


def _has_paid_stripe_subscription(subscription):
    """A Stripe subscription that is billing (not a local trial row)."""
    return bool(
        subscription
        and subscription.stripe_subscription_id
        and subscription.status == "active"
        and subscription.effective_tier == "pro"
    )


def _ensure_store_account_token(user):
    """Return the account's store token, creating it once without races."""
    if user.store_account_token:
        return user.store_account_token
    db.session.execute(
        text(
            "UPDATE users SET store_account_token = :token "
            "WHERE id = :user_id AND store_account_token IS NULL"
        ),
        {"token": str(uuid.uuid4()), "user_id": user.id},
    )
    db.session.commit()
    db.session.refresh(user)
    return user.store_account_token


def check_tier_limit(user, feature: str) -> tuple[bool, dict]:
    """
    Check if user is within their tier limit for a feature.

    Returns:
        tuple: (allowed: bool, info: dict with limit details)
    """
    from config import is_saas, get_tier_limits

    # Self-hosted mode: no limits
    if not is_saas():
        return True, {"limit": -1, "used": 0, "unlimited": True}

    tier = get_user_effective_tier(user)
    limits = get_tier_limits(tier)
    limit = limits.get(feature)

    # Boolean features (export, full_analytics)
    if isinstance(limit, bool):
        return limit, {"allowed": limit, "tier": tier}

    # Count current usage, including for unlimited (-1) limits so usage displays stay accurate.
    if feature == "bills":
        # Count active (non-archived) bills across user's databases
        from models import Bill

        if is_saas():
            # In SaaS mode, count bills in databases owned by this user
            used = (
                Bill.query.join(Database)
                .filter(Database.owner_id == user.id, Bill.archived == False)
                .count()
            )
        else:
            # In self-hosted mode, count bills in accessible databases
            used = (
                Bill.query.join(Database)
                .filter(
                    Database.id.in_([db.id for db in user.accessible_databases]),
                    Bill.archived == False,
                )
                .count()
            )
    elif feature == "bill_groups":
        # In SaaS mode, count databases owned by this user
        # In self-hosted mode, count databases accessible to this user
        if is_saas():
            used = Database.query.filter_by(owner_id=user.id).count()
        else:
            used = len(user.accessible_databases)
    elif feature == "users":
        # Count users who have access to databases owned by this user
        # This includes the owner themselves plus any invited users
        if is_saas():
            # Get all databases owned by this user
            owned_dbs = Database.query.filter_by(owner_id=user.id).all()
            if owned_dbs:
                # Get unique user IDs that have access to these databases
                user_ids = set()
                for owned_db in owned_dbs:
                    for u in owned_db.users:
                        user_ids.add(u.id)
                used = len(user_ids)
            else:
                used = 1  # Just the owner

            # Also count pending invitations for databases owned by this user
            pending_invites = (
                UserInvite.query.filter_by(invited_by_id=user.id)
                .filter(
                    UserInvite.accepted_at == None,
                    UserInvite.expires_at
                    > datetime.datetime.now(datetime.timezone.utc),
                )
                .count()
            )
            used += pending_invites
        else:
            used = User.query.count()
    else:
        used = 0

    if limit == -1:
        return True, {"limit": -1, "used": used, "unlimited": True, "tier": tier}

    allowed = used < limit
    return allowed, {
        "limit": limit,
        "used": used,
        "remaining": max(0, limit - used),
        "tier": tier,
    }


def subscription_required(feature: str = None, min_tier: str = None):
    """
    Decorator to require active subscription and optionally check feature limits.

    Args:
        feature: Feature to check limit for (e.g., 'bills', 'export')
        min_tier: Minimum tier required ('pro'; legacy names remain aliases)
    """

    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            from config import is_saas

            # Skip checks in self-hosted mode
            if not is_saas():
                return f(*args, **kwargs)

            user = db.session.get(User, g.jwt_user_id)
            if not user:
                return jsonify({"success": False, "error": "User not found"}), 404

            tier = get_user_effective_tier(user)

            # Check minimum tier if specified
            if min_tier:
                tier_order = {"free": 0, "basic": 1, "plus": 1, "pro": 1}
                if tier_order.get(tier, 0) < tier_order.get(min_tier, 0):
                    return jsonify(
                        {
                            "success": False,
                            "error": f"This feature requires {min_tier.title()} tier or higher",
                            "upgrade_required": True,
                            "required_tier": min_tier,
                            "current_tier": tier,
                        }
                    ), 403

            # Check feature limit if specified
            if feature:
                allowed, info = check_tier_limit(user, feature)
                if not allowed:
                    return jsonify(
                        {
                            "success": False,
                            "error": f"You have reached your {feature} limit. Upgrade for more.",
                            "upgrade_required": True,
                            "limit_info": info,
                        }
                    ), 403

            return f(*args, **kwargs)

        return decorated_function

    return decorator


# --- Logic Helpers ---


def calculate_next_due_date(
    current_due, frequency, frequency_type="simple", frequency_config=None
):
    if frequency_config is None:
        frequency_config = {}
    if isinstance(current_due, str):
        current_date = datetime.date.fromisoformat(current_due)
    else:
        current_date = current_due

    if frequency == "once":
        return current_date
    elif frequency == "weekly":
        return current_date + timedelta(days=7)
    elif frequency in ("bi-weekly", "biweekly"):
        return current_date + timedelta(days=14)
    elif frequency == "monthly":
        if frequency_type == "specific_dates" and "dates" in frequency_config:
            dates = frequency_config["dates"]
            current_day = current_date.day
            next_dates = [d for d in dates if d > current_day]
            if next_dates:
                next_day = min(next_dates)
                try:
                    return current_date.replace(day=next_day)
                except ValueError:
                    pass
            next_month = current_date.month + 1
            next_year = current_date.year
            if next_month > 12:
                next_month = 1
                next_year += 1
            next_day = min(dates)
            max_day = calendar.monthrange(next_year, next_month)[1]
            return datetime.date(next_year, next_month, min(next_day, max_day))
        else:
            month = current_date.month + 1
            year = current_date.year
            if month > 12:
                month = 1
                year += 1
            day = min(current_date.day, calendar.monthrange(year, month)[1])
            return datetime.date(year, month, day)
    elif frequency == "quarterly":
        month = current_date.month + 3
        year = current_date.year
        if month > 12:
            month -= 12
            year += 1
        day = min(current_date.day, calendar.monthrange(year, month)[1])
        return datetime.date(year, month, day)
    elif frequency == "yearly":
        try:
            return current_date.replace(year=current_date.year + 1)
        except ValueError:
            return current_date.replace(year=current_date.year + 1, day=28)
    elif frequency == "custom" and frequency_type == "multiple_weekly":
        days_of_week = frequency_config.get("days", [])
        if not days_of_week:
            return current_date + timedelta(days=7)
        current_weekday = current_date.weekday()
        next_days = [d for d in days_of_week if d > current_weekday]
        if next_days:
            return current_date + timedelta(days=min(next_days) - current_weekday)
        else:
            return current_date + timedelta(
                days=7 - current_weekday + min(days_of_week)
            )
    return current_date + timedelta(days=30)


def parse_frequency_config(value):
    """Parse a bill frequency config stored as JSON text or a dict."""
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def forecast_bill_occurrences(
    bill, amount, start_date, end_date, source, db_name, currency, share=None
):
    """Generate projected bill occurrences in the half-open window [start_date, end_date).

    A one-time bill never advances. If its due date is still before the window
    after the walk, it is outside the window and must not be emitted.
    """
    due_date = parse_bill_due_date(bill.due_date)
    if not due_date:
        return []

    frequency_config = parse_frequency_config(bill.frequency_config)
    guard = 0
    while due_date < start_date and guard < 250:
        next_due = calculate_next_due_date(
            due_date, bill.frequency, bill.frequency_type, frequency_config
        )
        if next_due <= due_date:
            break
        due_date = next_due
        guard += 1

    occurrences = []
    guard = 0
    while due_date < end_date and guard < 250:
        if due_date < start_date:
            break
        signed_amount = amount if bill.type == "deposit" else -amount
        occurrences.append(
            {
                "date": due_date.isoformat(),
                "bill_id": bill.id,
                "bill_name": bill.name,
                "bill_icon": bill.icon,
                "bill_type": bill.type,
                "database_id": bill.database_id,
                "database_name": db_name,
                "source": source,
                "share_id": share.id if share else None,
                "counterparty_name": share.owner.username if share and share.owner else None,
                "amount": currency_amount_value(abs(amount), currency),
                "signed_amount": currency_amount_value(signed_amount, currency),
                "category": bill.category,
                "account": bill.account,
                "is_variable": bool(bill.is_variable),
            }
        )
        next_due = calculate_next_due_date(
            due_date, bill.frequency, bill.frequency_type, frequency_config
        )
        if next_due <= due_date:
            break
        due_date = next_due
        guard += 1
    return occurrences


def _record_login_if_due(user, now=None):
    """Record a successful login at most once per rolling 24-hour period."""
    current = now or datetime.datetime.now(datetime.timezone.utc)
    current_naive = current.replace(tzinfo=None) if current.tzinfo else current
    previous = user.last_login_at
    if previous:
        previous_naive = (
            previous.replace(tzinfo=None) if previous.tzinfo else previous
        )
        if current_naive - previous_naive < datetime.timedelta(days=1):
            return False

    user.last_login_at = current_naive
    return True


def _current_user_currency():
    """Return the authenticated user's persisted currency preference."""
    user = db.session.get(User, g.jwt_user_id)
    return user.currency if user and user.currency else DEFAULT_USER_CURRENCY


# --- API v2 Routes (JWT Auth for Mobile) ---


@api_v2_bp.route("/auth/login", methods=["POST"])
@limiter.limit("20 per minute")
def jwt_login():
    """JWT login endpoint for mobile apps."""
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict) or not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    username = data.get("username")
    password = data.get("password")
    device_info = data.get("device_info")

    if not username or not password:
        return jsonify(
            {"success": False, "error": "Username and password required"}
        ), 400

    user = User.query.filter_by(username=username).first()
    if not user or not user.check_password(password):
        return jsonify({"success": False, "error": "Invalid username or password"}), 401

    # Commit any password hash migration that occurred during check_password
    db.session.commit()

    # Check email verification only if email service is configured and verification is required
    if EMAIL_ENABLED and REQUIRE_EMAIL_VERIFICATION and not user.is_email_verified:
        return jsonify(
            {
                "success": False,
                "error": "Please verify your email before logging in",
                "email_verification_required": True,
            }
        ), 403

    # Handle password change requirement
    if user.password_change_required:
        token = user.generate_change_token(CHANGE_TOKEN_EXPIRES)
        db.session.commit()
        return jsonify(
            {
                "success": False,
                "error": "Password change required",
                "password_change_required": True,  # nosec B105
                "change_token": token,
            }
        ), 403

    # Check if 2FA is enabled for this user
    if user.twofa_config and user.twofa_config.is_enabled:
        session_token = secrets.token_urlsafe(32)
        session_hash = hashlib.sha256(session_token.encode()).hexdigest()

        challenge = TwoFAChallenge(
            user_id=user.id,
            token_hash=session_hash,
            challenge_type="pending",
            expires_at=_naive_utcnow() + datetime.timedelta(minutes=10),
        )
        db.session.add(challenge)
        db.session.commit()

        methods = []
        if user.twofa_config.email_otp_enabled:
            methods.append("email_otp")
        if user.twofa_config.passkey_enabled:
            methods.append("passkey")
        methods.append("recovery")

        return jsonify(
            {
                "success": False,
                "twofa_required": True,
                "twofa_session_token": session_token,
                "twofa_methods": methods,
            }
        ), 403

    if _record_login_if_due(user):
        db.session.commit()

    # Create tokens
    access_token = create_access_token(user.id, user.role)
    refresh_token = create_refresh_token(user.id, device_info)

    # Get accessible databases
    databases = [
        {"id": d.id, "name": d.name, "display_name": d.display_name}
        for d in user.accessible_databases
    ]

    response = jsonify(
        {
            "success": True,
            "data": {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_in": int(JWT_ACCESS_TOKEN_EXPIRES.total_seconds()),
                "token_type": "Bearer",  # nosec B105
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "role": user.role,
                    "is_account_owner": user.is_account_owner if is_saas() else user.role == "admin",
                    "currency": user.currency,
                },
                "databases": databases,
            },
        }
    )
    return _set_refresh_cookie(response, refresh_token)


@api_v2_bp.route("/auth/refresh", methods=["POST"])
def jwt_refresh():
    """Refresh access token using a valid refresh token."""
    refresh_token = _get_refresh_token_from_request()

    if not refresh_token:
        return jsonify({"success": False, "error": "Refresh token required"}), 400

    stored_token = consume_refresh_token(refresh_token)
    if not stored_token:
        return jsonify(
            {"success": False, "error": "Invalid or expired refresh token"}
        ), 401

    user = db.session.get(User, stored_token["user_id"])
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 401

    # Rotate refresh token on every refresh to limit replay window.
    access_token = create_access_token(user.id, user.role)
    new_refresh_token = create_refresh_token(user.id, stored_token["device_info"])

    response = jsonify(
        {
            "success": True,
            "data": {
                "access_token": access_token,
                "refresh_token": new_refresh_token,
                "expires_in": int(JWT_ACCESS_TOKEN_EXPIRES.total_seconds()),
                "token_type": "Bearer",  # nosec B105
            },
        }
    )
    return _set_refresh_cookie(response, new_refresh_token)


@api_v2_bp.route("/auth/logout", methods=["POST"])
def jwt_logout():
    """Revoke refresh token (logout from device)."""
    refresh_token = _get_refresh_token_from_request()

    if refresh_token:
        token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()
        stored_token = RefreshToken.query.filter_by(token_hash=token_hash).first()
        if stored_token:
            stored_token.revoked = True
            db.session.commit()

    response = jsonify({"success": True, "message": "Logged out successfully"})
    return _clear_refresh_cookie(response)


@api_v2_bp.route("/auth/logout-all", methods=["POST"])
@jwt_required
def jwt_logout_all():
    """Revoke all refresh tokens for the current user (logout from all devices)."""
    RefreshToken.query.filter_by(user_id=g.jwt_user_id, revoked=False).update(
        {"revoked": True}
    )
    db.session.commit()
    response = jsonify({"success": True, "message": "Logged out from all devices"})
    return _clear_refresh_cookie(response)


# --- Registration & Password Reset Endpoints ---


@api_v2_bp.route("/auth/register", methods=["POST"])
@limiter.limit("10 per minute;30 per hour")
def register():
    """Register a new user account."""
    # Check if registration is enabled
    if not ENABLE_REGISTRATION:
        return jsonify({"success": False, "error": "Registration is disabled"}), 403

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    username = data.get("username", "").strip().lower()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    # Validation
    errors = []

    # Validate username
    is_valid, error = validate_username(username)
    if not is_valid:
        errors.append(error)

    # Validate email
    is_valid, error = validate_email(email)
    if not is_valid:
        errors.append(error)

    # Validate password
    is_valid, error = validate_password(password)
    if not is_valid:
        errors.append(error)

    if errors:
        return jsonify({"success": False, "error": errors[0], "errors": errors}), 400

    # Check if username or email already exists
    if User.query.filter_by(username=username).first():
        return jsonify({"success": False, "error": "Username already taken"}), 409
    if User.query.filter_by(email=email).first():
        return jsonify({"success": False, "error": "Email already registered"}), 409

    # Create user - in SaaS mode, each registered user is an admin of their own account
    user_role = "admin" if is_saas() else "user"
    user = User(username=username, email=email, role=user_role)
    user.set_password(password)

    # For self-hosted mode without email verification, mark as verified
    if not REQUIRE_EMAIL_VERIFICATION:
        user.email_verified_at = datetime.datetime.now(datetime.timezone.utc)
        token = None
    else:
        # Generate email verification token
        token = user.generate_email_verification_token()

    # Trial provisioning must survive temporary payment configuration outages.
    billing_enabled = ENABLE_BILLING
    # Set trial only in SaaS mode with billing
    if billing_enabled:
        user.trial_ends_at = datetime.datetime.now(datetime.timezone.utc) + timedelta(
            days=30
        )

    db.session.add(user)

    # Create a default "Personal" database for the user
    default_db = Database(
        name=f"{username}_personal",
        display_name="Personal Finances",
        description="Your personal finance tracker",
    )
    db.session.add(default_db)
    db.session.flush()  # Get the IDs

    # In SaaS mode, set the owner_id to track which admin owns this database
    if is_saas():
        default_db.owner_id = user.id

    # Grant user access to their default database
    user.accessible_databases.append(default_db)

    # Create subscription only in SaaS mode with billing
    if billing_enabled:
        subscription = Subscription(
            user_id=user.id, status="trialing", trial_ends_at=user.trial_ends_at
        )
        db.session.add(subscription)

    db.session.commit()

    # Send verification email if required
    email_sent = False
    if REQUIRE_EMAIL_VERIFICATION and token:
        email_sent = send_verification_email(email, token, username)
        message = "Account created! Please check your email to verify your account."
    else:
        message = "Account created! You can now log in."
        # Send welcome email directly if no verification needed
        send_welcome_email(email, username)

    return jsonify(
        {
            "success": True,
            "message": message,
            "email_sent": email_sent,
            "email_verification_required": REQUIRE_EMAIL_VERIFICATION,
            "user": {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "currency": user.currency,
            },
        }
    ), 201


@api_v2_bp.route("/auth/verify-email", methods=["POST"])
def verify_email():
    """Verify email address with token."""
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    token = data.get("token", "")
    if not token:
        return jsonify({"success": False, "error": "Token required"}), 400

    # Find user with this token
    user = User.find_by_email_verification_token(token)
    if not user:
        return jsonify({"success": False, "error": "Invalid or expired token"}), 400

    if not user.verify_email_token(token):
        return jsonify({"success": False, "error": "Token expired"}), 400

    # Mark email as verified
    user.email_verified_at = datetime.datetime.now(datetime.timezone.utc)
    user.email_verification_token = None
    user.email_verification_expires = None
    db.session.commit()

    # Send welcome email
    send_welcome_email(user.email, user.username)

    return jsonify(
        {"success": True, "message": "Email verified successfully! You can now log in."}
    )


@api_v2_bp.route("/auth/resend-verification", methods=["POST"])
@limiter.limit("3 per hour")
def resend_verification():
    """Resend email verification link."""
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    email = data.get("email", "").strip().lower()
    if not email:
        return jsonify({"success": False, "error": "Email required"}), 400

    user = User.query.filter_by(email=email).first()

    # Always return success to prevent email enumeration
    if not user or user.is_email_verified:
        return jsonify(
            {
                "success": True,
                "message": "If this email exists and is unverified, a new link has been sent.",
            }
        )

    # Generate new token
    token = user.generate_email_verification_token()
    db.session.commit()

    # Send verification email
    send_verification_email(email, token, user.username)

    return jsonify(
        {
            "success": True,
            "message": "If this email exists and is unverified, a new link has been sent.",
        }
    )


@api_v2_bp.route("/auth/forgot-password", methods=["POST"])
@limiter.limit("10 per minute;30 per hour")
def forgot_password():
    """Request password reset email."""
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    email = data.get("email", "").strip().lower()
    if not email:
        return jsonify({"success": False, "error": "Email required"}), 400

    user = User.query.filter_by(email=email).first()

    # Always return success to prevent email enumeration
    if not user:
        return jsonify(
            {
                "success": True,
                "message": "If this email is registered, a reset link has been sent.",
            }
        )

    # Generate reset token
    token = user.generate_password_reset_token()
    db.session.commit()

    # Send password reset email
    send_password_reset_email(email, token, user.username)

    return jsonify(
        {
            "success": True,
            "message": "If this email is registered, a reset link has been sent.",
        }
    )


@api_v2_bp.route("/auth/reset-password", methods=["POST"])
@limiter.limit("20 per minute;60 per hour")
def reset_password():
    """Reset password with token."""
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    token = data.get("token", "")
    new_password = data.get("password", "")

    if not token:
        return jsonify({"success": False, "error": "Token required"}), 400
    if not new_password or len(new_password) < 8:
        return jsonify(
            {"success": False, "error": "Password must be at least 8 characters"}
        ), 400

    # Password strength check
    has_upper = any(c.isupper() for c in new_password)
    has_lower = any(c.islower() for c in new_password)
    has_digit = any(c.isdigit() for c in new_password)
    if not (has_upper and has_lower and has_digit):
        return jsonify(
            {
                "success": False,
                "error": "Password must contain uppercase, lowercase, and a number",
            }
        ), 400

    # Find user with this token
    user = User.find_by_password_reset_token(token)
    if not user:
        return jsonify({"success": False, "error": "Invalid or expired token"}), 400

    if not user.verify_password_reset_token(token):
        return jsonify({"success": False, "error": "Token expired"}), 400

    # Update password
    user.set_password(new_password)
    user.password_reset_token = None
    user.password_reset_expires = None
    user.password_change_required = False

    # Revoke all refresh tokens for security
    RefreshToken.query.filter_by(user_id=user.id, revoked=False).update(
        {"revoked": True}
    )

    db.session.commit()

    return jsonify(
        {
            "success": True,
            "message": "Password reset successfully! You can now log in with your new password.",
        }
    )


# --- Billing Endpoints ---


@api_v2_bp.route("/billing/config", methods=["GET"])
def billing_config():
    """Get Stripe publishable key for frontend."""
    return jsonify({"success": True, "publishable_key": STRIPE_PUBLISHABLE_KEY})


@api_v2_bp.route("/billing/usage", methods=["GET"])
@jwt_required
def billing_usage():
    """Get current usage against tier limits."""
    from config import is_saas, get_tier_limits

    user = db.session.get(User, g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    tier = get_user_effective_tier(user)
    limits = get_tier_limits(tier)

    # Calculate current usage
    _, bills_info = check_tier_limit(user, "bills")
    _, bill_groups_info = check_tier_limit(user, "bill_groups")

    return jsonify(
        {
            "success": True,
            "data": {
                "tier": tier,
                "is_saas": is_saas(),
                "limits": limits,
                "usage": {
                    "bills": {
                        "used": bills_info.get("used", 0),
                        "limit": bills_info.get("limit", -1),
                        "unlimited": bills_info.get("unlimited", False),
                    },
                    "bill_groups": {
                        "used": bill_groups_info.get("used", 0),
                        "limit": bill_groups_info.get("limit", -1),
                        "unlimited": bill_groups_info.get("unlimited", False),
                    },
                },
            },
        }
    )


def _can_manage_subscription(user, subscription):
    """Account owner with a provider customer and a configured customer portal."""
    return bool(
        is_saas()
        and user.is_account_owner
        and subscription.stripe_customer_id
        and is_portal_configured()
    )


@api_v2_bp.route("/billing/create-checkout", methods=["POST"])
@jwt_required
def create_checkout():
    """Create a Stripe Checkout session for subscription."""
    readiness = get_billing_readiness()
    if not readiness["billing_enabled"]:
        log_missing_billing_configuration()
        return jsonify({"success": False, "error": "Billing is not ready"}), 503
    user = db.session.get(User, g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    # Check if user already has active paid subscription (allow trialing users to convert)
    if (
        user.subscription
        and user.subscription.is_active
        and not user.subscription.is_trialing
    ):
        return jsonify(
            {"success": False, "error": "You already have an active subscription"}
        ), 400

    # An App Store or Google Play subscription already grants Pro; a Stripe
    # checkout would bill the same account twice.
    if _entitling_store_subscription(user):
        return jsonify(
            {
                "success": False,
                "code": "subscription_active_elsewhere",
                "error": "You already have an active subscription through an app store.",
            }
        ), 409

    # A stored Stripe subscription that is not terminal (past_due, unpaid,
    # incomplete, paused, ...) must be resolved first. A second checkout would
    # charge again and could not replace it. Clients localize by `code`; the
    # message mentions the portal only when this user can open it.
    if (
        user.subscription
        and user.subscription.stripe_subscription_id
        and user.subscription.status not in TERMINAL_STRIPE_SUBSCRIPTION_STATUSES
    ):
        if _can_manage_subscription(user, user.subscription):
            message = "Your current subscription needs attention. Manage it in the billing portal instead of starting a new subscription."
        else:
            message = "Your current subscription needs attention and must be resolved before you can start a new subscription."
        return jsonify(
            {
                "success": False,
                "code": "subscription_needs_attention",
                "error": message,
            }
        ), 400

    # Get tier and interval from request
    data = request.get_json() or {}
    from config import normalize_paid_tier

    tier = normalize_paid_tier(data.get("tier", "pro"))
    interval = data.get("interval", "monthly")

    # Validate tier and interval
    if tier != "pro":
        return jsonify(
            {"success": False, "error": "Invalid tier. Must be pro"}
        ), 400
    if interval not in ("monthly", "annual"):
        return jsonify(
            {"success": False, "error": "Invalid interval. Must be monthly or annual"}
        ), 400

    # Get or create customer ID
    customer_id = None
    if user.subscription and user.subscription.stripe_customer_id:
        customer_id = user.subscription.stripe_customer_id

    result = create_checkout_session(user.id, user.email, customer_id, tier, interval)

    if "error" in result:
        return jsonify({"success": False, "error": result["error"]}), 400

    # Save customer ID if new, using the plan resolved from the checkout price.
    if result.get("customer_id") and not customer_id:
        tier, interval = result["tier"], result["interval"]
        if not user.subscription:
            subscription = Subscription(
                user_id=user.id, status="pending", tier=tier, billing_interval=interval
            )
            db.session.add(subscription)
        else:
            subscription = user.subscription
            subscription.tier = tier
            subscription.billing_interval = interval
        subscription.stripe_customer_id = result["customer_id"]
        db.session.commit()

    return jsonify(
        {
            "success": True,
            "data": {"url": result["url"], "session_id": result["session_id"]},
        }
    )


@api_v2_bp.route("/billing/portal", methods=["POST"])
@jwt_required
def billing_portal():
    """Create a Stripe Customer Portal session for subscription management."""
    user = db.session.get(User, g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    if not user.subscription or not user.subscription.stripe_customer_id:
        return jsonify({"success": False, "error": "No subscription found"}), 404

    result = create_portal_session(user.subscription.stripe_customer_id)

    if "error" in result:
        return jsonify({"success": False, "error": result["error"]}), 400

    return jsonify({"success": True, "data": {"url": result["url"]}})


@api_v2_bp.route("/billing/change-plan", methods=["POST"])
@jwt_required
def change_plan():
    """Change the subscription immediately without creating prorations."""
    from config import get_stripe_price_id, get_plan_for_stripe_price_id, normalize_paid_tier

    user = db.session.get(User, g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    if not user.subscription or not user.subscription.stripe_subscription_id:
        return jsonify(
            {"success": False, "error": "No active subscription to change"}
        ), 400

    # Only allow changes for active paid subscriptions
    if user.subscription.status not in ("active", "past_due"):
        return jsonify(
            {"success": False, "error": "Subscription must be active to change plans"}
        ), 400

    data = request.get_json() or {}
    new_tier = normalize_paid_tier(data.get("tier"))
    new_interval = data.get("interval")

    if new_tier != "pro":
        return jsonify(
            {"success": False, "error": "Invalid tier. Must be pro"}
        ), 400
    if not new_interval or new_interval not in ("monthly", "annual"):
        return jsonify(
            {"success": False, "error": "Invalid interval. Must be monthly or annual"}
        ), 400

    # Get new price ID
    new_price_id = get_stripe_price_id(new_tier, new_interval)
    if not new_price_id:
        return jsonify(
            {"success": False, "error": "Price not configured for selected plan"}
        ), 400

    # Preserve the existing no-proration provider behavior. Changing the item
    # price does not create a schedule, so the response must not promise a
    # deferred change.
    result = update_subscription(
        user.subscription.stripe_subscription_id, new_price_id, prorate=False
    )

    if "error" in result:
        return jsonify({"success": False, "error": result["error"]}), 400

    # The configured annual/monthly IDs can alias the same provider price.
    # Match the service's canonical price mapping rather than request labels.
    resolved_plan = get_plan_for_stripe_price_id(new_price_id)
    if not resolved_plan:
        return jsonify({"success": False, "error": "Stripe price ID is not recognized"}), 400
    new_tier, new_interval = resolved_plan

    # Reflect the provider-confirmed change only after the update succeeds.
    user.subscription.tier = new_tier
    user.subscription.billing_interval = new_interval
    db.session.commit()

    return jsonify(
        {
            "success": True,
            "message": f"Plan updated to {new_tier.capitalize()}",
            "effective": "immediately",
            "data": result,
        }
    )


STORE_MANAGEMENT = {"app_store": "app_store", "google_play": "google_play"}


def _store_billing_fields(user, subscription):
    """Provider-neutral fields shared by every billing status response."""
    store = _entitling_store_subscription(user)
    stripe_paid = _has_paid_stripe_subscription(subscription)
    if store:
        provider = store.provider
        manage_via = STORE_MANAGEMENT[store.provider]
    elif subscription and subscription.stripe_subscription_id:
        provider = "stripe"
        manage_via = "web"
    else:
        provider = None
        manage_via = None
    active_sources = int(stripe_paid) + sum(
        1 for item in user.store_subscriptions if item.entitles_pro
    )
    account_token = (
        _ensure_store_account_token(user) if is_saas() and user.is_account_owner else None
    )
    fields = {
        "provider": provider,
        "manage_via": manage_via,
        "duplicate_subscriptions": active_sources > 1,
        "store_account_token": account_token,
    }
    return fields, store


def _store_status_payload(store):
    """Billing status for an account whose Pro comes from a store subscription."""
    from config import get_tier_limits

    expires = store.expires_at
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    expires_naive = expires.replace(tzinfo=None) if expires.tzinfo else expires
    return {
        "status": "active",
        "has_subscription": True,
        "is_active": True,
        "is_trialing": False,
        "is_trial_expired": False,
        "tier": "pro",
        "effective_tier": "pro",
        "billing_interval": store.billing_interval,
        "limits": get_tier_limits("pro"),
        "current_period_end": expires.isoformat(),
        "cancel_at_period_end": store.auto_renew is False,
        "days_until_renewal": max(0, (expires_naive - now).days),
        "store_environment": store.environment,
    }


@api_v2_bp.route("/billing/status", methods=["GET"])
@jwt_required
def billing_status():
    """Get current subscription status from Stripe and store subscriptions."""
    from config import get_tier_limits

    user = db.session.get(User, g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    subscription = user.subscription
    store_fields, store = _store_billing_fields(user, subscription)

    if not subscription:
        data = {
            "status": "none",
            "has_subscription": False,
            "can_manage_subscription": False,
            "is_active": False,
            "is_trialing": False,
            "tier": "free",
            "effective_tier": "free",
            "limits": get_tier_limits("free"),
            "trial_ends_at": user.trial_ends_at.isoformat()
            if user.trial_ends_at
            else None,
        }
    else:
        effective_tier = subscription.effective_tier
        data = {
            "status": subscription.status,
            "has_subscription": True,
            "can_manage_subscription": _can_manage_subscription(user, subscription),
            "is_active": subscription.is_active,
            "is_trialing": subscription.is_trialing,
            "is_trial_expired": subscription.is_trial_expired,
            "plan": subscription.plan,
            "tier": subscription.tier,
            "effective_tier": effective_tier,
            "billing_interval": subscription.billing_interval,
            "limits": get_tier_limits(effective_tier),
            "trial_ends_at": subscription.trial_ends_at.isoformat()
            if subscription.trial_ends_at
            else None,
            "trial_days_remaining": subscription.trial_days_remaining,
            "current_period_end": subscription.current_period_end.isoformat()
            if subscription.current_period_end
            else None,
            "canceled_at": subscription.canceled_at.isoformat()
            if subscription.canceled_at
            else None,
            "cancel_at_period_end": subscription.cancel_at_period_end,
            "days_until_renewal": subscription.days_until_renewal,
        }

    # A paid Stripe subscription keeps describing the account; otherwise an
    # entitling store subscription does (including over a local trial row).
    if store and not _has_paid_stripe_subscription(subscription):
        data.update(_store_status_payload(store))
    data.update(store_fields)
    return jsonify({"success": True, "data": data})


# --- App Store / Google Play subscriptions (docs/in-app-billing.md) ---


def _store_purchase_owner():
    """The signed-in account owner allowed to bind a store purchase, or an error response."""
    user = db.session.get(User, g.jwt_user_id)
    if not user:
        return None, (jsonify({"success": False, "error": "User not found"}), 404)
    if not user.is_account_owner:
        return None, (
            jsonify(
                {
                    "success": False,
                    "code": "owner_required",
                    "error": "Only the account owner can manage the subscription.",
                }
            ),
            403,
        )
    return user, None


def _bind_store_state(user, state):
    """Persist verified store state for this account, or an error response."""
    token = _ensure_store_account_token(user)
    if not tokens_match(token, state.account_token):
        return None, (
            jsonify(
                {
                    "success": False,
                    "code": "purchase_belongs_to_another_account",
                    "error": "This purchase belongs to a different BillManager account.",
                }
            ),
            409,
        )
    try:
        row = upsert_store_subscription(user, state)
        db.session.commit()
    except StoreOwnershipError:
        db.session.rollback()
        return None, (
            jsonify(
                {
                    "success": False,
                    "code": "purchase_belongs_to_another_account",
                    "error": "This purchase belongs to a different BillManager account.",
                }
            ),
            409,
        )
    return row, None


_APP_STORE_VERIFY_ERRORS = {
    "invalid_signature": (400, "The purchase could not be verified."),
    "invalid_environment": (400, "The purchase could not be verified."),
    "unknown_product": (400, "This product is not a BillManager subscription."),
    "not_found": (400, "The App Store has no subscription for this purchase."),
    "unavailable": (502, "The App Store is unavailable. Please try again."),
}


@api_v2_bp.route("/billing/app-store/verify", methods=["POST"])
@limiter.limit("30 per minute")
@jwt_required
def verify_app_store_purchase():
    """Verify a StoreKit 2 signed transaction and record the subscription."""
    if not app_store_service.is_configured():
        return jsonify(
            {"success": False, "code": "store_billing_unavailable", "error": "App Store billing is not available"}
        ), 503
    user, error = _store_purchase_owner()
    if error:
        return error
    signed = (request.get_json(silent=True) or {}).get("signed_transaction")
    try:
        environment, transaction = app_store_service.verify_signed_transaction(signed)
        state = app_store_service.fetch_state(transaction.originalTransactionId, environment)
    except app_store_service.AppStoreError as failure:
        status_code, message = _APP_STORE_VERIFY_ERRORS.get(failure.code, (400, "The purchase could not be verified."))
        return jsonify({"success": False, "code": f"app_store_{failure.code}", "error": message}), status_code
    row, error = _bind_store_state(user, state)
    if error:
        return error
    return jsonify({"success": True, "data": store_state_response(row)})


@api_v2_bp.route("/webhooks/app-store", methods=["POST"])
def app_store_webhook():
    """App Store Server Notifications V2: refresh the subscription from Apple."""
    if not app_store_service.is_configured():
        return jsonify({"error": "App Store billing is not configured"}), 503
    signed_payload = (request.get_json(silent=True) or {}).get("signedPayload")
    try:
        environment, notification = app_store_service.decode_notification(signed_payload)
    except app_store_service.AppStoreError as failure:
        if failure.code == "unavailable":
            return jsonify({"error": "Verification unavailable"}), 503
        return jsonify({"error": "Invalid notification"}), 400

    event_id = notification.notificationUUID
    if not isinstance(event_id, str) or not event_id:
        return jsonify({"error": "Invalid notification"}), 400
    if notification_already_handled("app_store", event_id):
        return jsonify({"received": True, "duplicate": True})

    data = notification.data
    signed_transaction = getattr(data, "signedTransactionInfo", None)
    if not signed_transaction:
        record_notification_and_commit("app_store", event_id)
        return jsonify({"received": True, "ignored": True})
    try:
        _, transaction = app_store_service.verify_signed_transaction(signed_transaction)
        state = app_store_service.fetch_state(transaction.originalTransactionId, environment)
    except app_store_service.AppStoreError as failure:
        if failure.code == "unavailable":
            return jsonify({"error": "App Store unavailable"}), 503
        logger.warning("Ignoring App Store notification: %s", failure.code)
        record_notification_and_commit("app_store", event_id)
        return jsonify({"received": True, "ignored": True})

    existing = find_store_subscription("app_store", state.store_key)
    user = db.session.get(User, existing.user_id) if existing else user_for_account_token(state.account_token)
    if user is None:
        # Nothing to bind yet; the app verifies the purchase itself.
        record_notification_and_commit("app_store", event_id)
        return jsonify({"received": True, "ignored": True})
    try:
        upsert_store_subscription(user, state)
    except StoreOwnershipError:
        db.session.rollback()
        logger.error("App Store notification for a subscription bound to another account")
        record_notification_and_commit("app_store", event_id)
        return jsonify({"received": True, "ignored": True})
    duplicate = not record_notification_and_commit("app_store", event_id)
    return jsonify({"received": True, "duplicate": duplicate})


_GOOGLE_PLAY_VERIFY_ERRORS = {
    "invalid_token": (400, "The purchase could not be verified."),
    "unknown_product": (400, "This product is not a BillManager subscription."),
    "not_found": (400, "Google Play has no subscription for this purchase."),
    "unavailable": (502, "Google Play is unavailable. Please try again."),
}


def _acknowledge_google_play(row, needs_ack):
    """Acknowledge an entitling purchase; False when Google Play must be retried."""
    if not needs_ack or row.status not in ("active", "in_grace_period"):
        return True
    try:
        google_play_service.acknowledge(row.product_id, row.store_key)
    except google_play_service.GooglePlayError:
        return False
    return True


@api_v2_bp.route("/billing/google-play/verify", methods=["POST"])
@limiter.limit("30 per minute")
@jwt_required
def verify_google_play_purchase():
    """Verify a Google Play purchase token and record the subscription."""
    if not google_play_service.is_configured():
        return jsonify(
            {"success": False, "code": "store_billing_unavailable", "error": "Google Play billing is not available"}
        ), 503
    user, error = _store_purchase_owner()
    if error:
        return error
    purchase_token = (request.get_json(silent=True) or {}).get("purchase_token")
    try:
        state, needs_ack = google_play_service.fetch_purchase(purchase_token)
    except google_play_service.GooglePlayError as failure:
        status_code, message = _GOOGLE_PLAY_VERIFY_ERRORS.get(failure.code, (400, "The purchase could not be verified."))
        return jsonify({"success": False, "code": f"google_play_{failure.code}", "error": message}), status_code
    row, error = _bind_store_state(user, state)
    if error:
        return error
    if not _acknowledge_google_play(row, needs_ack):
        return jsonify(
            {
                "success": False,
                "code": "google_play_unavailable",
                "error": "Google Play is unavailable. Please try again.",
            }
        ), 502
    return jsonify({"success": True, "data": store_state_response(row)})


@api_v2_bp.route("/webhooks/google-play", methods=["POST"])
def google_play_webhook():
    """Google Play real-time developer notifications (Pub/Sub push)."""
    if not google_play_service.notifications_configured():
        return jsonify({"error": "Google Play notifications are not configured"}), 503
    try:
        google_play_service.verify_push_authorization(request.headers.get("Authorization"))
    except google_play_service.GooglePlayError:
        return jsonify({"error": "Unauthorized"}), 401
    try:
        message_id, notification = google_play_service.decode_push_message(request.get_json(silent=True))
    except google_play_service.GooglePlayError:
        return jsonify({"error": "Invalid notification"}), 400
    if notification_already_handled("google_play", message_id):
        return jsonify({"received": True, "duplicate": True})

    def ignore():
        record_notification_and_commit("google_play", message_id)
        return jsonify({"received": True, "ignored": True})

    if notification.get("packageName") != google_play_service.GOOGLE_PLAY_PACKAGE_NAME:
        return ignore()

    voided = notification.get("voidedPurchaseNotification")
    if isinstance(voided, dict):
        row = find_store_subscription("google_play", voided.get("purchaseToken"), for_update=True)
        if row is None:
            return ignore()
        row.status = "revoked"
        duplicate = not record_notification_and_commit("google_play", message_id)
        return jsonify({"received": True, "duplicate": duplicate})

    subscription_notification = notification.get("subscriptionNotification")
    if not isinstance(subscription_notification, dict):
        return ignore()
    try:
        state, needs_ack = google_play_service.fetch_purchase(subscription_notification.get("purchaseToken"))
    except google_play_service.GooglePlayError as failure:
        if failure.code == "unavailable":
            return jsonify({"error": "Google Play unavailable"}), 503
        logger.warning("Ignoring Google Play notification: %s", failure.code)
        return ignore()

    existing = find_store_subscription("google_play", state.store_key)
    if existing is None and state.replaces_key:
        existing = find_store_subscription("google_play", state.replaces_key)
    user = db.session.get(User, existing.user_id) if existing else user_for_account_token(state.account_token)
    if user is None:
        return ignore()
    try:
        row = upsert_store_subscription(user, state)
        db.session.commit()
    except StoreOwnershipError:
        db.session.rollback()
        logger.error("Google Play notification for a subscription bound to another account")
        return ignore()
    if not _acknowledge_google_play(row, needs_ack):
        # State is saved; redelivery retries the acknowledgement.
        return jsonify({"error": "Google Play unavailable"}), 503
    duplicate = not record_notification_and_commit("google_play", message_id)
    return jsonify({"received": True, "duplicate": duplicate})


# Stripe subscription statuses that can never bill or become active again.
TERMINAL_STRIPE_SUBSCRIPTION_STATUSES = frozenset({"canceled", "incomplete_expired"})


def _stripe_field(obj, key):
    """Read a field from a webhook dict or an SDK StripeObject (not a dict)."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    try:
        return obj[key]
    except (KeyError, TypeError):
        return None


def _stripe_object_id(value):
    """An expandable field is an ID string or the expanded object."""
    if value is None or isinstance(value, str):
        return value
    expanded_id = _stripe_field(value, "id")
    return value if expanded_id is None else expanded_id


def _invoice_subscription_id(invoice):
    """Stripe API 2025-03-31.basil moved invoice.subscription to
    invoice.parent.subscription_details.subscription; accept both shapes."""
    subscription_id = _stripe_object_id(_stripe_field(invoice, "subscription"))
    if subscription_id is not None:
        return subscription_id
    details = _stripe_field(_stripe_field(invoice, "parent"), "subscription_details")
    return _stripe_object_id(_stripe_field(details, "subscription"))


def _can_replace_stored_subscription(subscription, checkout_customer_id):
    """Allow a checkout to replace the stored subscription only when the
    previous one is terminal locally and at Stripe, for the same customer."""
    previous_id = subscription.stripe_subscription_id
    # Serialize with in-flight deliveries for the previous subscription and
    # re-read the row so a late update cannot overwrite the new association.
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
        {"lock_key": f"stripe-subscription:{previous_id}"},
    )
    db.session.refresh(subscription, with_for_update=True)
    if (
        subscription.stripe_subscription_id != previous_id
        or subscription.status not in TERMINAL_STRIPE_SUBSCRIPTION_STATUSES
        or not isinstance(checkout_customer_id, str)
        or not subscription.stripe_customer_id
        or subscription.stripe_customer_id != checkout_customer_id
    ):
        return False
    previous = get_subscription(previous_id)
    if "error" in previous:
        raise RuntimeError("Unable to verify previous Stripe subscription")
    return previous.get("status") in TERMINAL_STRIPE_SUBSCRIPTION_STATUSES


@api_v2_bp.route("/webhooks/stripe", methods=["POST"])
def stripe_webhook():
    """Handle verified Stripe events transactionally and in order."""
    payload = request.get_data()
    sig_header = request.headers.get("Stripe-Signature")
    if not sig_header:
        return jsonify({"error": "Missing signature"}), 400

    event = construct_webhook_event(payload, sig_header)
    if isinstance(event, dict) and "error" in event:
        if event.get("error_code") == "configuration" or event.get("error") == "Webhook secret not configured":
            log_missing_billing_configuration()
            return jsonify({"error": "Webhook secret not configured"}), 503
        return jsonify({"error": event["error"]}), 400

    supported = {
        "checkout.session.completed", "invoice.paid", "invoice.payment_failed",
        "customer.subscription.deleted", "customer.subscription.updated",
    }
    event_id = event.get("id")
    event_created = event.get("created")
    if event.get("type") in supported and (
        not isinstance(event_id, str) or not event_id.strip()
        or isinstance(event_created, bool) or not isinstance(event_created, int)
        or event_created < 0
    ):
        return jsonify({"error": "Invalid webhook event"}), 400

    event_type = event.get("type")
    data = event.get("data", {}).get("object", {})
    if event_type in {"invoice.paid", "invoice.payment_failed"}:
        subscription_id = _invoice_subscription_id(data)
    elif event_type == "checkout.session.completed":
        subscription_id = data.get("subscription")
    else:
        subscription_id = data.get("id")
    if event_type in supported and (
        (subscription_id is not None and (not isinstance(subscription_id, str) or not subscription_id.strip()))
        or (event_type not in {"invoice.paid", "invoice.payment_failed"} and not subscription_id)
    ):
        return jsonify({"error": "Invalid webhook subscription identity"}), 400

    try:
        if event_type == "checkout.session.completed":
            user_id = data.get("metadata", {}).get("user_id")
            if user_id:
                # Different checkout sessions may concern the same local user.
                db.session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                    {"lock_key": f"stripe-user:{int(user_id)}"},
                )
        if subscription_id:
            db.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                {"lock_key": f"stripe-subscription:{subscription_id}"},
            )

        db.session.add(StripeWebhookEvent(event_id=event_id, event_created=event_created))
        db.session.flush()
        if event_type not in supported:
            db.session.commit()
            return jsonify({"received": True}), 200

        # Stripe also emits invoice events for one-off, non-subscription invoices.
        if event_type in {"invoice.paid", "invoice.payment_failed"} and not subscription_id:
            db.session.commit()
            return jsonify({"received": True}), 200

        subscription = None
        if subscription_id:
            subscription = Subscription.query.filter_by(
                stripe_subscription_id=subscription_id
            ).first()
        if event_type != "checkout.session.completed" and subscription_id and not subscription:
            raise RuntimeError("Stripe subscription is not present locally yet")
        if subscription and subscription.stripe_last_event_created is not None:
            if event_created < subscription.stripe_last_event_created:
                db.session.commit()
                return jsonify({"received": True, "stale": True}), 200
            if event_created == subscription.stripe_last_event_created:
                # Stripe timestamps have second precision, not a total event order.
                # Reconcile ties from the provider rather than retrying forever or
                # choosing arbitrarily between two valid events in the same second.
                details = get_subscription(subscription_id)
                if "error" in details or not details.get("status"):
                    raise RuntimeError("Unable to reconcile simultaneous Stripe events")
                trusted_plan = get_plan_for_stripe_price_id(details.get("price_id"))
                if not trusted_plan:
                    raise RuntimeError("Unable to reconcile Stripe subscription price")
                subscription.status = details["status"]
                subscription.tier, subscription.billing_interval = trusted_plan
                subscription.plan = "_".join(trusted_plan)
                subscription.current_period_start = datetime.datetime.fromtimestamp(details["current_period_start"])
                subscription.current_period_end = datetime.datetime.fromtimestamp(details["current_period_end"])
                canceled_at = details.get("canceled_at")
                subscription.canceled_at = datetime.datetime.fromtimestamp(canceled_at) if canceled_at else (
                    datetime.datetime.now(datetime.timezone.utc) if details.get("cancel_at_period_end") else None
                )
                db.session.commit()
                return jsonify({"received": True}), 200

        if event_type == "checkout.session.completed":
            metadata = data.get("metadata", {})
            user_id = metadata.get("user_id")
            if user_id:
                user = db.session.get(User, int(user_id))
                if user:
                    if subscription is not None and subscription.user_id != user.id:
                        # Never move another user's subscription association.
                        raise RuntimeError("Conflicting Stripe subscription association")
                    replacing = bool(
                        user.subscription
                        and user.subscription.stripe_subscription_id not in (None, subscription_id)
                    )
                    if replacing and not _can_replace_stored_subscription(
                        user.subscription, data.get("customer")
                    ):
                        # Do not orphan a subscription that can still bill; that
                        # needs operator reconciliation.
                        raise RuntimeError("Conflicting Stripe subscription association")
                    details = get_subscription(subscription_id)
                    if "error" in details or not details.get("status"):
                        raise RuntimeError("Unable to reconcile Stripe subscription")
                    trusted_plan = get_plan_for_stripe_price_id(details.get("price_id"))
                    if not trusted_plan:
                        raise RuntimeError("Unable to reconcile Stripe subscription")
                    tier, interval = trusted_plan
                    subscription = user.subscription or Subscription(user_id=user.id)
                    if subscription not in db.session:
                        db.session.add(subscription)
                    subscription.stripe_customer_id = data.get("customer")
                    subscription.stripe_subscription_id = subscription_id
                    subscription.status = details["status"]
                    subscription.tier = tier
                    subscription.billing_interval = interval
                    subscription.plan = f"{tier}_{interval}"
                    if replacing:
                        # The previous subscription's cancellation does not apply.
                        subscription.canceled_at = None
                    if "error" not in details:
                        subscription.current_period_start = datetime.datetime.fromtimestamp(details["current_period_start"])
                        subscription.current_period_end = datetime.datetime.fromtimestamp(details["current_period_end"])
        elif (
            event_type in {"invoice.paid", "invoice.payment_failed"}
            and subscription.status in TERMINAL_STRIPE_SUBSCRIPTION_STATUSES
        ):
            # A late invoice event (e.g. a leftover dunning invoice paid after
            # cancellation) must not reopen a subscription that can never bill.
            pass
        elif event_type == "invoice.paid":
            details = get_subscription(subscription_id)
            if "error" in details or not details.get("status"):
                raise RuntimeError("Unable to reconcile Stripe subscription")
            subscription.status = details["status"]
            subscription.current_period_start = datetime.datetime.fromtimestamp(details["current_period_start"])
            subscription.current_period_end = datetime.datetime.fromtimestamp(details["current_period_end"])
        elif event_type == "invoice.payment_failed":
            subscription.status = "past_due"
        elif event_type == "customer.subscription.deleted":
            subscription.status = "canceled"
            subscription.canceled_at = datetime.datetime.now(datetime.timezone.utc)
        elif event_type == "customer.subscription.updated":
            subscription.status = data.get("status")
            if data.get("cancel_at_period_end"):
                subscription.canceled_at = datetime.datetime.now(datetime.timezone.utc)
            elif data.get("cancel_at_period_end") is False and subscription.status != "canceled":
                subscription.canceled_at = None
            items = data.get("items", {}).get("data", [])
            if items:
                price = items[0].get("price", {})
                trusted_plan = get_plan_for_stripe_price_id(price.get("id"))
                if trusted_plan:
                    subscription.tier, subscription.billing_interval = trusted_plan
                else:
                    subscription.tier = "free"
                    subscription.billing_interval = "monthly"
                # Billing periods are per subscription item since API 2025-03-31.basil.
                period_end = items[0].get("current_period_end")
                if period_end:
                    subscription.current_period_end = datetime.datetime.fromtimestamp(period_end)

        if subscription:
            subscription.stripe_last_event_created = event_created
        db.session.commit()
        return jsonify({"received": True}), 200
    except IntegrityError:
        db.session.rollback()
        if event_id and StripeWebhookEvent.query.filter_by(event_id=event_id).first():
            return jsonify({"received": True, "duplicate": True}), 200
        logger.error("Stripe webhook transaction failed")
        return jsonify({"error": "Webhook processing failed; Stripe may retry"}), 500
    except Exception:
        db.session.rollback()
        logger.error("Stripe webhook transaction failed")
        return jsonify({"error": "Webhook processing failed; Stripe may retry"}), 500


@api_v2_bp.route("/me", methods=["GET", "PATCH"])
@jwt_required
def jwt_me():
    """Get or update the current user's account preferences."""
    user = db.session.get(User, g.jwt_user_id)
    if request.method == "PATCH":
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            return jsonify({"success": False, "error": "Invalid JSON body"}), 400

        currency = data.get("currency")
        if not isinstance(currency, str) or currency.strip().upper() not in SUPPORTED_CURRENCIES:
            return jsonify(
                {
                    "success": False,
                    "error": "Currency must be one of: " + ", ".join(SUPPORTED_CURRENCIES),
                }
            ), 400
        user.currency = currency.strip().upper()
        db.session.commit()

    databases = [
        {"id": d.id, "name": d.name, "display_name": d.display_name}
        for d in user.accessible_databases
    ]
    return jsonify(
        {
            "success": True,
            "data": {
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "email": user.email,
                    "role": user.role,
                    "is_account_owner": user.is_account_owner
                    if is_saas()
                    else (user.role == "admin"),
                    "has_password": bool(user.password_hash),
                    "currency": user.currency,
                },
                "databases": databases,
                "current_db": g.jwt_db_name,
            },
        }
    )


@api_v2_bp.route("/account", methods=["DELETE"])
@jwt_required
def jwt_delete_account():
    """Delete the current account owner and all account data."""
    current_user = db.session.get(User, g.jwt_user_id)
    if not current_user:
        return jsonify({"success": False, "error": "User not found"}), 404

    if not current_user.is_account_owner:
        return jsonify(
            {"success": False, "error": "Only account owners can delete the account"}
        ), 403

    data = request.get_json(force=True, silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"success": False, "error": "Invalid request body"}), 400
    password = data.get("password", "")
    confirm = data.get("confirm", False)

    if current_user.password_hash:
        if not password:
            return jsonify({"success": False, "error": "Password is required"}), 400
        if not current_user.check_password(password):
            return jsonify({"success": False, "error": "Invalid password"}), 401
    else:
        if confirm is not True:
            return jsonify({"success": False, "error": "Confirmation required"}), 400
        confirmation_error = _require_security_confirmation(current_user, "delete_account")
        if confirmation_error:
            return confirmation_error

    try:
        _erase_account(current_user.id)
    except AccountErasureError:
        return jsonify(
            {
                "success": False,
                "error": "Unable to cancel subscription; account was not deleted",
            }
        ), 502

    return jsonify({"success": True, "data": {"message": "Account deleted"}})


class AccountErasureError(RuntimeError):
    """External billing could not be stopped, so nothing was erased."""


def _lock_account_users(owner_id):
    """Lock an account owner and every managed user, parents first.

    Returns the users and their depth below the owner, keyed by user ID.
    """
    # Lock the owner first, then discover and lock every generation of managed
    # users. Locking each parent before querying its children prevents a new
    # descendant from being inserted between discovery and deletion.
    owner = db.session.execute(
        db.select(User).where(User.id == owner_id).with_for_update()
    ).scalar_one()
    account_users = [owner]
    account_user_depths = {owner.id: 0}
    frontier_ids = [owner.id]

    while frontier_ids:
        children = db.session.execute(
            db.select(User)
            .where(User.created_by_id.in_(frontier_ids))
            .order_by(User.id)
            .with_for_update()
        ).scalars().all()
        next_frontier = []
        for child in children:
            if child.id in account_user_depths:
                continue
            account_user_depths[child.id] = account_user_depths[child.created_by_id] + 1
            account_users.append(child)
            next_frontier.append(child.id)
        frontier_ids = next_frontier

    return account_users, account_user_depths


def _erase_account(owner_id):
    """Cancel external billing, then delete an account and all of its data.

    Commits on success. Raises AccountErasureError, with nothing deleted, when
    a live subscription cannot be cancelled.
    """
    account_users, account_user_depths = _lock_account_users(owner_id)
    account_user_ids = list(account_user_depths)

    # Databases belong to the whole managed-user tree, not only the root
    # account owner. Locking both databases and bills closes the same
    # concurrent dependent-row race handled by the individual delete routes.
    owned_databases = db.session.execute(
        db.select(Database)
        .where(Database.owner_id.in_(account_user_ids))
        .order_by(Database.id)
        .with_for_update()
    ).scalars().all()
    owned_database_ids = [d.id for d in owned_databases]

    bill_ids = []
    if owned_database_ids:
        bill_ids = [
            bill.id
            for bill in db.session.execute(
                db.select(Bill)
                .where(Bill.database_id.in_(owned_database_ids))
                .order_by(Bill.id)
                .with_for_update()
            ).scalars().all()
        ]

    subscriptions = db.session.execute(
        db.select(Subscription)
        .where(Subscription.user_id.in_(account_user_ids))
        .order_by(Subscription.id)
        .with_for_update()
    ).scalars().all()

    # Account erasure is the final opportunity to stop external billing.
    # Cancel every live Stripe subscription before making local destructive
    # changes. If Stripe cannot confirm cancellation, preserve the local data
    # so the request can be retried safely.
    if is_saas():
        for subscription in subscriptions:
            if (
                not subscription.stripe_subscription_id
                or subscription.status in {"canceled", "incomplete_expired"}
            ):
                continue
            result = cancel_subscription(
                subscription.stripe_subscription_id, at_period_end=False
            )
            if result.get("error"):
                db.session.rollback()
                raise AccountErasureError("Stripe subscription was not cancelled")

    # Google Play subscriptions can be stopped by the server; App Store
    # subscriptions cannot, so the app asks iOS subscribers to cancel in
    # Settings before erasure. Access ends when the paid period does.
    store_subscriptions = db.session.execute(
        db.select(StoreSubscription)
        .where(StoreSubscription.user_id.in_(account_user_ids))
        .order_by(StoreSubscription.id)
        .with_for_update()
    ).scalars().all()
    if is_saas():
        for store in store_subscriptions:
            if (
                store.provider != "google_play"
                or store.auto_renew is False
                or store.status in {"expired", "revoked"}
            ):
                continue
            try:
                if not google_play_service.is_configured():
                    raise google_play_service.GooglePlayError("unavailable")
                google_play_service.cancel(store.product_id, store.store_key)
            except google_play_service.GooglePlayError as failure:
                if failure.code == "not_found":
                    continue
                db.session.rollback()
                raise AccountErasureError(
                    "Google Play subscription was not cancelled"
                ) from failure

    if account_user_ids:
        StoreSubscription.query.filter(
            StoreSubscription.user_id.in_(account_user_ids)
        ).delete(synchronize_session=False)
        db.session.execute(
            user_database_access.delete().where(
                or_(
                    user_database_access.c.user_id.in_(account_user_ids),
                    user_database_access.c.database_id.in_(owned_database_ids),
                )
            )
        )

        UserInvite.query.filter(UserInvite.invited_by_id.in_(account_user_ids)).delete(
            synchronize_session=False
        )
        RefreshToken.query.filter(RefreshToken.user_id.in_(account_user_ids)).delete(
            synchronize_session=False
        )
        UserDevice.query.filter(UserDevice.user_id.in_(account_user_ids)).delete(
            synchronize_session=False
        )
        Subscription.query.filter(Subscription.user_id.in_(account_user_ids)).delete(
            synchronize_session=False
        )
        OAuthAccount.query.filter(OAuthAccount.user_id.in_(account_user_ids)).delete(
            synchronize_session=False
        )
        TwoFAChallenge.query.filter(
            TwoFAChallenge.user_id.in_(account_user_ids)
        ).delete(synchronize_session=False)
        TwoFAConfig.query.filter(TwoFAConfig.user_id.in_(account_user_ids)).delete(
            synchronize_session=False
        )
        WebAuthnCredential.query.filter(
            WebAuthnCredential.user_id.in_(account_user_ids)
        ).delete(synchronize_session=False)
        TelemetrySettings.query.filter(
            TelemetrySettings.decided_by_user_id.in_(account_user_ids)
        ).update({"decided_by_user_id": None}, synchronize_session=False)
        ClientMutation.query.filter(
            or_(
                ClientMutation.user_id.in_(account_user_ids),
                ClientMutation.database_id.in_(owned_database_ids),
            )
        ).delete(synchronize_session=False)

        BillShare.query.filter(
            or_(
                BillShare.owner_user_id.in_(account_user_ids),
                BillShare.shared_with_user_id.in_(account_user_ids),
            )
        ).delete(synchronize_session=False)

        ShareAuditLog.query.filter(
            or_(
                ShareAuditLog.actor_user_id.in_(account_user_ids),
                ShareAuditLog.affected_user_id.in_(account_user_ids),
            )
        ).delete(synchronize_session=False)

    if bill_ids:
        ShareAuditLog.query.filter(ShareAuditLog.bill_id.in_(bill_ids)).delete(
            synchronize_session=False
        )
        BillShare.query.filter(BillShare.bill_id.in_(bill_ids)).delete(
            synchronize_session=False
        )

    for database in owned_databases:
        db.session.delete(database)

    # created_by_id has no database cascade, so children must be removed before
    # their parents. Depth also makes the ordering deterministic for retries.
    for user in sorted(
        account_users,
        key=lambda user: (account_user_depths[user.id], user.id),
        reverse=True,
    ):
        db.session.delete(user)

    db.session.commit()


@api_v2_bp.route("/bills", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_bills():
    """Get bills for the selected database (JWT version), including shared bills."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    current_user_id = g.jwt_user_id
    include_archived = request.args.get("include_archived", "false").lower() == "true"
    bill_type = request.args.get("type")
    if bill_type not in ("expense", "deposit"):
        bill_type = None

    # Handle "all databases" mode
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result  # Error response
    accessible_db_ids, db_name_lookup = result

    # Get owned bills from accessible database(s)
    query = Bill.query.filter(Bill.database_id.in_(accessible_db_ids))
    if not include_archived:
        query = query.filter_by(archived=False)
    if bill_type:
        query = query.filter_by(type=bill_type)
    owned_bills = query.order_by(Bill.due_date).all()

    # Get share counts for owned bills (how many people each bill is shared with)
    owned_bill_ids = [b.id for b in owned_bills]
    share_counts = {}
    if owned_bill_ids:
        share_count_query = (
            db.session.query(BillShare.bill_id, func.count(BillShare.id).label("count"))
            .filter(
                BillShare.bill_id.in_(owned_bill_ids),
                BillShare.status.in_(["pending", "accepted"]),
            )
            .group_by(BillShare.bill_id)
            .all()
        )
        share_counts = {row[0]: row[1] for row in share_count_query}

    # Get shared bills (bills shared with current user)
    shared_bill_query = (
        db.session.query(Bill)
        .join(BillShare, Bill.id == BillShare.bill_id)
        .filter(
            BillShare.shared_with_user_id == current_user_id,
            BillShare.status == "accepted",
        )
    )
    if not include_archived:
        shared_bill_query = shared_bill_query.filter(Bill.archived == False)
    if bill_type:
        shared_bill_query = shared_bill_query.filter(Bill.type == bill_type)
    shared_bills_data = shared_bill_query.order_by(Bill.due_date).all()

    # Create a lookup for share info
    share_lookup = {}
    if shared_bills_data:
        shares = BillShare.query.filter(
            BillShare.shared_with_user_id == current_user_id,
            BillShare.status == "accepted",
            BillShare.bill_id.in_([b.id for b in shared_bills_data]),
        ).all()
        for share in shares:
            share_lookup[share.bill_id] = share

    result = []

    # Add owned bills
    for bill in owned_bills:
        b_dict = {
            "id": bill.id,
            "name": bill.name,
            "amount": bill.amount,
            "varies": bill.is_variable,
            "frequency": bill.frequency,
            "frequency_type": bill.frequency_type,
            "frequency_config": bill.frequency_config,
            "next_due": bill.due_date,
            "auto_payment": bill.auto_pay,
            "icon": bill.icon,
            "type": bill.type,
            "account": bill.account,
            "category": bill.category,
            "notes": bill.notes,
            "reminder_enabled": bill.reminder_enabled,
            "reminder_days": parse_reminder_days(bill.reminder_days),
            "archived": bill.archived,
            "is_shared": False,
            "share_count": share_counts.get(bill.id, 0),
            "database_id": bill.database_id,
            "database_name": db_name_lookup.get(bill.database_id, "Unknown"),
            "last_updated": _isoformat_utc(bill.last_updated),
        }
        if bill.is_variable:
            avg = (
                db.session.query(func.avg(Payment.amount))
                .filter_by(bill_id=bill.id)
                .scalar()
            )
            b_dict["avg_amount"] = float(avg) if avg else 0
        result.append(b_dict)

    # Add shared bills
    for bill in shared_bills_data:
        share = share_lookup.get(bill.id)
        if not share:
            continue

        # Calculate recipient's portion
        my_portion = None
        if share.split_type and bill.amount is not None:
            my_portion = share.calculate_portion(_current_user_currency())

        # Get owner username from database owner
        database_owner = db.session.get(Database, bill.database_id)
        owner = (
            db.session.get(User, database_owner.owner_id) if database_owner else None
        )
        owner_name = owner.username if owner else "Unknown"

        b_dict = {
            "id": bill.id,
            "name": bill.name,
            "amount": bill.amount,
            "varies": bill.is_variable,
            "frequency": bill.frequency,
            "frequency_type": bill.frequency_type,
            "frequency_config": bill.frequency_config,
            "next_due": bill.due_date,
            "auto_payment": bill.auto_pay,
            "icon": bill.icon,
            "type": bill.type,
            "account": bill.account,
            "category": bill.category,
            "notes": bill.notes,
            "reminder_enabled": bill.reminder_enabled,
            "reminder_days": parse_reminder_days(bill.reminder_days),
            "archived": bill.archived,
            "is_shared": True,
            "share_info": {
                "share_id": share.id,
                "share_updated_at": _isoformat_utc(share.updated_at),
                "owner_name": owner_name,
                "my_portion": my_portion,
                "my_portion_paid": share.is_recipient_paid,
                "my_portion_paid_date": share.recipient_paid_date.isoformat()
                if share.recipient_paid_date
                else None,
            },
            "database_id": bill.database_id,
            "database_name": database_owner.display_name
            if database_owner
            else "Unknown",
            "last_updated": _isoformat_utc(bill.last_updated),
        }
        if bill.is_variable:
            avg = (
                db.session.query(func.avg(Payment.amount))
                .filter_by(bill_id=bill.id)
                .scalar()
            )
            b_dict["avg_amount"] = float(avg) if avg else 0
        result.append(b_dict)

    # Sort combined results by due date
    result.sort(key=lambda x: x["next_due"])

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/bills", methods=["POST"])
@limiter.limit("30 per minute")
@jwt_required
@subscription_required(feature="bills")
def jwt_create_bill():
    """Create a new bill (JWT version). Supports explicit database_id for creation from All Buckets mode."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    user = db.session.get(User, g.jwt_user_id)

    # Determine target database: explicit database_id takes precedence over X-Database header
    if "database_id" in data:
        target_db = db.session.get(Database, data["database_id"])
        if not target_db:
            return jsonify(
                {"success": False, "error": "Target database not found"}
            ), 404
        if target_db not in user.accessible_databases:
            return jsonify(
                {"success": False, "error": "Access denied to target database"}
            ), 403
    elif g.jwt_db_name == "_all_":
        # In All Buckets mode, database_id is required
        return jsonify(
            {
                "success": False,
                "error": "database_id is required when creating from All Buckets view",
            }
        ), 400
    else:
        target_db = Database.query.filter_by(name=g.jwt_db_name).first()
        if not target_db:
            return jsonify({"success": False, "error": "Database not found"}), 404

    mutation, mutation_response = _prepare_client_mutation(
        data, target_db.id, "bills.create"
    )
    if mutation_response:
        return mutation_response

    # Validate bill name
    is_valid, error = validate_bill_name(data.get("name", ""))
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    is_valid, error = validate_amount(
        data.get("amount"),
        allow_none=bool(data.get("varies", False)),
        currency=_current_user_currency(),
    )
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    # Validate frequency
    is_valid, error = validate_frequency(data.get("frequency", "monthly"))
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    # Validate next due date
    is_valid, error = validate_date(data.get("next_due", ""), "Next due date")
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    category = normalize_category(data.get("category"))
    is_valid, error = validate_category(category)
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    notes = normalize_notes(data.get("notes"))
    is_valid, error = validate_notes(notes)
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    try:
        reminder_days = serialize_reminder_days(data.get("reminder_days"))
    except ValueError:
        return jsonify({"success": False, "error": INVALID_REMINDER_DAYS_ERROR}), 400

    new_bill = Bill(
        database_id=target_db.id,
        name=data["name"],
        amount=data.get("amount"),
        is_variable=data.get("varies", False),
        frequency=data.get("frequency", "monthly"),
        frequency_type=data.get("frequency_type", "simple"),
        frequency_config=data.get("frequency_config", "{}"),
        due_date=data["next_due"],
        auto_pay=data.get("auto_payment", False),
        icon=data.get("icon", "payment"),
        type=data.get("type", "expense"),
        account=data.get("account"),
        category=category,
        notes=notes,
        reminder_enabled=data.get("reminder_enabled", True),
        reminder_days=reminder_days,
        archived=False,
    )
    db.session.add(new_bill)
    db.session.flush()

    response_payload = {
        "success": True,
        "data": {
            "id": new_bill.id,
            "message": "Bill created",
            "last_updated": _isoformat_utc(new_bill.last_updated),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload, 201)
    if replay:
        return replay

    return jsonify(response_payload), 201


@api_v2_bp.route("/bills/<int:bill_id>", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_bill(bill_id):
    """Get a single bill by ID (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    bill = db.get_or_404(Bill, bill_id)

    # Check access: either owns the bill's database OR has an accepted share
    has_access = check_bill_access(bill) is True
    share = None
    if not has_access:
        share = BillShare.query.filter_by(
            bill_id=bill_id, shared_with_user_id=g.jwt_user_id, status="accepted"
        ).first()
        has_access = share is not None

    if not has_access:
        return jsonify({"success": False, "error": "Access denied"}), 403

    database = db.session.get(Database, bill.database_id)

    b_dict = {
        "id": bill.id,
        "name": bill.name,
        "amount": bill.amount,
        "varies": bill.is_variable,
        "frequency": bill.frequency,
        "frequency_type": bill.frequency_type,
        "frequency_config": bill.frequency_config,
        "next_due": bill.due_date,
        "auto_payment": bill.auto_pay,
        "icon": bill.icon,
        "type": bill.type,
        "account": bill.account,
        "category": bill.category,
        "notes": bill.notes,
        "reminder_enabled": bill.reminder_enabled,
        "reminder_days": parse_reminder_days(bill.reminder_days),
        "archived": bill.archived,
        "last_updated": _isoformat_utc(bill.last_updated),
        "database_id": bill.database_id,
        "database_name": database.display_name if database else "Unknown",
    }

    if share:
        my_portion = None
        if share.split_type and bill.amount is not None:
            my_portion = share.calculate_portion(_current_user_currency())
        owner = db.session.get(User, share.owner_user_id)
        b_dict["is_shared"] = True
        b_dict["share_info"] = {
            "share_id": share.id,
            "share_updated_at": _isoformat_utc(share.updated_at),
            "owner_name": owner.username if owner else "Unknown",
            "my_portion": my_portion,
            "my_portion_paid": share.is_recipient_paid,
            "my_portion_paid_date": share.recipient_paid_date.isoformat()
            if share.recipient_paid_date
            else None,
        }
    else:
        b_dict["is_shared"] = False

    if bill.is_variable:
        avg = (
            db.session.query(func.avg(Payment.amount))
            .filter_by(bill_id=bill.id)
            .scalar()
        )
        b_dict["avg_amount"] = float(avg) if avg else 0

    return jsonify({"success": True, "data": b_dict})


@api_v2_bp.route("/bills/<int:bill_id>", methods=["PUT"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_update_bill(bill_id):
    """Update a bill (JWT version). Supports moving bills between databases."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    operation = f"bills.update:{bill_id}"
    replay = _replay_client_mutation_before_resource(data, operation)
    if replay:
        return replay

    bill = _get_bill_for_mutation(bill_id)

    # An identical request may have completed while this request waited for the
    # bill row lock. Check again before the move's new database state can reject
    # the original source-database header.
    replay = _replay_client_mutation_before_resource(data, operation)
    if replay:
        return replay

    user = db.session.get(User, g.jwt_user_id)

    # Validate user has access to the bill's current database
    current_bill_db = db.session.get(Database, bill.database_id)
    if current_bill_db not in user.accessible_databases:
        return jsonify({"success": False, "error": "Access denied"}), 403

    # For non-_all_ mode, also verify X-Database header matches bill's database
    if g.jwt_db_name != "_all_":
        target_db = Database.query.filter_by(name=g.jwt_db_name).first()
        if not target_db or bill.database_id != target_db.id:
            return jsonify({"success": False, "error": "Access denied"}), 403

    destination_db = None
    if "database_id" in data:
        destination_db = db.session.get(Database, data["database_id"])
        if not destination_db:
            return jsonify(
                {"success": False, "error": "Target database not found"}
            ), 404
        if destination_db not in user.accessible_databases:
            return jsonify(
                {"success": False, "error": "Access denied to target database"}
            ), 403

    mutation, mutation_response = _prepare_client_mutation(
        data,
        bill.database_id,
        operation,
    )
    if mutation_response:
        return mutation_response

    conflict = _optimistic_conflict(
        data,
        "bill",
        bill.id,
        bill.last_updated,
        _bill_conflict_data(bill),
    )
    if conflict:
        return conflict

    if "amount" in data or "varies" in data:
        is_valid, error = validate_amount(
            data.get("amount", bill.amount),
            allow_none=bool(data.get("varies", bill.is_variable)),
            currency=_current_user_currency(),
        )
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400

    # Handle moving bill to a different database
    if destination_db:
        bill.database_id = destination_db.id

    if "name" in data:
        bill.name = data["name"]
    if "amount" in data:
        bill.amount = data["amount"]
    if "varies" in data:
        bill.is_variable = data["varies"]
    if "frequency" in data:
        bill.frequency = data["frequency"]
    if "frequency_type" in data:
        bill.frequency_type = data["frequency_type"]
    if "frequency_config" in data:
        bill.frequency_config = data["frequency_config"]
    if "next_due" in data:
        bill.due_date = data["next_due"]
    if "auto_payment" in data:
        bill.auto_pay = data["auto_payment"]
    if "icon" in data:
        bill.icon = data["icon"]
    if "type" in data:
        bill.type = data["type"]
    if "account" in data:
        bill.account = data["account"]
    if "category" in data:
        category = normalize_category(data["category"])
        is_valid, error = validate_category(category)
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400
        bill.category = category
    if "notes" in data:
        notes = normalize_notes(data["notes"])
        is_valid, error = validate_notes(notes)
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400
        bill.notes = notes
    if "reminder_enabled" in data:
        bill.reminder_enabled = bool(data["reminder_enabled"])
    if "reminder_days" in data:
        try:
            bill.reminder_days = serialize_reminder_days(data["reminder_days"])
        except ValueError:
            return jsonify({"success": False, "error": INVALID_REMINDER_DAYS_ERROR}), 400

    db.session.flush()
    response_payload = {
        "success": True,
        "data": {
            "id": bill.id,
            "message": "Bill updated",
            "last_updated": _isoformat_utc(bill.last_updated),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/bills/<int:bill_id>", methods=["DELETE"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_archive_bill(bill_id):
    """Archive a bill (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    bill = _get_bill_for_mutation(bill_id)

    access = check_bill_access(bill)
    if access is not True:
        return access

    data = request.get_json(silent=True) or {}
    mutation, mutation_response = _prepare_client_mutation(
        data, bill.database_id, f"bills.archive:{bill_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "bill",
        bill.id,
        bill.last_updated,
        _bill_conflict_data(bill),
    )
    if conflict:
        return conflict

    bill.archived = True
    db.session.flush()
    response_payload = {
        "success": True,
        "data": {
            "id": bill.id,
            "message": "Bill archived",
            "last_updated": _isoformat_utc(bill.last_updated),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/bills/<int:bill_id>/unarchive", methods=["POST"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_unarchive_bill(bill_id):
    """Unarchive a bill (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    bill = _get_bill_for_mutation(bill_id)

    access = check_bill_access(bill)
    if access is not True:
        return access

    data = request.get_json(silent=True) or {}
    mutation, mutation_response = _prepare_client_mutation(
        data, bill.database_id, f"bills.unarchive:{bill_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "bill",
        bill.id,
        bill.last_updated,
        _bill_conflict_data(bill),
    )
    if conflict:
        return conflict

    bill.archived = False
    db.session.flush()
    response_payload = {
        "success": True,
        "data": {
            "id": bill.id,
            "message": "Bill unarchived",
            "last_updated": _isoformat_utc(bill.last_updated),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/bills/<int:bill_id>/permanent", methods=["DELETE"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_delete_bill_permanent(bill_id):
    """Permanently delete a bill (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    data = request.get_json(silent=True) or {}
    replay = _replay_client_mutation_before_resource(
        data, f"bills.delete:{bill_id}"
    )
    if replay:
        return replay

    bill = _get_bill_for_mutation(bill_id, required=False)
    if not bill:
        replay = _replay_client_mutation_before_resource(
            data, f"bills.delete:{bill_id}"
        )
        if replay:
            return replay
        return _error_response("not_found", "Bill not found", 404)

    access = check_bill_access(bill)
    if access is not True:
        return access

    mutation, mutation_response = _prepare_client_mutation(
        data, bill.database_id, f"bills.delete:{bill_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "bill",
        bill.id,
        bill.last_updated,
        _bill_conflict_data(bill),
    )
    if conflict:
        return conflict

    # share_audit_log.bill_id has no ON DELETE clause, so a bill that was
    # ever shared (i.e. has audit history) would otherwise fail this delete
    # with a foreign key violation. BillShare rows cascade via the Bill.shares
    # relationship, but the audit log doesn't, so it needs explicit cleanup.
    ShareAuditLog.query.filter_by(bill_id=bill.id).delete(synchronize_session=False)

    db.session.delete(bill)
    response_payload = {
        "success": True,
        "data": {"id": bill_id, "message": "Bill permanently deleted"},
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/bills/<int:bill_id>/pay", methods=["POST"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_pay_bill(bill_id):
    """Record a payment for a bill (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    bill = _get_bill_for_mutation(bill_id)
    user = db.session.get(User, g.jwt_user_id)

    access = check_bill_access(bill)
    if access is not True:
        return access

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    mutation, mutation_response = _prepare_client_mutation(
        data, bill.database_id, f"bills.pay:{bill_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "bill",
        bill.id,
        bill.last_updated,
        _bill_conflict_data(bill),
    )
    if conflict:
        return conflict

    payment_amount = data.get("amount", bill.amount)
    is_valid, error = validate_amount(
        payment_amount, allow_zero=True, currency=_current_user_currency()
    )
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    payment = Payment(
        bill_id=bill.id,
        amount=payment_amount,
        payment_date=data.get("payment_date", datetime.date.today().isoformat()),
        notes=data.get("notes"),
    )
    db.session.add(payment)

    if bill.frequency == "once":
        bill.archived = True
    elif data.get("advance_due", True):
        freq_config = json.loads(bill.frequency_config) if bill.frequency_config else {}
        next_due = calculate_next_due_date(
            bill.due_date, bill.frequency, bill.frequency_type, freq_config
        )
        bill.due_date = next_due.isoformat()
        bill.archived = False

    db.session.flush()
    response_payload = {
        "success": True,
        "data": {
            "id": payment.id,
            "message": "Payment recorded",
            "updated_at": _isoformat_utc(payment.updated_at),
            "bill_last_updated": _isoformat_utc(bill.last_updated),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/bills/<int:bill_id>/payments", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_bill_payments(bill_id):
    """Get payment history for a bill (JWT version), including for shared bills."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    bill = db.get_or_404(Bill, bill_id)

    # Check access: either owns the bill OR has an accepted share
    has_access = check_bill_access(bill) is True
    if not has_access:
        # Check if user has an accepted share for this bill
        share = BillShare.query.filter_by(
            bill_id=bill_id, shared_with_user_id=g.jwt_user_id, status="accepted"
        ).first()
        has_access = share is not None

    if not has_access:
        return jsonify({"success": False, "error": "Access denied"}), 403

    payments = (
        Payment.query.filter_by(bill_id=bill_id)
        .order_by(desc(Payment.payment_date))
        .all()
    )
    result = [
        {
            "id": p.id,
            "amount": p.amount,
            "payment_date": p.payment_date,
            "notes": p.notes,
            "is_share_payment": p.share_id is not None,
            "updated_at": _isoformat_utc(p.updated_at),
        }
        for p in payments
    ]

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/bills/<int:bill_id>/payments/monthly", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_bill_monthly_payments(bill_id):
    """Get up to 12 monthly payment totals for one bill."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    bill = db.get_or_404(Bill, bill_id)

    # Keep the same ownership and shared-bill authorization semantics as the
    # bill payment-history endpoint above.
    has_access = check_bill_access(bill) is True
    if not has_access:
        share = BillShare.query.filter_by(
            bill_id=bill_id, shared_with_user_id=g.jwt_user_id, status="accepted"
        ).first()
        has_access = share is not None

    if not has_access:
        return jsonify({"success": False, "error": "Access denied"}), 403

    results = (
        db.session.query(
            func.to_char(
                func.to_date(Payment.payment_date, "YYYY-MM-DD"), "YYYY-MM"
            ).label("month"),
            func.sum(Payment.amount),
            func.count(Payment.id),
        )
        .filter(Payment.bill_id == bill_id)
        .group_by("month")
        .order_by(desc("month"))
        .limit(12)
        .all()
    )

    return jsonify(
        {
            "success": True,
            "data": [
                {"month": row[0], "total": float(row[1]), "count": row[2]}
                for row in results
            ],
        }
    )


@api_v2_bp.route("/payments", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_all_payments():
    """Get all payments across all bills (JWT version), including shared bill payments."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    # Handle "all databases" mode
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result  # Error response
    accessible_db_ids, db_name_lookup = result

    # Get payments for bills owned by user in accessible database(s)
    owned_payments = (
        db.session.query(Payment)
        .join(Bill)
        .filter(Bill.database_id.in_(accessible_db_ids))
        .all()
    )

    # Get payments for shared bills where current user is the share recipient
    shared_payments = (
        db.session.query(Payment)
        .join(BillShare, Payment.share_id == BillShare.id)
        .filter(
            BillShare.shared_with_user_id == g.jwt_user_id,
            BillShare.status == "accepted",
        )
        .all()
    )

    # Build result with proper categorization
    result = []
    seen_ids = set()

    # Process owned payments
    for p in owned_payments:
        if p.id in seen_ids:
            continue
        seen_ids.add(p.id)

        # Check if this is a payment received from a sharee (share_id not null on owner's bill)
        is_received_from_sharee = p.share_id is not None

        # For owner: received share payments are income (deposit), own payments follow bill type
        if is_received_from_sharee:
            # Payment from sharee - show as deposit/income for the owner
            effective_type = "deposit"
        else:
            # Owner's own payment - use bill type (treat 'bill' as 'expense')
            effective_type = "deposit" if p.bill.type == "deposit" else "expense"

        result.append(
            {
                "id": p.id,
                "amount": p.amount,
                "payment_date": p.payment_date,
                "notes": p.notes,
                "bill_id": p.bill_id,
                "bill_name": p.bill.name,
                "bill_icon": p.bill.icon,
                "bill_type": effective_type,  # Use effective type for proper categorization
                "original_bill_type": p.bill.type,  # Keep original for reference
                "category": p.bill.category,
                "is_share_payment": is_received_from_sharee,
                "is_received_payment": is_received_from_sharee,  # True = money received from sharee
                "database_id": p.bill.database_id,
                "database_name": db_name_lookup.get(p.bill.database_id, "Unknown"),
                "updated_at": _isoformat_utc(p.updated_at),
            }
        )

    # Process sharee's own share payments (their outgoing expenses)
    for p in shared_payments:
        if p.id in seen_ids:
            continue
        seen_ids.add(p.id)

        # For sharee: their share payments are expenses (money they paid out)
        effective_type = "deposit" if p.bill.type == "deposit" else "expense"

        # Get database name for shared bill (may not be in user's accessible databases)
        shared_bill_db = db.session.get(Database, p.bill.database_id)
        shared_db_name = shared_bill_db.display_name if shared_bill_db else "Unknown"

        result.append(
            {
                "id": p.id,
                "amount": p.amount,
                "payment_date": p.payment_date,
                "notes": p.notes,
                "bill_id": p.bill_id,
                "bill_name": p.bill.name,
                "bill_icon": p.bill.icon,
                "bill_type": effective_type,
                "original_bill_type": p.bill.type,
                "category": p.bill.category,
                "is_share_payment": True,
                "is_received_payment": False,  # False = money paid out by sharee
                "database_id": p.bill.database_id,
                "database_name": shared_db_name,
                "updated_at": _isoformat_utc(p.updated_at),
            }
        )

    # Sort by payment date descending
    result.sort(key=lambda x: x["payment_date"], reverse=True)

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/payments/<int:payment_id>", methods=["PUT"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_update_payment(payment_id):
    """Update a payment (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    payment = _get_payment_for_mutation(payment_id)

    # Check access permissions
    if payment.share_id:
        # This is a share payment - only the sharee who made it can edit
        share = db.session.get(BillShare, payment.share_id)
        if (
            not share
            or share.shared_with_user_id != g.jwt_user_id
            or share.status != "accepted"
            or share.is_expired
        ):
            return jsonify(
                {"success": False, "error": "Cannot edit payments made by others"}
            ), 403
    else:
        # Regular payment - must own the bill's database
        access = check_bill_access(payment.bill)
        if access is not True:
            return access

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    mutation, mutation_response = _prepare_client_mutation(
        data, payment.bill.database_id, f"payments.update:{payment_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "payment",
        payment.id,
        payment.updated_at,
        _payment_conflict_data(payment),
    )
    if conflict:
        return conflict

    if "amount" in data:
        is_valid, error = validate_amount(
            data["amount"], allow_zero=True, currency=_current_user_currency()
        )
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400
        payment.amount = data["amount"]
    if "payment_date" in data:
        payment.payment_date = data["payment_date"]
    if "notes" in data:
        payment.notes = data["notes"]

    db.session.flush()
    response_payload = {
        "success": True,
        "data": {
            "id": payment.id,
            "message": "Payment updated",
            "updated_at": _isoformat_utc(payment.updated_at),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/payments/<int:payment_id>", methods=["DELETE"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_delete_payment(payment_id):
    """Delete a payment (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    data = request.get_json(silent=True) or {}
    replay = _replay_client_mutation_before_resource(
        data, f"payments.delete:{payment_id}"
    )
    if replay:
        return replay

    payment = _get_payment_for_mutation(payment_id, required=False)
    if not payment:
        replay = _replay_client_mutation_before_resource(
            data, f"payments.delete:{payment_id}"
        )
        if replay:
            return replay
        return _error_response("not_found", "Payment not found", 404)

    # Check access permissions
    if payment.share_id:
        # This is a share payment - only the sharee who made it can delete
        share = db.session.get(BillShare, payment.share_id)
        if (
            not share
            or share.shared_with_user_id != g.jwt_user_id
            or share.status != "accepted"
            or share.is_expired
        ):
            return jsonify(
                {"success": False, "error": "Cannot delete payments made by others"}
            ), 403
    else:
        # Regular payment - must own the bill's database
        access = check_bill_access(payment.bill)
        if access is not True:
            return access

    mutation, mutation_response = _prepare_client_mutation(
        data, payment.bill.database_id, f"payments.delete:{payment_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "payment",
        payment.id,
        payment.updated_at,
        _payment_conflict_data(payment),
    )
    if conflict:
        return conflict

    if payment.share_id:
        # Also clear the recipient_paid_date on the share since we're deleting the payment.
        share.recipient_paid_date = None
    db.session.delete(payment)
    response_payload = {
        "success": True,
        "data": {"id": payment_id, "message": "Payment deleted"},
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


# =============================================================================
# BILL SHARING ENDPOINTS (api_v2)
# =============================================================================


@api_v2_bp.route("/bills/<int:bill_id>/share", methods=["POST"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_share_bill(bill_id):
    """
    Share a bill with another user.

    Self-hosted mode: Share by username (instant, no invite required)
    SaaS mode: Share by email (sends invitation email)
    """
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    # Validate bill ownership
    bill = _get_bill_for_mutation(bill_id)

    access = check_bill_access(bill)
    if access is not True:
        return access

    database = db.session.get(Database, bill.database_id)
    if is_saas() and (not database or database.owner_id != g.jwt_user_id):
        return jsonify({"success": False, "error": "Only the bill owner may share it"}), 403

    mutation, mutation_response = _prepare_client_mutation(
        data, bill.database_id, f"shares.create:{bill_id}"
    )
    if mutation_response:
        return mutation_response

    # Get share parameters
    identifier = data.get("identifier", "").strip().lower()  # username or email
    split_type = data.get("split_type")  # None, 'percentage', 'fixed', 'equal'
    split_value = data.get("split_value")

    if not identifier:
        return jsonify(
            {"success": False, "error": "identifier (username or email) is required"}
        ), 400

    # Validate split configuration
    if split_type:
        if split_type not in ("percentage", "fixed", "equal"):
            return jsonify({"success": False, "error": "Invalid split type"}), 400
        if split_type in ("percentage", "fixed") and split_value is None:
            return jsonify(
                {
                    "success": False,
                    "error": f"Split value required for {split_type} split",
                }
            ), 400
        if split_type == "percentage":
            percentage, error = validate_percentage(split_value)
            if percentage is None:
                return jsonify({"success": False, "error": error}), 400
            split_value = percentage
        if split_type == "fixed":
            is_valid, error = validate_amount(
                split_value, allow_zero=True, currency=_current_user_currency()
            )
            if not is_valid:
                return jsonify({"success": False, "error": error}), 400

    # Check for existing active share
    existing = (
        BillShare.query.filter_by(bill_id=bill_id, shared_with_identifier=identifier)
        .filter(BillShare.status.in_(["pending", "accepted"]))
        .first()
    )

    if existing:
        return jsonify(
            {"success": False, "error": "Bill already shared with this user"}
        ), 400

    # Determine identifier type and handle accordingly
    if "@" in identifier:
        # Email-based sharing (works in both SaaS and self-hosted modes)
        identifier_type = "email"
        invite_token = None
        expires_at = (
            datetime.datetime.now(datetime.timezone.utc) + timedelta(days=7)
            if is_saas()
            else None
        )

        # Case-insensitive email lookup
        from sqlalchemy import func

        target_user = User.query.filter(func.lower(User.email) == identifier).first()
        shared_with_user_id = target_user.id if target_user else None
        status = "pending"  # Email shares require acceptance
        accepted_at = None
    else:
        # Username-based sharing (requires acceptance)
        identifier_type = "username"
        target_user = User.query.filter_by(username=identifier).first()

        if not target_user:
            return jsonify({"success": False, "error": "User not found"}), 404

        if target_user.id == g.jwt_user_id:
            return jsonify(
                {"success": False, "error": "Cannot share with yourself"}
            ), 400

        shared_with_user_id = target_user.id
        invite_token = None
        expires_at = None
        status = "pending"  # Username shares also require acceptance
        accepted_at = None

    # Create the share
    share = BillShare(
        bill_id=bill_id,
        owner_user_id=database.owner_id if is_saas() else g.jwt_user_id,
        shared_with_user_id=shared_with_user_id,
        shared_with_identifier=identifier,
        identifier_type=identifier_type,
        status=status,
        split_type=split_type,
        split_value=split_value,
        accepted_at=accepted_at,
        expires_at=expires_at,
    )
    if identifier_type == "email" and is_saas():
        invite_token = share.set_invite_token()

    try:
        db.session.add(share)
        db.session.flush()

        ShareAuditLog.log_action(
            action="created",
            bill_id=bill_id,
            actor_user_id=g.jwt_user_id,
            share_id=share.id,
            affected_user_id=shared_with_user_id,
            metadata={
                "identifier_type": identifier_type,
                "split_type": split_type,
                "split_value": split_value,
            },
            ip_address=request.remote_addr,
            user_agent=request.headers.get("User-Agent"),
            commit=False,
        )

        response_payload = {
            "success": True,
            "data": {
                "id": share.id,
                "shared_with_identifier": share.shared_with_identifier,
                "identifier_type": share.identifier_type,
                "status": share.status,
                "split_type": share.split_type,
                "split_value": float(share.split_value)
                if share.split_value is not None
                else None,
                "created_at": _isoformat_utc(share.created_at),
                "accepted_at": _isoformat_utc(share.accepted_at),
                "updated_at": _isoformat_utc(share.updated_at),
                "message": "Share created"
                if status == "accepted"
                else "Invitation sent",
            },
        }
        replay = _commit_with_client_mutation(mutation, response_payload, 201)
        if replay:
            return replay
    except Exception as e:
        db.session.rollback()
        logger.error(f"Failed to create bill share: {e}")
        return jsonify({"success": False, "error": "Failed to create share"}), 500

    # Send email invitation if SaaS and pending
    if is_saas() and status == "pending" and EMAIL_ENABLED:
        try:
            from services.email import send_bill_share_email

            current_user = db.session.get(User, g.jwt_user_id)
            send_bill_share_email(
                identifier, invite_token, bill.name, current_user.username
            )
        except Exception as e:
            logger.warning(f"Failed to send share invitation email: {e}")

    return jsonify(response_payload), 201


@api_v2_bp.route("/bills/<int:bill_id>/shares", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_bill_shares(bill_id):
    """Get all shares for a bill (owner view)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    bill = db.get_or_404(Bill, bill_id)

    access = check_bill_access(bill)
    if access is not True:
        return access

    # In SaaS mode, only the database owner can view shares. owner_id is
    # never set in self-hosted mode, so this check only applies to SaaS -
    # otherwise it rejected every request unconditionally (owner_id is
    # always None there, so `None != current_user_id` was always true).
    database = db.session.get(Database, bill.database_id)
    if is_saas() and (not database or database.owner_id != g.jwt_user_id):
        return jsonify({"success": False, "error": "Access denied"}), 403

    shares = BillShare.query.filter_by(bill_id=bill_id).all()

    result = [
        {
            "id": s.id,
            "shared_with": s.shared_with_identifier,
            "identifier_type": s.identifier_type,
            "status": s.status,
            "split_type": s.split_type,
            "split_value": s.split_value,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "accepted_at": s.accepted_at.isoformat() if s.accepted_at else None,
            "updated_at": _isoformat_utc(s.updated_at),
            "recipient_paid_date": s.recipient_paid_date.isoformat()
            if s.recipient_paid_date
            else None,
        }
        for s in shares
    ]

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/shares/<int:share_id>", methods=["DELETE"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_revoke_share(share_id):
    """Revoke a bill share (owner only)."""
    data = request.get_json(silent=True) or {}
    share = _get_share_for_mutation(share_id)

    database = db.session.get(Database, share.bill.database_id)
    can_revoke = (
        database is not None and database.owner_id == g.jwt_user_id
        if is_saas()
        else share.owner_user_id == g.jwt_user_id
    )
    if not can_revoke:
        return jsonify({"success": False, "error": "Access denied"}), 403

    mutation, mutation_response = _prepare_client_mutation(
        data, share.bill.database_id, f"shares.revoke:{share_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "share",
        share.id,
        share.updated_at,
        _share_conflict_data(share),
    )
    if conflict:
        return conflict

    share.status = "revoked"
    db.session.flush()

    response_payload = {
        "success": True,
        "data": {
            "id": share.id,
            "message": "Share revoked",
            "updated_at": _isoformat_utc(share.updated_at),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/settlements", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_settlements():
    """Get shared-bill settlement balances for the current user."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    from sqlalchemy.orm import joinedload

    resolved = resolve_accessible_db_ids()
    if not isinstance(resolved[0], list):
        return resolved
    accessible_db_ids, db_name_lookup = resolved

    owned_shares = (
        BillShare.query.join(Bill)
        .filter(
            BillShare.owner_user_id == g.jwt_user_id,
            BillShare.status == "accepted",
            Bill.database_id.in_(accessible_db_ids),
            Bill.archived == False,
        )
        .options(
            joinedload(BillShare.bill),
            joinedload(BillShare.owner),
            joinedload(BillShare.shared_with),
        )
        .all()
    )

    received_shares = (
        BillShare.query.join(Bill)
        .filter(
            BillShare.shared_with_user_id == g.jwt_user_id,
            BillShare.status == "accepted",
            Bill.archived == False,
        )
        .options(
            joinedload(BillShare.bill),
            joinedload(BillShare.owner),
            joinedload(BillShare.shared_with),
        )
        .all()
    )

    owed_to_me = []
    i_owe = []
    settled = []
    people = {}

    def track_person(item):
        name = item["counterparty_name"] or "Unknown"
        if name not in people:
            people[name] = {
                "counterparty_name": name,
                "owed_to_me": 0.0,
                "i_owe": 0.0,
                "net": 0.0,
                "open_count": 0,
            }
        if item["paid"]:
            return
        people[name][item["direction"]] += item["amount"]
        people[name]["net"] = people[name]["owed_to_me"] - people[name]["i_owe"]
        people[name]["open_count"] += 1

    for share in owned_shares:
        item = serialize_settlement_share(
            share, "owed_to_me", _current_user_currency(), db_name_lookup
        )
        if item["paid"]:
            settled.append(item)
        else:
            owed_to_me.append(item)
        track_person(item)

    for share in received_shares:
        shared_bill_db = db.session.get(Database, share.bill.database_id)
        received_db_lookup = {
            share.bill.database_id: shared_bill_db.display_name
            if shared_bill_db
            else "Unknown"
        }
        item = serialize_settlement_share(
            share, "i_owe", _current_user_currency(), received_db_lookup
        )
        if item["paid"]:
            settled.append(item)
        else:
            i_owe.append(item)
        track_person(item)

    def open_sort_key(item):
        due = parse_bill_due_date(item["due_date"])
        return (due or datetime.date.max, item["counterparty_name"], item["bill_name"])

    owed_to_me.sort(key=open_sort_key)
    i_owe.sort(key=open_sort_key)
    settled.sort(key=lambda item: item["paid_date"] or "", reverse=True)

    total_owed_to_me = currency_amount_value(
        sum(item["amount"] for item in owed_to_me), _current_user_currency()
    )
    total_i_owe = currency_amount_value(
        sum(item["amount"] for item in i_owe), _current_user_currency()
    )
    overdue_owed_to_me = sum(1 for item in owed_to_me if item["due_status"] == "overdue")
    overdue_i_owe = sum(1 for item in i_owe if item["due_status"] == "overdue")

    people_summary = sorted(
        people.values(),
        key=lambda item: (abs(item["net"]), item["counterparty_name"]),
        reverse=True,
    )

    return jsonify(
        {
            "success": True,
            "data": {
                "summary": {
                    "owed_to_me": total_owed_to_me,
                    "i_owe": total_i_owe,
                    "net_balance": currency_amount_value(
                        total_owed_to_me - total_i_owe, _current_user_currency()
                    ),
                    "open_count": len(owed_to_me) + len(i_owe),
                    "settled_count": len(settled),
                    "overdue_owed_to_me": overdue_owed_to_me,
                    "overdue_i_owe": overdue_i_owe,
                },
                "owed_to_me": owed_to_me,
                "i_owe": i_owe,
                "settled": settled[:25],
                "people": people_summary,
            },
        }
    )


@api_v2_bp.route("/shared-bills", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_shared_bills():
    """Get bills shared with the current user."""
    # Find shares where current user is the recipient
    shares = BillShare.query.filter_by(
        shared_with_user_id=g.jwt_user_id, status="accepted"
    ).all()

    result = []
    for share in shares:
        bill = share.bill
        # Get latest payment for this bill
        latest_payment = (
            Payment.query.filter_by(bill_id=bill.id)
            .order_by(desc(Payment.payment_date))
            .first()
        )

        result.append(
            {
                "share_id": share.id,
                "bill": {
                    "id": bill.id,
                    "name": bill.name,
                    "amount": bill.amount,
                    "next_due": bill.due_date,
                    "icon": bill.icon,
                    "type": bill.type,
                    "frequency": bill.frequency,
                    "is_variable": bill.is_variable,
                    "auto_pay": bill.auto_pay,
                },
                "owner": share.owner.username,
                "owner_id": share.owner_user_id,
                "split_type": share.split_type,
                "split_value": share.split_value,
                "my_portion": share.calculate_portion(_current_user_currency()),
                "last_payment": {
                    "id": latest_payment.id,
                    "amount": latest_payment.amount,
                    "date": latest_payment.payment_date,
                    "notes": latest_payment.notes,
                }
                if latest_payment
                else None,
                "created_at": share.created_at.isoformat()
                if share.created_at
                else None,
                "updated_at": _isoformat_utc(share.updated_at),
            }
        )

    return jsonify({"success": True, "data": result})


def _share_recipient_filter(user):
    bound = BillShare.shared_with_user_id == user.id
    if user.email and user.email_verified_at:
        return db.or_(bound, db.and_(
            BillShare.shared_with_user_id.is_(None),
            BillShare.identifier_type == "email",
            db.func.lower(BillShare.shared_with_identifier) == user.email.strip().lower(),
        ))
    return bound


def _is_share_recipient(share, user):
    if share.shared_with_user_id is not None:
        return share.shared_with_user_id == user.id
    return bool(user.email_verified_at and user.email and share.identifier_type == "email"
                and share.shared_with_identifier
                and user.email.strip().lower() == share.shared_with_identifier.strip().lower())


@api_v2_bp.route("/shared-bills/pending", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_pending_shares():
    """Get pending share invitations for the current user."""
    current_user = db.session.get(User, g.jwt_user_id)
    if not current_user:
        return jsonify({"success": True, "data": []})

    # Optimize: Filter out expired shares at database level instead of in Python loop
    from sqlalchemy import or_

    shares = (
        BillShare.query.filter(
            _share_recipient_filter(current_user),
            BillShare.status == "pending",
        )
        .filter(
            or_(
                BillShare.expires_at.is_(None),
                BillShare.expires_at > datetime.datetime.now(datetime.timezone.utc),
            )
        )
        .all()
    )

    result = []
    for share in shares:
        bill = share.bill
        result.append(
            {
                "share_id": share.id,
                "bill_name": bill.name,
                "bill_amount": bill.amount,
                "owner": share.owner.username,
                "split_type": share.split_type,
                "split_value": share.split_value,
                "my_portion": share.calculate_portion(_current_user_currency()),
                "expires_at": share.expires_at.isoformat()
                if share.expires_at
                else None,
                "updated_at": _isoformat_utc(share.updated_at),
            }
        )

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/shares/<int:share_id>/accept", methods=["POST"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_accept_share(share_id):
    """Accept a pending share invitation."""
    data = request.get_json(silent=True) or {}
    share = _get_share_for_mutation(share_id)

    if not _is_share_recipient(share, db.session.get(User, g.jwt_user_id)):
        return jsonify({"success": False, "error": "Access denied; use the invitation link"}), 403

    mutation, mutation_response = _prepare_client_mutation(
        data, share.bill.database_id, f"shares.accept:{share_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "share",
        share.id,
        share.updated_at,
        _share_conflict_data(share),
    )
    if conflict:
        return conflict

    if share.status != "pending":
        return jsonify(
            {"success": False, "error": f"Share is already {share.status}"}
        ), 400

    if share.is_expired:
        return jsonify({"success": False, "error": "Share invitation has expired"}), 400

    # Accept the share
    share.status = "accepted"
    share.shared_with_user_id = g.jwt_user_id
    share.accepted_at = datetime.datetime.now(datetime.timezone.utc)
    db.session.flush()

    ShareAuditLog.log_action(
        action="accepted",
        bill_id=share.bill_id,
        actor_user_id=g.jwt_user_id,
        share_id=share.id,
        affected_user_id=share.owner_user_id,
        ip_address=request.remote_addr,
        user_agent=request.headers.get("User-Agent"),
        commit=False,
    )

    response_payload = {
        "success": True,
        "data": {
            "id": share.id,
            "message": "Share accepted",
            "updated_at": _isoformat_utc(share.updated_at),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/shares/<int:share_id>/decline", methods=["POST"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_decline_share(share_id):
    """Decline a pending share invitation."""
    data = request.get_json(silent=True) or {}
    share = _get_share_for_mutation(share_id)

    if not _is_share_recipient(share, db.session.get(User, g.jwt_user_id)):
        return jsonify({"success": False, "error": "Access denied"}), 403

    mutation, mutation_response = _prepare_client_mutation(
        data, share.bill.database_id, f"shares.decline:{share_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "share",
        share.id,
        share.updated_at,
        _share_conflict_data(share),
    )
    if conflict:
        return conflict

    if share.status != "pending":
        return jsonify(
            {"success": False, "error": f"Share is already {share.status}"}
        ), 400

    share.status = "declined"
    db.session.flush()

    ShareAuditLog.log_action(
        action="declined",
        bill_id=share.bill_id,
        actor_user_id=g.jwt_user_id,
        share_id=share.id,
        affected_user_id=share.owner_user_id,
        ip_address=request.remote_addr,
        user_agent=request.headers.get("User-Agent"),
        commit=False,
    )

    response_payload = {
        "success": True,
        "data": {
            "id": share.id,
            "message": "Share declined",
            "updated_at": _isoformat_utc(share.updated_at),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/share-info", methods=["GET"])
@limiter.limit("20 per minute")
def jwt_get_share_info():
    """Get share invitation info by token (public endpoint for SaaS)."""
    token = request.args.get("token")
    if not token:
        return jsonify({"success": False, "error": "Token required"}), 400

    share = BillShare.find_by_invite_token(token)
    if not share:
        return jsonify({"success": False, "error": "Invalid invitation"}), 404
    if not share.verify_invite_token(token):
        return jsonify({"success": False, "error": "Invalid invitation"}), 404

    if share.status != "pending":
        return jsonify(
            {"success": False, "error": f"Invitation already {share.status}"}
        ), 400

    if share.is_expired:
        return jsonify({"success": False, "error": "Invitation has expired"}), 400

    return jsonify(
        {
            "success": True,
            "data": {
                "bill_name": share.bill.name,
                "bill_amount": share.bill.amount,
                # ``owner`` is retained for clients released against the
                # original v2 response. Web and mobile clients use the more
                # explicit owner_username/shared_with_email names.
                "owner": share.owner.username,
                "owner_username": share.owner.username,
                "shared_with_email": share.shared_with_identifier,
                "split_type": share.split_type,
                "split_value": share.split_value,
                # This endpoint is intentionally public, so use the bill
                # owner's persisted preference for currency precision.
                "my_portion": share.calculate_portion(
                    share.owner.currency or DEFAULT_USER_CURRENCY
                ),
                "expires_at": share.expires_at.isoformat()
                if share.expires_at
                else None,
                "updated_at": _isoformat_utc(share.updated_at),
            },
        }
    )


@api_v2_bp.route("/share/accept-by-token", methods=["POST"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_accept_share_by_token():
    """Accept a share invitation by token (for email-based invites)."""
    data = request.get_json(force=True, silent=True)
    if not data or not data.get("token"):
        return jsonify({"success": False, "error": "Token required"}), 400

    share = BillShare.find_by_invite_token(data["token"])
    if not share:
        return jsonify({"success": False, "error": "Invalid invitation"}), 404
    if not share.verify_invite_token(data["token"]):
        return jsonify({"success": False, "error": "Invalid invitation"}), 404
    share = _get_share_for_mutation(share.id)

    # Verify the current user matches the invitation
    current_user = db.session.get(User, g.jwt_user_id)
    if share.shared_with_user_id is not None and share.shared_with_user_id != current_user.id:
        return jsonify({"success": False, "error": "Access denied"}), 403

    # For email-based shares, verify email match
    if share.identifier_type == "email":
        if (
            not current_user.email
            or share.shared_with_identifier.lower() != current_user.email.lower()
        ):
            return jsonify(
                {
                    "success": False,
                    "error": "This invitation was sent to a different email address",
                }
            ), 403

    # For username-based shares, verify username match
    if share.identifier_type == "username":
        if not share.shared_with_user_id or share.shared_with_user_id != g.jwt_user_id:
            return jsonify({"success": False, "error": "Access denied"}), 403

    mutation, mutation_response = _prepare_client_mutation(
        data, share.bill.database_id, f"shares.accept-token:{share.id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "share",
        share.id,
        share.updated_at,
        _share_conflict_data(share),
    )
    if conflict:
        return conflict

    if share.status != "pending":
        return jsonify(
            {"success": False, "error": f"Invitation already {share.status}"}
        ), 400

    if share.is_expired:
        return jsonify({"success": False, "error": "Invitation has expired"}), 400

    # Accept the share
    share.status = "accepted"
    share.shared_with_user_id = g.jwt_user_id
    share.accepted_at = datetime.datetime.now(datetime.timezone.utc)
    db.session.flush()

    response_payload = {
        "success": True,
        "data": {
            "message": "Share accepted",
            "share_id": share.id,
            "updated_at": _isoformat_utc(share.updated_at),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/shares/<int:share_id>", methods=["PUT"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_update_share(share_id):
    """Update share split configuration (owner only)."""
    share = _get_share_for_mutation(share_id)

    if share.owner_user_id != g.jwt_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    mutation, mutation_response = _prepare_client_mutation(
        data, share.bill.database_id, f"shares.update:{share_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "share",
        share.id,
        share.updated_at,
        _share_conflict_data(share),
    )
    if conflict:
        return conflict

    split_type = data.get("split_type", share.split_type)
    if split_type and split_type not in ("percentage", "fixed", "equal"):
        return jsonify({"success": False, "error": "Invalid split type"}), 400

    if split_type == "percentage":
        percentage, error = validate_percentage(
            data.get("split_value", share.split_value)
        )
        if percentage is None:
            return jsonify({"success": False, "error": error}), 400
        if "split_value" in data:
            share.split_value = percentage

    if "split_value" in data and split_type != "percentage":
        split_value = data["split_value"]
        if split_type == "fixed":
            is_valid, error = validate_amount(
                split_value, allow_zero=True, currency=_current_user_currency()
            )
            if not is_valid:
                return jsonify({"success": False, "error": error}), 400
        share.split_value = split_value

    if split_type == "fixed" and "split_value" not in data:
        is_valid, error = validate_amount(
            share.split_value, allow_zero=True, currency=_current_user_currency()
        )
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400

    if "split_type" in data:
        share.split_type = split_type

    db.session.flush()

    ShareAuditLog.log_action(
        action="updated",
        bill_id=share.bill_id,
        actor_user_id=g.jwt_user_id,
        share_id=share.id,
        affected_user_id=share.shared_with_user_id,
        metadata={"split_type": share.split_type, "split_value": share.split_value},
        ip_address=request.remote_addr,
        user_agent=request.headers.get("User-Agent"),
        commit=False,
    )

    response_payload = {
        "success": True,
        "data": {
            "id": share.id,
            "message": "Share updated",
            "updated_at": _isoformat_utc(share.updated_at),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/shares/<int:share_id>/leave", methods=["POST"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_leave_share(share_id):
    """Leave a shared bill (recipient only)."""
    data = request.get_json(silent=True) or {}
    share = _get_share_for_mutation(share_id)

    if share.shared_with_user_id != g.jwt_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403

    mutation, mutation_response = _prepare_client_mutation(
        data, share.bill.database_id, f"shares.leave:{share_id}"
    )
    if mutation_response:
        return mutation_response
    conflict = _optimistic_conflict(
        data,
        "share",
        share.id,
        share.updated_at,
        _share_conflict_data(share),
    )
    if conflict:
        return conflict

    if share.status != "accepted":
        return jsonify({"success": False, "error": "Share is not active"}), 400

    share.status = "revoked"
    db.session.flush()

    ShareAuditLog.log_action(
        action="revoked",
        bill_id=share.bill_id,
        actor_user_id=g.jwt_user_id,
        share_id=share.id,
        affected_user_id=share.owner_user_id,
        ip_address=request.remote_addr,
        user_agent=request.headers.get("User-Agent"),
        commit=False,
    )

    response_payload = {
        "success": True,
        "data": {
            "id": share.id,
            "message": "Left shared bill",
            "updated_at": _isoformat_utc(share.updated_at),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/shares/<int:share_id>/mark-paid", methods=["POST"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_mark_share_paid(share_id):
    """Mark recipient's portion of shared bill as paid and create payment record."""
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return _error_response("invalid_request_body", "Request body must be an object", 400)
    guarded = "expected_due_date" in data
    # NO KEY UPDATE blocks due-date edits but permits FK KEY SHARE locks from
    # existing share-first audit/payment inserts, avoiding a lock-order cycle.
    # Read columns only, then explicitly refresh any preloaded ORM state after
    # waiting for each row lock.
    identity = BillShare.query.with_entities(
        BillShare.bill_id, BillShare.shared_with_user_id
    ).filter_by(id=share_id).first_or_404()
    if identity.shared_with_user_id != g.jwt_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403
    _get_bill_for_mutation(identity.bill_id, refresh=True, no_key_update=True)
    share = _get_share_for_mutation(share_id, refresh=True)

    # Only the share recipient can mark their portion as paid
    if share.shared_with_user_id != g.jwt_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403

    mutation, mutation_response = _prepare_client_mutation(
        data, share.bill.database_id, f"settlements.toggle-paid:{share_id}"
    )
    if mutation_response:
        return mutation_response
    desired_paid = data.get("desired_paid", True)
    if "desired_paid" in data:
        if not isinstance(desired_paid, bool):
            return _error_response("invalid_desired_paid", "desired_paid must be a boolean", 400)
        if not guarded:
            return _error_response("invalid_expected_due_date", "expected_due_date is required with desired_paid", 400)
        if "client_mutation_id" not in data:
            return _error_response("invalid_client_mutation_id", "client_mutation_id is required with desired_paid", 400)
    if guarded and "base_updated_at" not in data:
        return _error_response("invalid_base_updated_at", "base_updated_at is required with expected_due_date", 400)
    if guarded:
        if "base_bill_updated_at" not in data:
            return _error_response("invalid_base_bill_updated_at", "base_bill_updated_at is required with expected_due_date", 400)
        _, error = _parse_base_updated_at({"base_updated_at": data["base_bill_updated_at"]})
        if error:
            return _error_response("invalid_base_bill_updated_at", "base_bill_updated_at must be an RFC3339 timestamp with a UTC offset", 400)
    conflict = _optimistic_conflict(
        data,
        "share",
        share.id,
        share.updated_at,
        _share_conflict_data(share),
    )
    if conflict:
        return conflict

    if guarded:
        expected_due = data["expected_due_date"]
        if (not isinstance(expected_due, str)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expected_due)
                or parse_bill_due_date(expected_due) is None):
            return _error_response("invalid_expected_due_date", "expected_due_date must be a YYYY-MM-DD date", 400)
        reason = "occurrence_changed" if expected_due != share.bill.due_date else (
            ("already_paid" if desired_paid else "already_unpaid")
            if bool(share.recipient_paid_date) == desired_paid else None
        )
        if reason:
            return jsonify({
                "success": False, "error": "Settlement changed; refresh before marking paid",
                "code": "resource_conflict", "conflict": {
                    "entity": "share", "entity_id": share.id, "reason": reason,
                    "base_updated_at": data["base_updated_at"],
                    "server_updated_at": _isoformat_utc(share.updated_at),
                    "server": {**_share_conflict_data(share), "due_date": share.bill.due_date},
                },
            }), 409

    if guarded:
        conflict = _optimistic_conflict(
            {"base_updated_at": data["base_bill_updated_at"]}, "bill", share.bill.id,
            share.bill.last_updated, {"id": share.bill.id, "due_date": share.bill.due_date,
                "last_updated": _isoformat_utc(share.bill.last_updated)},
        )
        if conflict:
            return conflict

    if share.status != "accepted":
        return jsonify({"success": False, "error": "Share is not active"}), 400

    payment_id = None

    # Toggle paid status
    if share.recipient_paid_date:
        # Already marked as paid, so unmark it - delete the associated payment
        existing_payment = Payment.query.filter_by(share_id=share.id).first()
        if existing_payment:
            db.session.delete(existing_payment)
        share.recipient_paid_date = None
        message = "Marked as unpaid"
    else:
        # Mark as paid - create a payment record for tracking
        portion_amount = share.calculate_portion(_current_user_currency())
        if portion_amount is None:
            portion_amount = share.bill.amount or 0

        # Get recipient's username for the note
        recipient = db.session.get(User, g.jwt_user_id)
        recipient_name = recipient.username if recipient else "Unknown"

        portion_amount = quantize_currency_amount(portion_amount, _current_user_currency())
        is_valid, error = validate_amount(
            portion_amount, allow_zero=True, currency=_current_user_currency()
        )
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400

        payment = Payment(
            bill_id=share.bill_id,
            amount=portion_amount,
            payment_date=datetime.date.today().isoformat(),
            notes=f"Share payment by {recipient_name}",
            share_id=share.id,
        )
        db.session.add(payment)
        share.recipient_paid_date = datetime.datetime.now(datetime.timezone.utc)
        message = "Marked as paid"
        db.session.flush()  # Get the payment ID
        payment_id = payment.id

    db.session.flush()
    response_payload = {
        "success": True,
        "data": {
            "id": share.id,
            "message": message,
            "recipient_paid_date": _isoformat_utc(share.recipient_paid_date),
            "payment_id": payment_id,
            "updated_at": _isoformat_utc(share.updated_at),
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/users/search", methods=["GET"])
@limiter.limit("20 per minute")
@jwt_required
def jwt_search_users():
    """Search for users by username (for sharing)."""
    query = request.args.get("q", "").strip().lower()
    if len(query) < 2:
        return jsonify({"success": True, "data": []})

    # Escape SQL wildcards to prevent pattern-based enumeration attacks
    query_escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    # Search users by username (exclude current user)
    users = (
        User.query.filter(
            User.username.ilike(f"%{query_escaped}%", escape="\\"),
            User.id != g.jwt_user_id,
        )
        .limit(10)
        .all()
    )

    result = [{"id": u.id, "username": u.username} for u in users]
    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/accounts", methods=["GET"])
@jwt_required
def jwt_get_accounts():
    """Get list of distinct account names (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    target_db = Database.query.filter_by(name=g.jwt_db_name).first()
    if not target_db:
        return jsonify({"success": True, "data": []})

    accounts = (
        db.session.query(Bill.account)
        .filter_by(database_id=target_db.id)
        .distinct()
        .all()
    )
    result = [a[0] for a in accounts if a[0]]

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/categories", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_categories():
    """Get distinct bill categories for the selected bill group(s)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result
    accessible_db_ids, _ = result

    bill_categories = (
        db.session.query(Bill.category)
        .filter(
            Bill.database_id.in_(accessible_db_ids),
            Bill.category != None,
            Bill.category != "",
        )
        .distinct()
        .all()
    )
    categories = sorted({row[0] for row in bill_categories if row[0]})
    return jsonify({"success": True, "data": categories})


@api_v2_bp.route("/budgets", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_budgets():
    """Get category budgets for the selected bill group(s)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result
    accessible_db_ids, db_name_lookup = result

    budgets = (
        CategoryBudget.query.filter(CategoryBudget.database_id.in_(accessible_db_ids))
        .order_by(CategoryBudget.category)
        .all()
    )

    return jsonify(
        {
            "success": True,
            "data": [serialize_category_budget(budget, db_name_lookup) for budget in budgets],
        }
    )


@api_v2_bp.route("/budgets", methods=["POST"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_create_budget():
    """Create a monthly category budget."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    target_db, error_response = resolve_budget_target_database(data)
    if error_response:
        return error_response

    category = normalize_category(data.get("category"))
    if not category:
        return jsonify({"success": False, "error": "Category is required"}), 400
    is_valid, error = validate_category(category)
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    if data.get("monthly_limit") is None:
        return jsonify({"success": False, "error": "Monthly budget is required"}), 400

    is_valid, error = validate_amount(
        data.get("monthly_limit"), currency=_current_user_currency()
    )
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    budget = CategoryBudget(
        database_id=target_db.id,
        category=category,
        monthly_limit=float(data["monthly_limit"]),
    )
    db.session.add(budget)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"success": False, "error": "Budget already exists for this category"}), 409

    return jsonify({"success": True, "data": serialize_category_budget(budget)}), 201


@api_v2_bp.route("/budgets/<int:budget_id>", methods=["PUT"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_update_budget(budget_id):
    """Update a monthly category budget."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    budget = db.get_or_404(CategoryBudget, budget_id)
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result
    accessible_db_ids, _ = result
    if budget.database_id not in accessible_db_ids:
        return jsonify({"success": False, "error": "Access denied"}), 403

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    if "category" in data:
        category = normalize_category(data["category"])
        if not category:
            return jsonify({"success": False, "error": "Category is required"}), 400
        is_valid, error = validate_category(category)
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400
        budget.category = category

    if "monthly_limit" in data:
        if data["monthly_limit"] is None:
            return jsonify({"success": False, "error": "Monthly budget is required"}), 400
        is_valid, error = validate_amount(
            data["monthly_limit"], currency=_current_user_currency()
        )
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400
        budget.monthly_limit = float(data["monthly_limit"])

    if "database_id" in data and data["database_id"] != budget.database_id:
        target_db, error_response = resolve_budget_target_database(data)
        if error_response:
            return error_response
        budget.database_id = target_db.id

    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"success": False, "error": "Budget already exists for this category"}), 409

    return jsonify({"success": True, "data": serialize_category_budget(budget)})


@api_v2_bp.route("/budgets/<int:budget_id>", methods=["DELETE"])
@limiter.limit("30 per minute")
@jwt_required
def jwt_delete_budget(budget_id):
    """Delete a monthly category budget."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    budget = db.get_or_404(CategoryBudget, budget_id)
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result
    accessible_db_ids, _ = result
    if budget.database_id not in accessible_db_ids:
        return jsonify({"success": False, "error": "Access denied"}), 403

    db.session.delete(budget)
    db.session.commit()
    return jsonify({"success": True, "data": {"message": "Budget deleted"}})


@api_v2_bp.route("/budgets/summary", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_budget_summary():
    """Get spending versus monthly category budgets for a month."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result
    accessible_db_ids, db_name_lookup = result

    month, start_date, end_date = parse_month_range(request.args.get("month"))
    if not month:
        return jsonify({"success": False, "error": "Month must be in YYYY-MM format"}), 400

    category_expr = func.coalesce(func.nullif(Bill.category, ""), "Uncategorized")
    spending_rows = (
        db.session.query(
            Bill.database_id,
            category_expr.label("category"),
            func.sum(Payment.amount).label("spent"),
        )
        .join(Payment)
        .filter(
            Bill.database_id.in_(accessible_db_ids),
            Payment.share_id == None,
            Bill.type != "deposit",
            Payment.payment_date >= start_date,
            Payment.payment_date < end_date,
        )
        .group_by(Bill.database_id, category_expr)
        .all()
    )
    spent_lookup = {
        (row.database_id, row.category): float(row.spent or 0) for row in spending_rows
    }

    budgets = (
        CategoryBudget.query.filter(CategoryBudget.database_id.in_(accessible_db_ids))
        .order_by(CategoryBudget.category)
        .all()
    )

    summary = []
    budget_keys = set()
    for budget in budgets:
        key = (budget.database_id, budget.category)
        budget_keys.add(key)
        spent = spent_lookup.get(key, 0)
        monthly_limit = float(budget.monthly_limit)
        remaining = monthly_limit - spent
        summary.append(
            {
                "budget_id": budget.id,
                "database_id": budget.database_id,
                "database_name": db_name_lookup.get(budget.database_id, "Unknown"),
                "category": budget.category,
                "monthly_limit": monthly_limit,
                "spent": spent,
                "remaining": remaining,
                "percent_used": (spent / monthly_limit * 100) if monthly_limit > 0 else 0,
                "over_budget": spent > monthly_limit,
                "month": month,
            }
        )

    for key, spent in spent_lookup.items():
        if key in budget_keys:
            continue
        database_id, category = key
        summary.append(
            {
                "budget_id": None,
                "database_id": database_id,
                "database_name": db_name_lookup.get(database_id, "Unknown"),
                "category": category,
                "monthly_limit": None,
                "spent": spent,
                "remaining": None,
                "percent_used": None,
                "over_budget": False,
                "month": month,
            }
        )

    summary.sort(
        key=lambda item: (
            item["monthly_limit"] is None,
            item["database_name"],
            item["category"].lower(),
        )
    )

    return jsonify({"success": True, "data": summary})


@api_v2_bp.route("/stats/by-category", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_stats_by_category():
    """Get payment totals grouped by category."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result
    accessible_db_ids, _ = result

    category_expr = func.coalesce(func.nullif(Bill.category, ""), "Uncategorized")
    rows = (
        db.session.query(category_expr.label("category"), func.sum(Payment.amount), Bill.type)
        .join(Payment)
        .filter(Bill.database_id.in_(accessible_db_ids), Payment.share_id == None)
        .group_by(category_expr, Bill.type)
        .all()
    )

    by_category = {}
    for row in rows:
        category = row[0] or "Uncategorized"
        if category not in by_category:
            by_category[category] = {"expenses": 0, "deposits": 0, "total": 0}
        if row[2] == "deposit":
            by_category[category]["deposits"] += float(row[1])
        else:
            by_category[category]["expenses"] += float(row[1])
        by_category[category]["total"] = (
            by_category[category]["expenses"] - by_category[category]["deposits"]
        )

    data = [
        {"category": category, **values}
        for category, values in sorted(
            by_category.items(), key=lambda item: item[1]["expenses"], reverse=True
        )
    ]
    return jsonify({"success": True, "data": data})


@api_v2_bp.route("/forecast/cash-flow", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_cash_flow_forecast():
    """Project cash balance using upcoming bills, deposits, and shared payables."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    try:
        days = int(request.args.get("days", 60))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "days must be a number"}), 400
    if days < 1 or days > 365:
        return jsonify({"success": False, "error": "days must be between 1 and 365"}), 400

    try:
        starting_balance = float(request.args.get("starting_balance", 0))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "starting_balance must be a number"}), 400
    if starting_balance != starting_balance:
        return jsonify({"success": False, "error": "starting_balance must be a number"}), 400

    resolved = resolve_accessible_db_ids()
    if not isinstance(resolved[0], list):
        return resolved
    accessible_db_ids, db_name_lookup = resolved

    start_date = datetime.date.today()
    end_date = start_date + timedelta(days=days)

    owned_bills = (
        Bill.query.filter(
            Bill.database_id.in_(accessible_db_ids),
            Bill.archived == False,
        )
        .order_by(Bill.due_date, Bill.name)
        .all()
    )

    received_shares = (
        BillShare.query.join(Bill)
        .filter(
            BillShare.shared_with_user_id == g.jwt_user_id,
            BillShare.status == "accepted",
            Bill.archived == False,
        )
        .all()
    )

    bill_ids = {bill.id for bill in owned_bills}
    bill_ids.update(share.bill_id for share in received_shares)
    avg_amounts = {}
    if bill_ids:
        avg_rows = (
            db.session.query(Payment.bill_id, func.avg(Payment.amount).label("avg_amount"))
            .filter(Payment.bill_id.in_(bill_ids))
            .group_by(Payment.bill_id)
            .all()
        )
        avg_amounts = {row.bill_id: float(row.avg_amount or 0) for row in avg_rows}

    occurrences = []

    for bill in owned_bills:
        amount = avg_amounts.get(bill.id, 0) if bill.is_variable else (bill.amount or 0)
        if amount <= 0:
            continue
        occurrences.extend(
            forecast_bill_occurrences(
                bill,
                float(amount),
                start_date,
                end_date,
                "bill",
                db_name_lookup.get(bill.database_id, "Unknown"),
                _current_user_currency(),
            )
        )

    for share in received_shares:
        amount = share.calculate_portion(_current_user_currency())
        if amount is None:
            amount = avg_amounts.get(share.bill_id, 0) if share.bill.is_variable else (share.bill.amount or 0)
        amount = float(amount or 0)
        if amount <= 0:
            continue
        shared_bill_db = db.session.get(Database, share.bill.database_id)
        occurrences.extend(
            forecast_bill_occurrences(
                share.bill,
                amount,
                start_date,
                end_date,
                "shared",
                shared_bill_db.display_name if shared_bill_db else "Unknown",
                _current_user_currency(),
                share=share,
            )
        )

    occurrences.sort(
        key=lambda item: (
            item["date"],
            0 if item["signed_amount"] > 0 else 1,
            item["bill_name"].lower(),
        )
    )

    starting_balance = currency_amount_value(starting_balance, _current_user_currency())
    balance = starting_balance
    for item in occurrences:
        balance += item["signed_amount"]
        item["balance_after"] = currency_amount_value(balance, _current_user_currency())

    daily_net = {}
    for item in occurrences:
        daily_net[item["date"]] = daily_net.get(item["date"], 0) + item["signed_amount"]

    daily = []
    running_balance = starting_balance
    lowest_balance = starting_balance
    lowest_balance_date = start_date.isoformat()
    first_negative_date = None
    for offset in range(days + 1):
        day = start_date + timedelta(days=offset)
        day_key = day.isoformat()
        net_change = daily_net.get(day_key, 0)
        running_balance += net_change
        if running_balance < lowest_balance:
            lowest_balance = running_balance
            lowest_balance_date = day_key
        if running_balance < 0 and first_negative_date is None:
            first_negative_date = day_key
        daily.append(
            {
                "date": day_key,
                "balance": currency_amount_value(running_balance, _current_user_currency()),
                "net_change": currency_amount_value(net_change, _current_user_currency()),
            }
        )

    total_income = currency_amount_value(
        sum(item["signed_amount"] for item in occurrences if item["signed_amount"] > 0),
        _current_user_currency(),
    )
    total_expenses = currency_amount_value(
        abs(sum(item["signed_amount"] for item in occurrences if item["signed_amount"] < 0)),
        _current_user_currency(),
    )
    ending_balance = currency_amount_value(
        daily[-1]["balance"] if daily else starting_balance,
        _current_user_currency(),
    )
    runway_days = None
    if first_negative_date:
        runway_days = (
            datetime.date.fromisoformat(first_negative_date) - start_date
        ).days

    return jsonify(
        {
            "success": True,
            "data": {
                "summary": {
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "days": days,
                    "starting_balance": currency_amount_value(
                        starting_balance, _current_user_currency()
                    ),
                    "ending_balance": ending_balance,
                    "lowest_balance": currency_amount_value(
                        lowest_balance, _current_user_currency()
                    ),
                    "lowest_balance_date": lowest_balance_date,
                    "total_income": total_income,
                    "total_expenses": total_expenses,
                    "net_change": currency_amount_value(
                        total_income - total_expenses, _current_user_currency()
                    ),
                    "runway_days": runway_days,
                    "first_negative_date": first_negative_date,
                    "occurrence_count": len(occurrences),
                },
                "daily": daily,
                "occurrences": occurrences[:100],
            },
        }
    )


@api_v2_bp.route("/stats/monthly", methods=["GET"])
@jwt_required
def jwt_get_monthly_stats():
    """Get monthly payment totals (JWT version), including shared bill payments."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    # Handle "all databases" mode
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result  # Error response
    accessible_db_ids, _ = result

    # Get owner's own payments on their bills (share_id IS NULL = owner paid it themselves)
    owner_payments = (
        db.session.query(
            func.to_char(
                func.to_date(Payment.payment_date, "YYYY-MM-DD"), "YYYY-MM"
            ).label("month"),
            func.sum(Payment.amount),
            Bill.type,
        )
        .join(Bill)
        .filter(
            Bill.database_id.in_(accessible_db_ids),
            Payment.share_id == None,  # Owner's own payments
        )
        .group_by("month", Bill.type)
        .all()
    )

    # Payments other people made on bills in an accessible database are income.
    # The current user's own share payment is classified below, so it must not
    # also be counted here when that user can see the owner's database.
    received_from_sharees = (
        db.session.query(
            func.to_char(
                func.to_date(Payment.payment_date, "YYYY-MM-DD"), "YYYY-MM"
            ).label("month"),
            func.sum(Payment.amount),
        )
        .join(Bill)
        .join(BillShare, Payment.share_id == BillShare.id)
        .filter(
            Bill.database_id.in_(accessible_db_ids),
            BillShare.shared_with_user_id != g.jwt_user_id,
        )
        .group_by("month")
        .all()
    )

    # Get payments for shared bills where current user is the share recipient
    # These are expenses the sharee paid on bills shared with them
    sharee_payments = (
        db.session.query(
            func.to_char(
                func.to_date(Payment.payment_date, "YYYY-MM-DD"), "YYYY-MM"
            ).label("month"),
            func.sum(Payment.amount),
            Bill.type,
        )
        .join(Bill)
        .join(BillShare, Payment.share_id == BillShare.id)
        .filter(
            BillShare.shared_with_user_id == g.jwt_user_id,
            BillShare.status == "accepted",
        )
        .group_by("month", Bill.type)
        .all()
    )

    # Organize by month with expense/deposit breakdown
    monthly = {}

    # Process owner's own payments (categorize by bill type)
    # Note: bill types can be 'expense', 'bill', or 'deposit'
    # 'bill' type should be treated as an expense (something you pay)
    for r in owner_payments:
        month = r[0]
        if month not in monthly:
            monthly[month] = {"expenses": 0, "deposits": 0}
        if r[2] == "deposit":
            monthly[month]["deposits"] += float(r[1])
        else:
            # 'expense' and 'bill' types are both expenses
            monthly[month]["expenses"] += float(r[1])

    # Add payments received from sharees as deposits (income for the owner)
    for r in received_from_sharees:
        month = r[0]
        if month not in monthly:
            monthly[month] = {"expenses": 0, "deposits": 0}
        monthly[month]["deposits"] += float(r[1])

    # Add sharee's own share payments as expenses (money they paid out)
    for r in sharee_payments:
        month = r[0]
        if month not in monthly:
            monthly[month] = {"expenses": 0, "deposits": 0}
        if r[2] == "deposit":
            monthly[month]["deposits"] += float(r[1])
        else:
            # 'expense' and 'bill' types are both expenses
            monthly[month]["expenses"] += float(r[1])

    return jsonify({"success": True, "data": monthly})


def _payment_year_expr():
    return func.to_char(func.to_date(Payment.payment_date, "YYYY-MM-DD"), "YYYY")


def _payment_month_expr():
    return func.to_char(func.to_date(Payment.payment_date, "YYYY-MM-DD"), "MM")


def _new_stats_bucket():
    return {"expenses": 0.0, "deposits": 0.0}


def _add_stats_amount(buckets, key, amount, is_deposit):
    bucket = buckets.get(key)
    if bucket is None:
        bucket = _new_stats_bucket()
        buckets[key] = bucket
    if is_deposit:
        bucket["deposits"] += float(amount or 0)
    else:
        bucket["expenses"] += float(amount or 0)


def _classified_payment_buckets(accessible_db_ids, user_id, mode, years=None):
    """Group payments using the same direction rules as /stats/monthly.

    An owner's own payment follows the bill type. A payment received from a
    sharee is income. A payment the current user made on an accepted shared
    bill follows that bill's type. `mode` is ``year``, ``year_month``, or
    ``account``. ``years`` limits the first two modes to those calendar years.
    """
    buckets = {}
    year_expr = _payment_year_expr()
    month_expr = _payment_month_expr()
    if mode == "year":
        columns = [year_expr.label("year")]
        group_keys = ["year"]
    elif mode == "year_month":
        columns = [year_expr.label("year"), month_expr.label("month")]
        group_keys = ["year", "month"]
    elif mode == "account":
        columns = [Bill.account.label("account")]
        group_keys = [Bill.account]
    else:
        raise ValueError(f"unsupported stats grouping: {mode}")

    def row_key(row):
        if mode == "year":
            return row[0]
        if mode == "year_month":
            return (row[0], row[1])
        return row[0]

    def apply_year_filter(query):
        if years is None:
            return query
        return query.filter(year_expr.in_([str(year) for year in years]))

    def apply_account_filter(query):
        if mode != "account":
            return query
        return query.filter(Bill.account.isnot(None), Bill.account != "")

    owner_rows = apply_year_filter(
        apply_account_filter(
            db.session.query(*columns, func.sum(Payment.amount), Bill.type)
            .join(Bill)
            .filter(
                Bill.database_id.in_(accessible_db_ids),
                Payment.share_id.is_(None),
            )
        )
    ).group_by(*group_keys, Bill.type).all()
    for row in owner_rows:
        _add_stats_amount(buckets, row_key(row), row[-2], row[-1] == "deposit")

    received_rows = apply_year_filter(
        apply_account_filter(
            db.session.query(*columns, func.sum(Payment.amount))
            .join(Bill)
            .join(BillShare, Payment.share_id == BillShare.id)
            .filter(
                Bill.database_id.in_(accessible_db_ids),
                BillShare.shared_with_user_id != user_id,
            )
        )
    ).group_by(*group_keys).all()
    for row in received_rows:
        _add_stats_amount(buckets, row_key(row), row[-1], True)

    sharee_rows = apply_year_filter(
        apply_account_filter(
            db.session.query(*columns, func.sum(Payment.amount), Bill.type)
            .join(Bill)
            .join(BillShare, Payment.share_id == BillShare.id)
            .filter(
                BillShare.shared_with_user_id == user_id,
                BillShare.status == "accepted",
            )
        )
    ).group_by(*group_keys, Bill.type).all()
    for row in sharee_rows:
        _add_stats_amount(buckets, row_key(row), row[-2], row[-1] == "deposit")

    return buckets


@api_v2_bp.route("/stats/by-account", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_stats_by_account():
    """Get payment totals grouped by account."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    # Handle "all databases" mode
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result  # Error response
    accessible_db_ids, _ = result

    by_account = _classified_payment_buckets(
        accessible_db_ids, g.jwt_user_id, "account"
    )
    for values in by_account.values():
        values["total"] = values["expenses"] - values["deposits"]

    # Convert to sorted list
    result = [
        {"account": account, **values}
        for account, values in sorted(
            by_account.items(), key=lambda item: item[1]["expenses"], reverse=True
        )
    ]

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/stats/yearly", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_stats_yearly():
    """Get yearly payment totals for year-over-year comparison."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    # Handle "all databases" mode
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result  # Error response
    accessible_db_ids, _ = result

    by_year = _classified_payment_buckets(accessible_db_ids, g.jwt_user_id, "year")

    return jsonify({"success": True, "data": by_year})


@api_v2_bp.route("/stats/monthly-comparison", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_monthly_comparison():
    """Get monthly comparison between this year and last year."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    # Handle "all databases" mode
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result  # Error response
    accessible_db_ids, _ = result

    current_year = datetime.date.today().year
    last_year = current_year - 1

    grouped = _classified_payment_buckets(
        accessible_db_ids,
        g.jwt_user_id,
        "year_month",
        years=(current_year, last_year),
    )

    # Organize by month with year comparison
    monthly = {}
    for (year, month), values in grouped.items():
        if month not in monthly:
            monthly[month] = {
                "month": month,
                "current_year_expenses": 0,
                "current_year_deposits": 0,
                "last_year_expenses": 0,
                "last_year_deposits": 0,
            }
        if year == str(current_year):
            monthly[month]["current_year_expenses"] += values["expenses"]
            monthly[month]["current_year_deposits"] += values["deposits"]
        else:
            monthly[month]["last_year_expenses"] += values["expenses"]
            monthly[month]["last_year_deposits"] += values["deposits"]

    # Convert to sorted list (by month)
    result = sorted(monthly.values(), key=lambda x: x["month"])

    return jsonify(
        {
            "success": True,
            "data": {
                "current_year": current_year,
                "last_year": last_year,
                "months": result,
            },
        }
    )


@api_v2_bp.route("/process-auto-payments", methods=["POST"])
@jwt_required
def jwt_process_auto_payments():
    """Process auto-payments for bills due today or earlier (JWT version)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    today = datetime.date.today().isoformat()
    user = db.session.get(User, g.jwt_user_id)

    # Handle all-buckets mode - process auto-payments across all accessible databases
    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result  # Error response
    accessible_db_ids, _ = result

    auto_bills = Bill.query.filter(
        Bill.database_id.in_(accessible_db_ids),
        Bill.auto_pay == True,
        Bill.archived == False,
        Bill.due_date <= today,
    ).all()

    processed = []
    for bill in auto_bills:
        payment = Payment(bill_id=bill.id, amount=bill.amount or 0, payment_date=today)
        db.session.add(payment)
        if bill.frequency == "once":
            bill.archived = True
        else:
            next_due = calculate_next_due_date(
                bill.due_date,
                bill.frequency,
                bill.frequency_type,
                json.loads(bill.frequency_config),
            )
            bill.due_date = next_due.isoformat()
        processed.append(
            {"bill_id": bill.id, "name": bill.name, "amount": bill.amount or 0}
        )

    db.session.commit()
    return jsonify(
        {
            "success": True,
            "data": {"processed_count": len(processed), "bills": processed},
        }
    )


@api_v2_bp.route("/auth/change-password", methods=["POST"])
@limiter.limit("20 per minute;60 per hour")
def jwt_change_password():
    """Change password.

    Supports two modes:
    - `change_token` (unauthenticated): for the forced first-login /
      password-reset flow.
    - `current_password` (authenticated via Authorization header): for a
      logged-in user voluntarily changing their own password.
    """
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    change_token = data.get("change_token")
    current_password = data.get("current_password")
    new_password = data.get("new_password")

    if not new_password or not (change_token or current_password):
        return jsonify(
            {
                "success": False,
                "error": "new_password and either change_token or current_password are required",
            }
        ), 400

    is_valid, error = validate_password(new_password)
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    if change_token:
        user = User.find_by_change_token(change_token)
        if not user:
            return jsonify({"success": False, "error": "Invalid change token"}), 401
        if not user.verify_change_token(change_token):
            return jsonify({"success": False, "error": "Change token expired"}), 401
        user.password_change_required = False
        user.change_token = None
        user.change_token_expires = None
    else:
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            return jsonify(
                {"success": False, "error": "Missing or invalid Authorization header"}
            ), 401
        payload = verify_access_token(auth_header.split(" ")[1])
        if not payload:
            return jsonify({"success": False, "error": "Invalid or expired token"}), 401
        user = db.session.get(User, payload["user_id"])
        if not user or not user.check_password(current_password):
            return jsonify(
                {"success": False, "error": "Current password is incorrect"}
            ), 401

    user.set_password(new_password)
    RefreshToken.query.filter_by(user_id=user.id, revoked=False).update(
        {"revoked": True}, synchronize_session=False
    )
    db.session.commit()

    # Optionally auto-login after password change
    access_token = create_access_token(user.id, user.role)
    refresh_token = create_refresh_token(user.id, data.get("device_info"))
    databases = [
        {"id": d.id, "name": d.name, "display_name": d.display_name}
        for d in user.accessible_databases
    ]

    response = jsonify(
        {
            "success": True,
            "data": {
                "message": "Password changed successfully",
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_in": int(JWT_ACCESS_TOKEN_EXPIRES.total_seconds()),
                "token_type": "Bearer",  # nosec B105
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "role": user.role,
                    "is_account_owner": user.is_account_owner if is_saas() else user.role == "admin",
                    "currency": user.currency,
                },
                "databases": databases,
            },
        }
    )
    return _set_refresh_cookie(response, refresh_token)


_SECURITY_PURPOSES = {"oauth_link", "passkey_add", "recovery_codes", "delete_account"}


def _security_identity(user):
    return hashlib.sha256(json.dumps([user.password_hash, user.email, str(user.email_verified_at)]).encode()).hexdigest()


def _security_confirmation_method(user):
    if user.password_hash:
        return "password"
    if "oidc" in get_enabled_oauth_providers() and OAuthAccount.query.filter_by(user_id=user.id, provider="oidc").first():
        return "oidc"
    return "email"


def _issue_security_confirmation(user, purpose):
    token = secrets.token_urlsafe(32)
    db.session.query(SecurityConfirmation).filter(
        SecurityConfirmation.user_id == user.id,
        SecurityConfirmation.expires_at <= _naive_utcnow(),
    ).delete(synchronize_session=False)
    db.session.add(SecurityConfirmation(user_id=user.id, purpose=purpose,
        token_hash=hashlib.sha256(token.encode()).hexdigest(), identity_hash=_security_identity(user),
        expires_at=_naive_utcnow() + timedelta(minutes=5)))
    db.session.commit()
    return jsonify({"success": True, "data": {"confirmation_token": token}})


def _require_security_confirmation(user, purpose):
    token = request.headers.get("X-Security-Confirmation", "")
    now = _naive_utcnow()
    consumed = db.session.execute(
        db.update(SecurityConfirmation).where(
            SecurityConfirmation.user_id == user.id,
            SecurityConfirmation.purpose == purpose,
            SecurityConfirmation.token_hash == hashlib.sha256(token.encode()).hexdigest(),
            SecurityConfirmation.identity_hash == _security_identity(user),
            SecurityConfirmation.code_hash.is_(None),
            SecurityConfirmation.used.is_(False),
            SecurityConfirmation.expires_at > now,
        ).values(used=True).returning(SecurityConfirmation.id)
    ).scalar_one_or_none() if token else None
    if consumed is not None:
        db.session.commit()
        return None
    return jsonify({"success": False, "error": "Confirm your identity to continue", "security_confirmation": {
        "purpose": purpose, "method": _security_confirmation_method(user),
    }}), 428


@api_v2_bp.route("/auth/security-confirmation/send-code", methods=["POST"])
@jwt_required
@limiter.limit("5 per minute;15 per hour")
def security_confirmation_send_code():
    user = db.session.get(User, g.jwt_user_id)
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or not isinstance(data.get("purpose"), str):
        return jsonify({"success": False, "error": "Invalid confirmation request"}), 400
    purpose = data.get("purpose")
    if purpose not in _SECURITY_PURPOSES or user.password_hash or not user.email or not user.email_verified_at:
        return jsonify({"success": False, "error": "A verified email is required for confirmation"}), 400
    code = str(secrets.randbelow(900000) + 100000)
    token = secrets.token_urlsafe(32)
    db.session.query(SecurityConfirmation).filter(
        SecurityConfirmation.user_id == user.id,
        SecurityConfirmation.purpose == purpose,
        SecurityConfirmation.code_hash.isnot(None),
    ).delete(synchronize_session=False)
    db.session.add(SecurityConfirmation(user_id=user.id, purpose=purpose,
        token_hash=hashlib.sha256(token.encode()).hexdigest(), code_hash=generate_password_hash(code),
        identity_hash=_security_identity(user), expires_at=_naive_utcnow() + timedelta(minutes=5)))
    db.session.commit()
    from services.email import send_2fa_code_email
    if not send_2fa_code_email(user.email, code, user.username):
        return jsonify({"success": False, "error": "Confirmation email could not be sent"}), 502
    return jsonify({"success": True, "data": {"challenge": token}})


@api_v2_bp.route("/auth/security-confirmation", methods=["POST"])
@jwt_required
@limiter.limit("10 per minute;30 per hour")
def security_confirmation():
    user = db.session.get(User, g.jwt_user_id)
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or not isinstance(data.get("purpose"), str):
        return jsonify({"success": False, "error": "Invalid confirmation request"}), 400
    purpose = data.get("purpose")
    if purpose not in _SECURITY_PURPOSES:
        return jsonify({"success": False, "error": "Invalid confirmation purpose"}), 400
    if user.password_hash:
        password = data.get("password")
        if not isinstance(password, str) or not user.check_password(password):
            return jsonify({"success": False, "error": "Password is incorrect"}), 400
    else:
        token = data.get("challenge", "")
        code = data.get("code", "")
        if not isinstance(token, str) or not isinstance(code, str):
            return jsonify({"success": False, "error": "Invalid confirmation"}), 400
        challenge = db.session.execute(db.select(SecurityConfirmation).where(
            SecurityConfirmation.token_hash == hashlib.sha256(token.encode()).hexdigest(),
            SecurityConfirmation.user_id == user.id,
            SecurityConfirmation.purpose == purpose,
        ).with_for_update()).scalar_one_or_none()
        if (not challenge or challenge.used or not challenge.code_hash or challenge.attempts >= 5
                or challenge.expires_at <= _naive_utcnow() or challenge.identity_hash != _security_identity(user)):
            return jsonify({"success": False, "error": "Confirmation expired"}), 400
        challenge.attempts += 1
        if not check_password_hash(challenge.code_hash, code):
            db.session.commit()
            return jsonify({"success": False, "error": "Confirmation code is incorrect"}), 400
        challenge.used = True
    return _issue_security_confirmation(user, purpose)


@api_v2_bp.route("/auth/reauthenticate", methods=["POST"])
@limiter.limit("10 per minute;30 per hour")
@jwt_required
def jwt_reauthenticate():
    """Verify the current user's password without issuing or rotating credentials."""
    data = request.get_json(force=True, silent=True)
    password = data.get("password") if data else None
    if not password:
        return jsonify({"success": False, "error": "Password is required"}), 400

    user = db.session.get(User, g.jwt_user_id)
    if not user or not user.password_hash:
        return jsonify(
            {
                "success": False,
                "error": "Password reauthentication is unavailable for this account",
            }
        ), 400
    if not user.check_password(password):
        return jsonify({"success": False, "error": "Password is incorrect"}), 401

    # Persist transparent password-hash upgrades performed by check_password.
    db.session.commit()
    return jsonify({"success": True, "data": {"reauthenticated": True}})


# ============ OIDC / OAuth Routes ============

# Cache for OIDC discovery metadata (provider -> (metadata_dict, fetched_at))
_oidc_metadata_cache = {}
_OIDC_CACHE_TTL = 3600  # 1 hour

# Cache for JWKS keys (provider -> (jwks_dict, fetched_at))
_jwks_cache = {}
_JWKS_CACHE_TTL = 3600  # 1 hour

def _get_oidc_metadata(provider_key):
    """Fetch and cache OIDC discovery metadata for a provider."""
    import time
    import requests as http_requests

    cached = _oidc_metadata_cache.get(provider_key)
    if cached and (time.time() - cached[1]) < _OIDC_CACHE_TTL:
        return cached[0]

    cfg = get_oauth_provider_config(provider_key)
    if not cfg or not cfg.get("discovery_url"):
        return None

    try:
        resp = http_requests.get(cfg["discovery_url"], timeout=10)
        resp.raise_for_status()
        metadata = resp.json()
        _oidc_metadata_cache[provider_key] = (metadata, time.time())
        return metadata
    except Exception as e:
        logger.error(f"Failed to fetch OIDC metadata for {provider_key}: {e}")
        return None


def _get_jwks(provider_key):
    """Fetch and cache JWKS (JSON Web Key Set) for a provider."""
    import time
    import requests as http_requests

    cached = _jwks_cache.get(provider_key)
    if cached and (time.time() - cached[1]) < _JWKS_CACHE_TTL:
        return cached[0]

    metadata = _get_oidc_metadata(provider_key)
    if not metadata or not metadata.get("jwks_uri"):
        return None

    try:
        resp = http_requests.get(metadata["jwks_uri"], timeout=10)
        resp.raise_for_status()
        jwks = resp.json()
        _jwks_cache[provider_key] = (jwks, time.time())
        return jwks
    except Exception as e:
        logger.error(f"Failed to fetch JWKS for {provider_key}: {e}")
        return None


def _generate_oauth_state(
    provider,
    code_verifier,
    nonce,
    flow="login",
    link_user_id=None,
    redirect_uri=None,
    channel="browser",
    client_challenge=None,
    confirmation_purpose=None,
    confirmation_identity=None,
):
    """Create server-side OAuth state and return an opaque signed handle."""
    state_nonce = secrets.token_urlsafe(32)
    expires_at = _naive_utcnow() + datetime.timedelta(minutes=5)
    db.session.add(
        OAuthStateUse(
            nonce_hash=hashlib.sha256(state_nonce.encode()).hexdigest(),
            provider=provider,
            flow=flow,
            code_verifier=code_verifier,
            id_token_nonce=nonce,
            link_user_id=link_user_id,
            redirect_uri=redirect_uri,
            channel=channel,
            expires_at=expires_at,
        )
    )
    db.session.commit()
    state_payload = {
        "state_nonce": state_nonce,
        "exp": datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(minutes=5),
        "iat": datetime.datetime.now(datetime.timezone.utc),
        "type": "oauth_state",
        "security_version": 2,
        "client_challenge": client_challenge,
        "confirmation_purpose": confirmation_purpose,
        "confirmation_identity": confirmation_identity,
    }
    return jwt.encode(state_payload, JWT_SECRET_KEY, algorithm="HS256")


def _resolve_oauth_redirect_uri(requested_uri=None):
    """Resolve an exact allowlisted OAuth redirect URI.

    Exact matching prevents a caller from turning the authorization endpoint
    into an open redirect. The first configured URI is the existing web
    callback and remains the default for alpha/web clients.
    """
    allowed = get_oauth_redirect_uris()
    requested = requested_uri.strip() if isinstance(requested_uri, str) else None
    redirect_uri = requested or allowed[0]
    if redirect_uri not in allowed:
        return None, (
            jsonify({"success": False, "error": "Redirect URI is not allowed"}),
            400,
        )
    return redirect_uri, None


def _decode_oauth_state(state_token):
    """Resolve an opaque signed state handle to its server-side transaction."""
    try:
        payload = jwt.decode(state_token, JWT_SECRET_KEY, algorithms=["HS256"])
        if payload.get("type") != "oauth_state":
            return None
        state_nonce = payload.get("state_nonce")
        if not isinstance(state_nonce, str) or not state_nonce:
            return None
        transaction = OAuthStateUse.query.filter_by(
            nonce_hash=hashlib.sha256(state_nonce.encode()).hexdigest(),
            consumed_at=None,
        ).first()
        if not transaction or transaction.expires_at <= _naive_utcnow():
            return None
        return {
            "state_nonce": state_nonce,
            "provider": transaction.provider,
            "flow": transaction.flow,
            "code_verifier": transaction.code_verifier,
            "id_token_nonce": transaction.id_token_nonce,
            "link_user_id": transaction.link_user_id,
            "redirect_uri": transaction.redirect_uri,
            "channel": transaction.channel,
            "security_version": payload.get("security_version"),
            "client_challenge": payload.get("client_challenge"),
            "confirmation_purpose": payload.get("confirmation_purpose"),
            "confirmation_identity": payload.get("confirmation_identity"),
            "issued_at": payload.get("iat"),
        }
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError):
        return None


def _consume_oauth_state(payload):
    """Atomically consume a server-side OAuth transaction."""
    state_nonce = payload.get("state_nonce") if isinstance(payload, dict) else None
    if not isinstance(state_nonce, str) or not state_nonce:
        return False

    nonce_hash = hashlib.sha256(state_nonce.encode()).hexdigest()
    now = _naive_utcnow()
    db.session.query(OAuthStateUse).filter(OAuthStateUse.expires_at < now).delete(
        synchronize_session=False
    )
    consumed_id = db.session.execute(
        db.update(OAuthStateUse)
        .where(
            OAuthStateUse.nonce_hash == nonce_hash,
            OAuthStateUse.consumed_at.is_(None),
            OAuthStateUse.expires_at > now,
        )
        .values(consumed_at=now)
        .returning(OAuthStateUse.id)
    ).scalar_one_or_none()
    if consumed_id is None:
        db.session.rollback()
        logger.warning("Replayed OAuth state detected")
        return False
    db.session.commit()
    return True


def _verify_oauth_state(state_token):
    """Verify, decode, and atomically consume an OAuth state parameter."""
    payload = _decode_oauth_state(state_token)
    if not payload or not _consume_oauth_state(payload):
        return None
    return payload


def _generate_apple_client_secret():
    """Generate Apple's JWT-based client_secret for token exchange."""
    cfg = get_oauth_provider_config("apple") or {}
    team_id = cfg.get("team_id")
    key_id = cfg.get("key_id")
    client_id = cfg.get("client_id")
    private_key = cfg.get("private_key")

    if not team_id or not key_id or not client_id or not private_key:
        return None

    # Normalize env formatting (quoted, escaped, CRLF).
    private_key = private_key.strip().strip('"').strip("'")
    private_key = private_key.replace("\r", "")
    private_key = private_key.replace("\\\\n", "\n").replace("\\n", "\n")

    now = datetime.datetime.now(datetime.timezone.utc)
    payload = {
        "iss": team_id,
        "iat": int(now.timestamp()),
        "exp": int((now + datetime.timedelta(minutes=10)).timestamp()),
        "aud": "https://appleid.apple.com",
        "sub": client_id,
    }

    try:
        return jwt.encode(
            payload,
            private_key,
            algorithm="ES256",
            headers={"kid": key_id, "alg": "ES256"},
        )
    except Exception as e:
        logger.error(f"Failed to generate Apple client_secret: {e}")
        return None


def _resolve_token_auth_method(provider, cfg, metadata):
    """Resolve the token endpoint client auth method for an OAuth provider."""
    configured = cfg.get("token_auth_method") or "client_secret_post"
    if configured != "auto":
        return configured

    supported = metadata.get("token_endpoint_auth_methods_supported") or []
    if cfg.get("client_secret") and "client_secret_basic" in supported:
        return "client_secret_basic"
    if cfg.get("client_secret") and "client_secret_post" in supported:
        return "client_secret_post"
    if "none" in supported:
        return "none"

    return "client_secret_post" if cfg.get("client_secret") else "none"


def _verify_oidc_id_token(provider, id_token, state_payload, cfg, metadata):
    """Verify an OIDC ID token and bind it to the initiating OAuth request.

    Signature and temporal validation are delegated to Authlib using the
    provider's discovered JWKS. Issuer, audience, and nonce are then checked
    explicitly because they are application-specific trust decisions.
    """
    try:
        from authlib.jose import JsonWebKey, jwt as authlib_jwt

        jwks_data = _get_jwks(provider)
        if not jwks_data:
            return None, (
                jsonify(
                    {"success": False, "error": "Failed to fetch provider signing keys"}
                ),
                502,
            )

        jwk_set = JsonWebKey.import_key_set(jwks_data)
        claims = authlib_jwt.decode(id_token, jwk_set)
        claims.validate()  # Validates exp, iat, and nbf.
    except Exception as exc:
        # Do not log provider tokens or exception strings that may contain them.
        logger.warning(
            "ID token cryptographic verification failed for %s (%s)",
            provider,
            type(exc).__name__,
        )
        return None, (
            jsonify({"success": False, "error": "Failed to verify ID token"}),
            401,
        )

    if not isinstance(claims.get("exp"), (int, float)) or not isinstance(
        claims.get("iat"), (int, float)
    ):
        return None, (
            jsonify({"success": False, "error": "ID token missing time claims"}),
            401,
        )
    if not isinstance(claims.get("sub"), str) or not claims.get("sub").strip():
        return None, (
            jsonify({"success": False, "error": "ID token subject is missing"}),
            401,
        )

    expected_issuer = metadata.get("issuer")
    # Microsoft "common" discovery returns a literal {tenantid} placeholder;
    # real tokens contain the actual tenant GUID in the issuer claim.
    if expected_issuer and "{tenantid}" in expected_issuer:
        token_tid = claims.get("tid", "")
        expected_issuer = expected_issuer.replace("{tenantid}", token_tid)

    token_issuer = claims.get("iss")
    if provider == "google":
        issuer_valid = token_issuer in (
            "accounts.google.com",
            "https://accounts.google.com",
        )
    else:
        issuer_valid = token_issuer == expected_issuer
    if not issuer_valid:
        return None, (
            jsonify({"success": False, "error": "ID token issuer mismatch"}),
            401,
        )

    expected_audience = cfg.get("client_id")
    token_audience = claims.get("aud")
    if isinstance(token_audience, list):
        audience_valid = expected_audience in token_audience
        # OIDC requires azp to identify the intended party for multi-audience
        # tokens. Enforce it so membership alone cannot broaden acceptance.
        if audience_valid and len(token_audience) > 1:
            audience_valid = claims.get("azp") == expected_audience
    else:
        audience_valid = token_audience == expected_audience
    if not audience_valid:
        return None, (
            jsonify({"success": False, "error": "ID token audience mismatch"}),
            401,
        )

    expected_nonce = state_payload.get("id_token_nonce")
    token_nonce = claims.get("nonce")
    if (
        not isinstance(expected_nonce, str)
        or not expected_nonce
        or not isinstance(token_nonce, str)
        or not secrets.compare_digest(token_nonce, expected_nonce)
    ):
        return None, (
            jsonify({"success": False, "error": "ID token nonce mismatch"}),
            401,
        )

    return claims, None


def _resolve_oauth_user(provider, provider_user_id, email, profile_data=None):
    """Resolve or create a user from OIDC claims.

    Resolution order:
    1. Find existing OAuthAccount link -> return that user
    2. Find existing user with matching verified email -> auto-link
    3. Auto-register new user (OIDC-only, no password)

    Returns (user, is_new_user, error_message)
    """
    # 1. Check for existing OAuth link
    oauth_account = OAuthAccount.query.filter_by(
        provider=provider, provider_user_id=provider_user_id
    ).first()

    if oauth_account:
        user = db.session.get(User, oauth_account.user_id)
        if user:
            # Update profile data
            if profile_data:
                oauth_account.profile_data = json.dumps(profile_data)
                oauth_account.provider_email = email
                db.session.commit()
            return user, False, None
        # Orphaned OAuth account - clean up
        db.session.delete(oauth_account)
        db.session.commit()

    # 2. Auto-link by verified email
    if email:
        existing_user = User.query.filter(
            db.func.lower(User.email) == email.lower()
        ).first()
        if existing_user:
            # Only auto-link if email is verified (prevent takeover)
            if existing_user.email_verified_at:
                new_link = OAuthAccount(
                    user_id=existing_user.id,
                    provider=provider,
                    provider_user_id=provider_user_id,
                    provider_email=email,
                    profile_data=json.dumps(profile_data) if profile_data else None,
                )
                db.session.add(new_link)
                db.session.commit()
                return existing_user, False, None
            else:
                return (
                    None,
                    False,
                    "An account with this email exists but is not verified. Please verify your email first or log in with your password.",
                )

    # 3. Auto-register new user (HIGH-4: check if auto-registration is allowed)
    if not OAUTH_AUTO_REGISTER:
        return None, False, "Account not found. Contact your administrator."

    # Generate a unique username from email or provider info
    base_username = email.split("@")[0] if email else f"{provider}_user"
    username = base_username
    counter = 1
    while User.query.filter_by(username=username).first():
        username = f"{base_username}{counter}"
        counter += 1

    new_user = User(
        username=username,
        email=email,
        password_hash=None,  # OIDC-only user
        auth_provider=provider,
        role="admin",  # Account owner
        email_verified_at=datetime.datetime.now(
            datetime.timezone.utc
        ),  # OIDC emails are pre-verified
    )
    db.session.add(new_user)
    db.session.flush()  # Get user.id

    # Create default database for new user
    db_name = f"db_{new_user.id}"
    new_db = Database(
        name=db_name,
        display_name="Personal",
        description="My bills and finances",
        owner_id=new_user.id,
    )
    db.session.add(new_db)
    db.session.flush()
    new_user.accessible_databases.append(new_db)

    # Link OAuth account
    new_link = OAuthAccount(
        user_id=new_user.id,
        provider=provider,
        provider_user_id=provider_user_id,
        provider_email=email,
        profile_data=json.dumps(profile_data) if profile_data else None,
    )
    db.session.add(new_link)
    db.session.commit()

    return new_user, True, None


def _complete_oauth_identity(
    provider,
    claims,
    state_payload,
    request_data,
    *,
    issue_link_session=True,
):
    """Resolve/link a verified provider identity and issue the normal session."""
    provider_user_id = claims.get("sub")
    if not isinstance(provider_user_id, str) or not provider_user_id.strip():
        return jsonify({"success": False, "error": "No subject in ID token"}), 502

    flow = state_payload.get("flow", "login")
    if flow == "confirm":
        user = db.session.get(User, state_payload.get("link_user_id"))
        identity = OAuthAccount.query.filter_by(provider=provider, provider_user_id=provider_user_id).first()
        auth_time = claims.get("auth_time")
        issued_at = state_payload.get("issued_at")
        purpose = state_payload.get("confirmation_purpose")
        if (provider != "oidc" or not user or not identity or identity.user_id != user.id
                or purpose not in _SECURITY_PURPOSES
                or state_payload.get("confirmation_identity") != _security_identity(user)
                or type(auth_time) not in (int, float) or type(issued_at) not in (int, float)
                or not issued_at - 30 <= auth_time <= datetime.datetime.now(datetime.timezone.utc).timestamp() + 30):
            return jsonify({"success": False, "error": "Fresh sign-in to the existing linked account is required"}), 400
        return _issue_security_confirmation(user, purpose)
    if flow not in ("login", "link"):
        return jsonify({"success": False, "error": "Invalid OAuth flow"}), 400

    existing_identity = OAuthAccount.query.filter_by(
        provider=provider, provider_user_id=provider_user_id
    ).first()
    skip_email_check = False
    if provider == "oidc":
        from config import OAUTH_OIDC_SKIP_EMAIL_VERIFICATION

        skip_email_check = OAUTH_OIDC_SKIP_EMAIL_VERIFICATION

    if (
        not skip_email_check
        and not existing_identity
        and claims.get("email") is not None
    ):
        email_verified_claim = claims.get("email_verified")
        is_email_verified = False
        if isinstance(email_verified_claim, bool):
            is_email_verified = email_verified_claim
        elif isinstance(email_verified_claim, int):
            is_email_verified = email_verified_claim == 1
        elif isinstance(email_verified_claim, str):
            is_email_verified = email_verified_claim.strip().lower() in (
                "true",
                "1",
                "yes",
            )
        if not is_email_verified:
            return jsonify(
                {"success": False, "error": "Provider email is not verified"}
            ), 401

    if provider == "google" and not existing_identity:
        candidate_email = claims.get("email")
        email_is_valid = isinstance(candidate_email, str) and validate_email(
            candidate_email
        )[0]
        google_controls_email = bool(
            email_is_valid
            and (
                candidate_email.strip().lower().endswith("@gmail.com")
                or (
                    isinstance(claims.get("hd"), str)
                    and bool(claims.get("hd").strip())
                )
            )
        )
        if claims.get("email_verified") is not True or not google_controls_email:
            return jsonify(
                {
                    "success": False,
                    "error": "Google email cannot be used to create or link this account",
                }
            ), 401

    email = claims.get("email")

    email = email.strip().lower() if email else None
    profile_data = {
        "name": claims.get("name"),
        "given_name": claims.get("given_name"),
        "family_name": claims.get("family_name"),
        "picture": claims.get("picture"),
    }

    if flow == "link":
        link_user_id = state_payload.get("link_user_id")
        link_user = db.session.get(User, link_user_id) if link_user_id else None
        if not link_user:
            return jsonify({"success": False, "error": "Invalid link session"}), 400

        existing_provider_link = OAuthAccount.query.filter_by(
            provider=provider, provider_user_id=provider_user_id
        ).first()
        if existing_provider_link and existing_provider_link.user_id != link_user.id:
            return jsonify(
                {
                    "success": False,
                    "error": "This social account is already linked to another user",
                }
            ), 409

        account_for_user_provider = OAuthAccount.query.filter_by(
            user_id=link_user.id, provider=provider
        ).first()
        if account_for_user_provider:
            account_for_user_provider.provider_user_id = provider_user_id
            account_for_user_provider.provider_email = email
            account_for_user_provider.profile_data = (
                json.dumps(profile_data) if profile_data else None
            )
        else:
            db.session.add(
                OAuthAccount(
                    user_id=link_user.id,
                    provider=provider,
                    provider_user_id=provider_user_id,
                    provider_email=email,
                    profile_data=json.dumps(profile_data) if profile_data else None,
                )
            )
        db.session.commit()
        user = link_user
        is_new_user = False
        if not issue_link_session:
            return jsonify({"success": True, "data": {"linked": True}})
    else:
        user, is_new_user, error = _resolve_oauth_user(
            provider, provider_user_id, email, profile_data
        )
        if error:
            return jsonify({"success": False, "error": error}), 409
        if not user:
            return jsonify({"success": False, "error": "Failed to resolve user"}), 500

    if flow != "link" and user.twofa_config and user.twofa_config.is_enabled:
        session_token = secrets.token_urlsafe(32)
        session_hash = hashlib.sha256(session_token.encode()).hexdigest()

        challenge = TwoFAChallenge(
            user_id=user.id,
            token_hash=session_hash,
            challenge_type="pending",
            expires_at=_naive_utcnow() + datetime.timedelta(minutes=10),
        )
        db.session.add(challenge)
        db.session.commit()

        methods = []
        if user.twofa_config.email_otp_enabled:
            methods.append("email_otp")
        if user.twofa_config.passkey_enabled:
            methods.append("passkey")
        methods.append("recovery")

        return jsonify(
            {
                "success": False,
                "twofa_required": True,
                "twofa_session_token": session_token,
                "twofa_methods": methods,
            }
        ), 403

    if flow != "link" and _record_login_if_due(user):
        db.session.commit()

    access_token = create_access_token(user.id, user.role)
    refresh_token = create_refresh_token(user.id, request_data.get("device_info"))
    databases = [
        {"id": database.id, "name": database.name, "display_name": database.display_name}
        for database in user.accessible_databases
    ]

    response = jsonify(
        {
            "success": True,
            "data": {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_in": int(JWT_ACCESS_TOKEN_EXPIRES.total_seconds()),
                "token_type": "Bearer",  # nosec B105
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "role": user.role,
                    "is_account_owner": user.is_account_owner if is_saas() else user.role == "admin",
                    "is_new_user": is_new_user,
                    "currency": user.currency,
                },
                "databases": databases,
            },
        }
    )
    return _set_refresh_cookie(response, refresh_token)


@api_v2_bp.route("/auth/oauth/providers", methods=["GET"])
def oauth_list_providers():
    """List enabled OAuth/OIDC providers with display names and icons."""
    enabled = get_enabled_oauth_providers()
    providers = []
    for p in enabled:
        cfg = OAUTH_PROVIDER_PUBLIC_INFO[p]
        providers.append(
            {
                "id": p,
                "display_name": cfg["display_name"],
                "icon": cfg["icon"],
            }
        )
    return jsonify({"success": True, "data": providers})


def _oauth_link_user_from_bearer(require_confirmation=True):
    """Resolve the authenticated user for an OAuth account-link operation."""
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return None, (
            jsonify(
                {
                    "success": False,
                    "error": "Authentication required for account linking",
                }
            ),
            401,
        )
    token = auth_header.removeprefix("Bearer ").strip()
    payload = verify_access_token(token) if token else None
    if not payload:
        return None, (
            jsonify({"success": False, "error": "Invalid or expired token"}),
            401,
        )
    if require_confirmation:
        user = db.session.get(User, payload["user_id"])
        error = _require_security_confirmation(user, "oauth_link")
        if error:
            return None, error
    return payload["user_id"], None


@api_v2_bp.route("/auth/oauth/<provider>/authorize", methods=["GET"])
@limiter.limit("20 per minute")
def oauth_authorize(provider):
    """Redirect browser to OIDC provider authorization URL (web flow)."""
    if provider not in get_enabled_oauth_providers():
        return jsonify(
            {"success": False, "error": f'Provider "{provider}" is not enabled'}
        ), 400

    flow = request.args.get("flow", "login")
    if flow not in ("login", "link", "confirm"):
        return jsonify({"success": False, "error": "Invalid OAuth flow"}), 400
    link_user_id = None
    if flow == "link":
        link_user_id, link_error = _oauth_link_user_from_bearer()
        if link_error:
            return link_error

    confirmation_purpose = None
    confirmation_identity = None
    if flow == "confirm":
        link_user_id, link_error = _oauth_link_user_from_bearer(require_confirmation=False)
        if link_error:
            return link_error
        confirmation_purpose = request.args.get("purpose")
        user = db.session.get(User, link_user_id)
        if (provider != "oidc" or confirmation_purpose not in _SECURITY_PURPOSES
                or not OAuthAccount.query.filter_by(user_id=link_user_id, provider=provider).first()):
            return jsonify({"success": False, "error": "Invalid confirmation provider or purpose"}), 400
        confirmation_identity = _security_identity(user)

    redirect_uri, redirect_error = _resolve_oauth_redirect_uri(
        request.args.get("redirect_uri")
    )
    if redirect_error:
        return redirect_error

    client_challenge = request.args.get("client_challenge")
    if client_challenge is not None and not re.fullmatch(r"[0-9a-f]{64}", client_challenge):
        return jsonify({"success": False, "error": "Invalid client challenge"}), 400
    if not redirect_uri.startswith(("https://", "http://")) and not client_challenge:
        return jsonify({"success": False, "error": "This callback requires an app-held verifier; update your mobile app"}), 400

    cfg = get_oauth_provider_config(provider)
    if not cfg:
        return jsonify(
            {"success": False, "error": "Provider configuration unavailable"}
        ), 502
    metadata = _get_oidc_metadata(provider)
    if not metadata:
        return jsonify(
            {"success": False, "error": "Failed to fetch provider configuration"}
        ), 502

    # Generate PKCE code verifier and challenge
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = hashlib.sha256(code_verifier.encode()).digest()
    import base64

    code_challenge_b64 = base64.urlsafe_b64encode(code_challenge).rstrip(b"=").decode()

    # Generate nonce for ID token validation (HIGH-2)
    id_token_nonce = secrets.token_hex(16)

    # Generate state token (includes nonce for later validation)
    state = _generate_oauth_state(
        provider,
        code_verifier,
        id_token_nonce,
        flow=flow,
        link_user_id=link_user_id,
        redirect_uri=redirect_uri,
        client_challenge=client_challenge,
        confirmation_purpose=confirmation_purpose,
        confirmation_identity=confirmation_identity,
    )

    # Build authorization URL
    auth_endpoint = metadata.get("authorization_endpoint")
    if not auth_endpoint:
        return jsonify(
            {"success": False, "error": "Provider missing authorization endpoint"}
        ), 502

    from urllib.parse import urlencode

    params = {
        "response_type": "code",
        "client_id": cfg["client_id"],
        "redirect_uri": redirect_uri,
        "scope": cfg["scopes"],
        "state": state,
        "code_challenge": code_challenge_b64,
        "code_challenge_method": "S256",
        "nonce": id_token_nonce,
    }

    # Apple requires form_post when requesting email/name scopes.
    if provider == "apple":
        params["response_mode"] = "form_post"
    if flow == "confirm":
        params.update(prompt="login", max_age="0")

    auth_url = f"{auth_endpoint}?{urlencode(params)}"
    return jsonify(
        {
            "success": True,
            "data": {
                "auth_url": auth_url,
                "state": state,
                "redirect_uri": redirect_uri,
            },
        }
    )


@api_v2_bp.route("/auth/oauth/google/native/start", methods=["POST"])
@limiter.limit("20 per minute")
def oauth_google_native_start():
    """Begin Android Credential Manager Sign in with Google."""
    if "google" not in get_enabled_oauth_providers():
        return jsonify(
            {"success": False, "error": 'Provider "google" is not enabled'}
        ), 400

    data = request.get_json(force=True, silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return jsonify({"success": False, "error": "Invalid request body"}), 400
    flow = data.get("flow", "login")
    if flow not in ("login", "link"):
        return jsonify({"success": False, "error": "Invalid OAuth flow"}), 400

    link_user_id = None
    if flow == "link":
        link_user_id, link_error = _oauth_link_user_from_bearer()
        if link_error:
            return link_error

    cfg = get_oauth_provider_config("google")
    if not cfg or not cfg.get("client_id"):
        return jsonify(
            {"success": False, "error": "Provider configuration unavailable"}
        ), 502

    id_token_nonce = secrets.token_urlsafe(32)
    state = _generate_oauth_state(
        "google",
        None,
        id_token_nonce,
        flow=flow,
        link_user_id=link_user_id,
        channel="native_google",
    )
    return jsonify(
        {
            "success": True,
            "data": {
                "client_id": cfg["client_id"],
                "nonce": id_token_nonce,
                "state": state,
            },
        }
    )


@api_v2_bp.route("/auth/oauth/google/native/callback", methods=["POST"])
@limiter.limit("20 per minute")
def oauth_google_native_callback():
    """Verify a Google ID token returned by Android Credential Manager."""
    if "google" not in get_enabled_oauth_providers():
        return jsonify(
            {"success": False, "error": 'Provider "google" is not enabled'}
        ), 400

    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "error": "Invalid request body"}), 400
    id_token = data.get("id_token")
    state = data.get("state")
    if (
        not isinstance(id_token, str)
        or not id_token
        or not isinstance(state, str)
        or not state
    ):
        return jsonify({"success": False, "error": "Missing ID token or state"}), 400

    state_payload = _decode_oauth_state(state)
    if not state_payload:
        return jsonify({"success": False, "error": "Invalid or expired state"}), 400
    if state_payload.get("provider") != "google":
        return jsonify({"success": False, "error": "State provider mismatch"}), 400
    if state_payload.get("channel") != "native_google":
        return jsonify({"success": False, "error": "State channel mismatch"}), 400

    flow = state_payload.get("flow")
    if flow not in ("login", "link"):
        return jsonify({"success": False, "error": "Invalid OAuth flow"}), 400
    if flow == "link":
        if state_payload.get("security_version") != 2:
            return jsonify({"success": False, "error": "Restart account linking"}), 400
        authenticated_user_id, link_error = _oauth_link_user_from_bearer(require_confirmation=False)
        if link_error:
            return link_error
        if authenticated_user_id != state_payload.get("link_user_id"):
            return jsonify({"success": False, "error": "Link session user mismatch"}), 401

    cfg = get_oauth_provider_config("google")
    if not cfg:
        return jsonify(
            {"success": False, "error": "Provider configuration unavailable"}
        ), 502
    metadata = _get_oidc_metadata("google")
    if not metadata:
        return jsonify(
            {"success": False, "error": "Failed to fetch provider configuration"}
        ), 502

    # Consume only after structural and link-user authentication checks. This
    # lets an HTTP client refresh an expired bearer and retry without turning a
    # valid link state into a replay, while retaining atomic one-time use.
    if not _consume_oauth_state(state_payload):
        return jsonify({"success": False, "error": "Invalid or expired state"}), 400

    claims, verification_error = _verify_oidc_id_token(
        "google", id_token, state_payload, cfg, metadata
    )
    if verification_error:
        return verification_error
    return _complete_oauth_identity(
        "google",
        claims,
        state_payload,
        data,
        issue_link_session=False,
    )


@api_v2_bp.route("/auth/oauth/<provider>/callback", methods=["POST"])
@limiter.limit("20 per minute")
def oauth_callback(provider):
    """Exchange authorization code for tokens and resolve user.

    Frontend sends: { code, state }
    Returns: JWT tokens or 2FA challenge.
    """
    if provider not in get_enabled_oauth_providers():
        return jsonify(
            {"success": False, "error": f'Provider "{provider}" is not enabled'}
        ), 400

    data = request.get_json(force=True, silent=True) or {}
    code = data.get("code")
    state = data.get("state")

    if not code or not state:
        return jsonify({"success": False, "error": "Missing code or state"}), 400

    # Resolve state first so account-link authentication can be checked before
    # the one-time transaction is consumed.
    state_payload = _decode_oauth_state(state)
    if not state_payload:
        return jsonify({"success": False, "error": "Invalid or expired state"}), 400

    if state_payload.get("provider") != provider:
        return jsonify({"success": False, "error": "State provider mismatch"}), 400
    if state_payload.get("channel") != "browser":
        return jsonify({"success": False, "error": "State channel mismatch"}), 400

    flow = state_payload.get("flow")
    if flow not in ("login", "link", "confirm"):
        return jsonify({"success": False, "error": "Invalid OAuth flow"}), 400
    if flow in ("link", "confirm"):
        if state_payload.get("security_version") != 2:
            return jsonify({"success": False, "error": "Restart account linking"}), 400
        authenticated_user_id, link_error = _oauth_link_user_from_bearer(require_confirmation=False)
        if link_error:
            return link_error
        if authenticated_user_id != state_payload.get("link_user_id"):
            return jsonify({"success": False, "error": "Link session user mismatch"}), 401

    redirect_uri, redirect_error = _resolve_oauth_redirect_uri(
        state_payload.get("redirect_uri")
    )
    if redirect_error:
        return redirect_error
    requested_redirect_uri = data.get("redirect_uri")
    if requested_redirect_uri and requested_redirect_uri != redirect_uri:
        return jsonify(
            {"success": False, "error": "Redirect URI does not match authorization request"}
        ), 400

    client_challenge = state_payload.get("client_challenge")
    if client_challenge or not redirect_uri.startswith(("https://", "http://")):
        verifier = data.get("client_verifier")
        if (not client_challenge or not isinstance(verifier, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", verifier)
                or not secrets.compare_digest(hashlib.sha256(verifier.encode()).hexdigest(), client_challenge)):
            return jsonify({"success": False, "error": "OAuth client proof is required"}), 400

    if not _consume_oauth_state(state_payload):
        return jsonify({"success": False, "error": "Invalid or expired state"}), 400

    code_verifier = state_payload.get("code_verifier")
    cfg = get_oauth_provider_config(provider)
    if not cfg:
        return jsonify(
            {"success": False, "error": "Provider configuration unavailable"}
        ), 502
    metadata = _get_oidc_metadata(provider)
    if not metadata:
        return jsonify(
            {"success": False, "error": "Failed to fetch provider configuration"}
        ), 502

    # Exchange code for tokens
    token_endpoint = metadata.get("token_endpoint")
    if not token_endpoint:
        return jsonify(
            {"success": False, "error": "Provider missing token endpoint"}
        ), 502

    import requests as http_requests

    token_data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": cfg["client_id"],
        "code_verifier": code_verifier,
    }
    token_request_kwargs = {"data": token_data}

    if provider == "apple":
        apple_client_secret = _generate_apple_client_secret()
        if not apple_client_secret:
            return jsonify(
                {"success": False, "error": "Apple OAuth is not fully configured"}
            ), 502
        token_data["client_secret"] = apple_client_secret
    else:
        token_auth_method = _resolve_token_auth_method(provider, cfg, metadata)
        if token_auth_method == "client_secret_basic":  # nosec B105 - OAuth auth method identifier.
            if not cfg.get("client_secret"):
                return jsonify(
                    {
                        "success": False,
                        "error": "Provider client secret is required for client_secret_basic",
                    }
                ), 502
            token_data.pop("client_id", None)
            token_request_kwargs["auth"] = (cfg["client_id"], cfg["client_secret"])
        elif token_auth_method == "client_secret_post":  # nosec B105 - OAuth auth method identifier.
            if cfg.get("client_secret"):
                token_data["client_secret"] = cfg["client_secret"]
        elif token_auth_method == "none":  # nosec B105 - OAuth public-client auth method identifier.
            pass
        else:
            return jsonify(
                {"success": False, "error": "Unsupported token auth method"}
            ), 502

    try:
        token_resp = http_requests.post(
            token_endpoint, timeout=10, **token_request_kwargs
        )
        token_resp.raise_for_status()
        token_json = token_resp.json()
    except Exception as e:
        logger.error(f"OAuth token exchange failed for {provider}: {e}")
        return jsonify(
            {"success": False, "error": "Failed to exchange authorization code"}
        ), 502

    id_token = token_json.get("id_token")
    if not id_token:
        return jsonify(
            {"success": False, "error": "No ID token in provider response"}
        ), 502

    claims, verification_error = _verify_oidc_id_token(
        provider, id_token, state_payload, cfg, metadata
    )
    if verification_error:
        return verification_error

    # Confirmation relies only on signed ID-token claims, never userinfo.
    if flow == "confirm":
        return _complete_oauth_identity(provider, claims, state_payload, data, issue_link_session=False)

    # For generic OIDC: use configurable claim names
    if provider == "oidc":
        from config import (
            OAUTH_OIDC_EMAIL_CLAIM,
            OAUTH_OIDC_USERNAME_CLAIM,
            OAUTH_OIDC_NAME_CLAIM,
        )

        # Map custom claim names to standard names used downstream
        if OAUTH_OIDC_EMAIL_CLAIM != "email" and claims.get(OAUTH_OIDC_EMAIL_CLAIM):
            claims.setdefault("email", claims[OAUTH_OIDC_EMAIL_CLAIM])
        if OAUTH_OIDC_USERNAME_CLAIM != "preferred_username" and claims.get(
            OAUTH_OIDC_USERNAME_CLAIM
        ):
            claims.setdefault("preferred_username", claims[OAUTH_OIDC_USERNAME_CLAIM])
        if OAUTH_OIDC_NAME_CLAIM != "name" and claims.get(OAUTH_OIDC_NAME_CLAIM):
            claims.setdefault("name", claims[OAUTH_OIDC_NAME_CLAIM])

    # Fetch userinfo if ID token lacks email (common with Authelia, some Keycloak configs)
    if not claims.get("email"):
        userinfo_endpoint = metadata.get("userinfo_endpoint")
        access_token = token_json.get("access_token")
        if userinfo_endpoint and access_token:
            try:
                import requests as http_requests

                userinfo_resp = http_requests.get(
                    userinfo_endpoint,
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=10,
                )
                userinfo_resp.raise_for_status()
                userinfo = userinfo_resp.json()
                # OIDC spec §5.3.2: userinfo sub MUST match ID token sub
                if userinfo.get("sub") != claims.get("sub"):
                    logger.warning("Userinfo sub mismatch for %s", provider)
                else:
                    # Merge userinfo into claims (ID token claims take precedence)
                    for key, value in userinfo.items():
                        claims.setdefault(key, value)
            except Exception as e:
                # Avoid logging provider responses or token-adjacent details from failed userinfo fetches.
                logger.warning(
                    "Failed to fetch userinfo for %s (%s)",
                    provider,
                    type(e).__name__,
                )

    return _complete_oauth_identity(
        provider,
        claims,
        state_payload,
        data,
        issue_link_session=False,
    )


@api_v2_bp.route("/auth/oauth/accounts", methods=["GET"])
@jwt_required
def oauth_list_accounts():
    """List the current user's linked OAuth provider accounts."""
    accounts = OAuthAccount.query.filter_by(user_id=g.jwt_user_id).all()
    return jsonify(
        {
            "success": True,
            "data": [
                {
                    "id": a.id,
                    "provider": a.provider,
                    "provider_email": a.provider_email,
                    "created_at": a.created_at.isoformat() if a.created_at else None,
                }
                for a in accounts
            ],
        }
    )


@api_v2_bp.route("/auth/oauth/<provider>", methods=["DELETE"])
@jwt_required
def oauth_unlink_provider(provider):
    """Unlink an OAuth provider from the current user's account."""
    user = db.session.get(User, g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    account = OAuthAccount.query.filter_by(
        user_id=g.jwt_user_id, provider=provider
    ).first()

    if not account:
        return jsonify(
            {"success": False, "error": f"No {provider} account linked"}
        ), 404

    # Prevent unlinking if user has no password (would lock them out)
    if not user.password_hash:
        other_accounts = OAuthAccount.query.filter(
            OAuthAccount.user_id == g.jwt_user_id, OAuthAccount.provider != provider
        ).count()
        if other_accounts == 0:
            return jsonify(
                {
                    "success": False,
                    "error": "Cannot unlink your only login method. Set a password first.",
                }
            ), 400

    db.session.delete(account)
    db.session.commit()

    return jsonify(
        {"success": True, "data": {"message": f"{provider} account unlinked"}}
    )


# ============ Two-Factor Authentication Routes ============


def _naive_utcnow():
    """Return current UTC time as a naive datetime (no tzinfo).

    PostgreSQL 'timestamp without time zone' columns store naive datetimes.
    psycopg3 converts timezone-aware datetimes to server-local time before
    storing, which causes expiry comparisons to break when the DB server
    is in a different timezone from UTC. Using naive UTC datetimes avoids
    this conversion.
    """
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _verify_2fa_session(token):
    """Verify a 2FA session token. Returns (challenge, error_response).

    Returns remaining attempts in error response to help clients show feedback (HIGH-1).
    Protection layers: max_attempts=5 per challenge, rate limiter 5/min per IP on verify endpoint.
    """
    if not token:
        return None, (
            jsonify({"success": False, "error": "Missing 2FA session token"}),
            400,
        )

    token_hash = hashlib.sha256(token.encode()).hexdigest()
    challenge = TwoFAChallenge.query.filter_by(token_hash=token_hash).first()

    if not challenge:
        return None, (
            jsonify({"success": False, "error": "Invalid or expired 2FA session"}),
            401,
        )

    if challenge.is_expired:
        return None, (
            jsonify(
                {"success": False, "error": "2FA session expired. Please log in again."}
            ),
            401,
        )

    if challenge.used:
        return None, (
            jsonify({"success": False, "error": "2FA session already used"}),
            401,
        )

    if challenge.attempts >= challenge.max_attempts:
        return None, (
            jsonify(
                {
                    "success": False,
                    "error": "Too many failed attempts. Please log in again.",
                    "locked": True,
                }
            ),
            429,
        )

    return challenge, None


@api_v2_bp.route("/auth/2fa/status", methods=["GET"])
@jwt_required
def twofa_status():
    """Get the current user's 2FA configuration status."""
    user = db.session.get(User, g.jwt_user_id)
    config = user.twofa_config

    passkeys = []
    if config and config.passkey_enabled:
        creds = WebAuthnCredential.query.filter_by(user_id=g.jwt_user_id).all()
        passkeys = [
            {
                "id": c.id,
                "device_name": c.device_name,
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "last_used_at": c.last_used_at.isoformat() if c.last_used_at else None,
            }
            for c in creds
        ]

    return jsonify(
        {
            "success": True,
            "data": {
                "enabled": config.is_enabled if config else False,
                "email_otp_enabled": config.email_otp_enabled if config else False,
                "passkey_enabled": config.passkey_enabled if config else False,
                "passkeys": passkeys,
                "has_recovery_codes": bool(config.recovery_codes_hash)
                if config
                else False,
            },
        }
    )


@api_v2_bp.route("/auth/2fa/setup/email", methods=["POST"])
@jwt_required
@limiter.limit("10 per minute")
def twofa_setup_email():
    """Enable email OTP 2FA - sends a test code to verify email works."""
    user = db.session.get(User, g.jwt_user_id)
    if not user.email:
        return jsonify(
            {
                "success": False,
                "error": "You must have an email address to enable email OTP",
            }
        ), 400

    # Generate a 6-digit code using cryptographic randomness (CRITICAL-2)
    code = str(secrets.randbelow(900000) + 100000)
    code_hash = generate_password_hash(code)

    # Store as a challenge
    session_token = secrets.token_urlsafe(32)
    session_hash = hashlib.sha256(session_token.encode()).hexdigest()

    challenge = TwoFAChallenge(
        user_id=user.id,
        token_hash=session_hash,
        challenge_type="email_otp_setup",
        otp_code_hash=code_hash,
        expires_at=_naive_utcnow() + datetime.timedelta(minutes=10),
    )
    db.session.add(challenge)
    db.session.commit()

    # Send the code via email
    from services.email import send_2fa_code_email

    sent = send_2fa_code_email(user.email, code, user.username)
    if not sent:
        return jsonify(
            {
                "success": False,
                "error": "Failed to send verification code. Check email configuration.",
            }
        ), 502

    return jsonify(
        {
            "success": True,
            "data": {
                "message": "Verification code sent to your email",
                "setup_token": session_token,
            },
        }
    )


@api_v2_bp.route("/auth/2fa/setup/email/confirm", methods=["POST"])
@jwt_required
@limiter.limit("5 per minute")
def twofa_setup_email_confirm():
    """Confirm email OTP setup with the test code."""
    data = request.get_json(force=True, silent=True) or {}
    setup_token = data.get("setup_token")
    code = data.get("code")

    if not setup_token or not code:
        return jsonify({"success": False, "error": "Missing setup_token or code"}), 400

    challenge, err = _verify_2fa_session(setup_token)
    if err:
        return err

    if challenge.user_id != g.jwt_user_id:
        return jsonify({"success": False, "error": "Invalid session"}), 403

    if challenge.challenge_type != "email_otp_setup":
        return jsonify({"success": False, "error": "Invalid challenge type"}), 400

    # Verify code
    from werkzeug.security import check_password_hash as check_hash

    if not check_hash(challenge.otp_code_hash, code):
        challenge.attempts += 1
        db.session.commit()
        return jsonify({"success": False, "error": "Invalid verification code"}), 400

    # Mark challenge as used
    challenge.used = True

    # Enable email OTP for this user
    config = TwoFAConfig.query.filter_by(user_id=g.jwt_user_id).first()
    if not config:
        config = TwoFAConfig(user_id=g.jwt_user_id)
        db.session.add(config)
    config.email_otp_enabled = True
    db.session.commit()

    # Generate recovery codes if not already present
    recovery_codes = None
    if not config.recovery_codes_hash:
        recovery_codes = _generate_recovery_codes(config)

    return jsonify(
        {
            "success": True,
            "data": {
                "message": "Email OTP 2FA enabled successfully",
                "recovery_codes": recovery_codes,
            },
        }
    )


def _generate_recovery_codes(twofa_config, count=10):
    """Generate and store recovery codes. Returns plaintext codes (show once)."""
    codes = [secrets.token_hex(4).upper() for _ in range(count)]  # 8-char hex codes
    hashes = [generate_password_hash(c) for c in codes]
    twofa_config.recovery_codes_hash = json.dumps(hashes)
    db.session.commit()
    return codes


@api_v2_bp.route("/auth/2fa/recovery-codes", methods=["POST"])
@jwt_required
def twofa_get_recovery_codes():
    """Regenerate recovery codes. Old codes are invalidated."""
    error = _require_security_confirmation(db.session.get(User, g.jwt_user_id), "recovery_codes")
    if error:
        return error
    config = TwoFAConfig.query.filter_by(user_id=g.jwt_user_id).first()
    if not config or not config.is_enabled:
        return jsonify({"success": False, "error": "2FA is not enabled"}), 400

    codes = _generate_recovery_codes(config)
    return jsonify({"success": True, "data": {"recovery_codes": codes}})


def _webauthn_credential_descriptor(credential):
    """Build a WebAuthn descriptor for a stored credential.

    Stored transports are plain strings; py_webauthn needs AuthenticatorTransport
    values, and unknown strings are dropped.
    """
    import base64
    from webauthn.helpers.structs import AuthenticatorTransport, PublicKeyCredentialDescriptor

    raw_transports = json.loads(credential.transports) if credential.transports else []
    valid_transport_values = {t.value for t in AuthenticatorTransport}
    return PublicKeyCredentialDescriptor(
        id=base64.urlsafe_b64decode(credential.credential_id + "=="),
        transports=[
            AuthenticatorTransport(transport)
            for transport in raw_transports
            if transport in valid_transport_values
        ],
    )


@api_v2_bp.route("/auth/2fa/setup/passkey/options", methods=["POST"])
@jwt_required
def twofa_passkey_registration_options():
    """Get WebAuthn registration options for adding a passkey."""
    if not ENABLE_PASSKEYS:
        return jsonify({"success": False, "error": "Passkeys are not enabled"}), 400
    error = _require_security_confirmation(db.session.get(User, g.jwt_user_id), "passkey_add")
    if error:
        return error

    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (
        AuthenticatorSelectionCriteria,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    user = db.session.get(User, g.jwt_user_id)

    # Get existing credentials to exclude
    existing_creds = WebAuthnCredential.query.filter_by(user_id=g.jwt_user_id).all()
    exclude_creds = [_webauthn_credential_descriptor(c) for c in existing_creds]

    options = generate_registration_options(
        rp_id=WEBAUTHN_RP_ID,
        rp_name=WEBAUTHN_RP_NAME,
        user_id=str(user.id).encode(),
        user_name=user.username,
        user_display_name=user.username,
        exclude_credentials=exclude_creds,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
    )

    # Store challenge in session for verification
    options_json = json.loads(options_to_json(options))

    # Store the challenge
    session_token = secrets.token_urlsafe(32)
    session_hash = hashlib.sha256(session_token.encode()).hexdigest()
    challenge_b64 = options_json["challenge"]

    twofa_challenge = TwoFAChallenge(
        user_id=user.id,
        token_hash=session_hash,
        challenge_type="passkey_enroll_v2",
        otp_code_hash=challenge_b64,  # Store the challenge for verification
        expires_at=_naive_utcnow() + datetime.timedelta(minutes=5),
    )
    db.session.add(twofa_challenge)
    db.session.commit()

    return jsonify(
        {
            "success": True,
            "data": {
                "options": options_json,
                "registration_token": session_token,
            },
        }
    )


@api_v2_bp.route("/auth/2fa/setup/passkey/register", methods=["POST"])
@jwt_required
def twofa_passkey_register():
    """Complete passkey registration with the attestation response."""
    if not ENABLE_PASSKEYS:
        return jsonify({"success": False, "error": "Passkeys are not enabled"}), 400

    from webauthn import verify_registration_response
    from webauthn.helpers.structs import (
        AuthenticatorAttestationResponse,
        RegistrationCredential,
    )
    import base64

    data = request.get_json(force=True, silent=True) or {}
    registration_token = data.get("registration_token")
    credential = data.get("credential")
    device_name = data.get("device_name", "Security Key")

    if not registration_token or not credential:
        return jsonify(
            {"success": False, "error": "Missing registration_token or credential"}
        ), 400

    challenge, err = _verify_2fa_session(registration_token)
    if err:
        return err

    if (
        challenge.user_id != g.jwt_user_id
        or challenge.challenge_type != "passkey_enroll_v2"
    ):
        return jsonify({"success": False, "error": "Invalid registration session"}), 403

    expected_challenge = base64.urlsafe_b64decode(challenge.otp_code_hash + "==")

    try:
        if not isinstance(credential, dict):
            raise ValueError("invalid credential payload")

        credential_payload = {
            "id": credential.get("id"),
            "rawId": credential.get("rawId"),
            "type": credential.get("type"),
            "response": {
                "clientDataJSON": credential.get("response", {}).get("clientDataJSON")
                if isinstance(credential.get("response"), dict)
                else None,
                "attestationObject": credential.get("response", {}).get(
                    "attestationObject"
                )
                if isinstance(credential.get("response"), dict)
                else None,
            },
        }

        payload_json = json.dumps(credential_payload)
        if hasattr(RegistrationCredential, "parse_raw"):
            registration = RegistrationCredential.parse_raw(payload_json)
        elif hasattr(RegistrationCredential, "model_validate_json"):
            registration = RegistrationCredential.model_validate_json(payload_json)
        else:
            # Older webauthn versions use snake_case constructor args.
            def _decode_b64url(value):
                if not value:
                    return b""
                padded = value + "=" * ((4 - (len(value) % 4)) % 4)
                return base64.urlsafe_b64decode(padded)

            attestation_response = AuthenticatorAttestationResponse(
                client_data_json=_decode_b64url(
                    credential_payload.get("response", {}).get("clientDataJSON")
                ),
                attestation_object=_decode_b64url(
                    credential_payload.get("response", {}).get("attestationObject")
                ),
                transports=(credential.get("response", {}).get("transports") or [])
                if isinstance(credential.get("response"), dict)
                else [],
            )

            registration = RegistrationCredential(
                id=credential_payload.get("id"),
                raw_id=_decode_b64url(credential_payload.get("rawId")),
                type=credential_payload.get("type"),
                response=attestation_response,
            )

        verification = verify_registration_response(
            credential=registration,
            expected_challenge=expected_challenge,
            expected_rp_id=WEBAUTHN_RP_ID,
            expected_origin=WEBAUTHN_EXPECTED_ORIGINS,
        )
    except Exception as e:
        logger.error(f"Passkey registration verification failed: {e}")
        error_text = str(e).lower()
        if "origin" in error_text:
            message = "Passkey origin mismatch. Check WEBAUTHN_ORIGIN and WEBAUTHN_ANDROID_ORIGINS."
        elif "rp id" in error_text or "rp_id" in error_text:
            message = "Passkey RP ID mismatch. Check WEBAUTHN_RP_ID."
        elif "challenge" in error_text:
            message = "Passkey challenge expired. Please try again."
        elif (
            "validation" in error_text
            or "field required" in error_text
            or "invalid credential payload" in error_text
        ):
            message = "Passkey payload was invalid. Try updating browser/password-manager and retry."
        else:
            message = "Passkey registration failed"
        return jsonify({"success": False, "error": message}), 400

    # Store the credential
    cred_id_b64 = (
        base64.urlsafe_b64encode(verification.credential_id).rstrip(b"=").decode()
    )
    pub_key_b64 = (
        base64.urlsafe_b64encode(verification.credential_public_key)
        .rstrip(b"=")
        .decode()
    )

    webauthn_cred = WebAuthnCredential(
        user_id=g.jwt_user_id,
        credential_id=cred_id_b64,
        public_key=pub_key_b64,
        sign_count=verification.sign_count,
        device_name=device_name,
        transports=json.dumps(credential.get("response", {}).get("transports", []))
        if isinstance(credential, dict)
        else None,
    )
    db.session.add(webauthn_cred)

    # Enable passkey 2FA
    config = TwoFAConfig.query.filter_by(user_id=g.jwt_user_id).first()
    if not config:
        config = TwoFAConfig(user_id=g.jwt_user_id)
        db.session.add(config)
    config.passkey_enabled = True

    # Mark challenge as used
    challenge.used = True
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(
            {"success": False, "error": "This passkey is already registered"}
        ), 409

    # Generate recovery codes if not already present
    recovery_codes = None
    if not config.recovery_codes_hash:
        recovery_codes = _generate_recovery_codes(config)

    return jsonify(
        {
            "success": True,
            "data": {
                "message": "Passkey registered successfully",
                "credential_id": webauthn_cred.id,
                "device_name": device_name,
                "recovery_codes": recovery_codes,
            },
        }
    )


@api_v2_bp.route("/auth/2fa/setup/passkeys", methods=["GET"])
@jwt_required
def twofa_list_passkeys():
    """List registered passkeys for the current user."""
    creds = WebAuthnCredential.query.filter_by(user_id=g.jwt_user_id).all()
    return jsonify(
        {
            "success": True,
            "data": [
                {
                    "id": c.id,
                    "device_name": c.device_name,
                    "created_at": c.created_at.isoformat() if c.created_at else None,
                    "last_used_at": c.last_used_at.isoformat()
                    if c.last_used_at
                    else None,
                }
                for c in creds
            ],
        }
    )


@api_v2_bp.route("/auth/2fa/setup/passkey/<int:passkey_id>", methods=["DELETE"])
@jwt_required
@limiter.limit("5 per minute")
def twofa_delete_passkey(passkey_id):
    """Remove a registered passkey. Requires password or email OTP confirmation (HIGH-5)."""
    data = request.get_json(force=True, silent=True) or {}
    password = data.get("password")
    confirmation_code = data.get("confirmation_code")

    user = db.session.get(User, g.jwt_user_id)

    # Require confirmation before deleting a passkey
    if user.password_hash:
        if not password:
            return jsonify(
                {"success": False, "error": "Password required to delete passkey"}
            ), 400
        if not user.check_password(password):
            return jsonify({"success": False, "error": "Invalid password"}), 401
    else:
        # OIDC-only users: require email OTP
        if not confirmation_code:
            return jsonify(
                {
                    "success": False,
                    "error": "Email confirmation code required to delete passkey",
                    "requires_email_confirmation": True,
                }
            ), 400
        # Verify against most recent disable challenge (reuses disable_2fa_confirm type)
        confirm_challenge = (
            TwoFAChallenge.query.filter_by(
                user_id=g.jwt_user_id,
                challenge_type="disable_2fa_confirm",
            )
            .order_by(TwoFAChallenge.created_at.desc())
            .first()
        )

        if not confirm_challenge or not confirm_challenge.is_valid:
            return jsonify(
                {"success": False, "error": "Invalid or expired confirmation code"}
            ), 401

        from werkzeug.security import check_password_hash as check_hash

        if not check_hash(confirm_challenge.otp_code_hash, confirmation_code):
            confirm_challenge.attempts += 1
            db.session.commit()
            return jsonify(
                {"success": False, "error": "Invalid confirmation code"}
            ), 401

        confirm_challenge.used = True

    cred = WebAuthnCredential.query.filter_by(
        id=passkey_id, user_id=g.jwt_user_id
    ).first()
    if not cred:
        return jsonify({"success": False, "error": "Passkey not found"}), 404

    db.session.delete(cred)

    # If no more passkeys, disable passkey 2FA
    remaining = WebAuthnCredential.query.filter_by(user_id=g.jwt_user_id).count()
    if remaining == 0:
        config = TwoFAConfig.query.filter_by(user_id=g.jwt_user_id).first()
        if config:
            config.passkey_enabled = False
        TwoFAChallenge.query.filter_by(
            user_id=g.jwt_user_id, challenge_type="passkey"
        ).delete(synchronize_session=False)

    db.session.commit()
    return jsonify({"success": True, "data": {"message": "Passkey removed"}})


@api_v2_bp.route("/auth/2fa/disable", methods=["POST"])
@jwt_required
@limiter.limit("5 per minute")
def twofa_disable():
    """Disable all 2FA for the current user. Requires password or email OTP confirmation."""
    data = request.get_json(force=True, silent=True) or {}
    password = data.get("password")
    confirmation_code = data.get("confirmation_code")

    user = db.session.get(User, g.jwt_user_id)

    # Require password for local auth users
    if user.password_hash:
        if not password:
            return jsonify(
                {"success": False, "error": "Password required to disable 2FA"}
            ), 400
        if not user.check_password(password):
            return jsonify({"success": False, "error": "Invalid password"}), 401
    else:
        # OIDC-only users: require email OTP confirmation (CRITICAL-4)
        if not confirmation_code:
            return jsonify(
                {
                    "success": False,
                    "error": "Email confirmation code required to disable 2FA",
                    "requires_email_confirmation": True,
                }
            ), 400

        # Verify the confirmation code against the most recent disable challenge
        disable_challenge = (
            TwoFAChallenge.query.filter_by(
                user_id=g.jwt_user_id,
                challenge_type="disable_2fa_confirm",
            )
            .order_by(TwoFAChallenge.created_at.desc())
            .first()
        )

        if not disable_challenge or not disable_challenge.is_valid:
            return jsonify(
                {
                    "success": False,
                    "error": "Invalid or expired confirmation code. Request a new one.",
                }
            ), 401

        from werkzeug.security import check_password_hash as check_hash

        if not check_hash(disable_challenge.otp_code_hash, confirmation_code):
            disable_challenge.attempts += 1
            db.session.commit()
            return jsonify(
                {"success": False, "error": "Invalid confirmation code"}
            ), 401

        disable_challenge.used = True

    config = TwoFAConfig.query.filter_by(user_id=g.jwt_user_id).first()
    if config:
        config.email_otp_enabled = False
        config.passkey_enabled = False
        config.recovery_codes_hash = None

    # Remove all passkeys
    WebAuthnCredential.query.filter_by(user_id=g.jwt_user_id).delete()
    # Remove all pending challenges
    TwoFAChallenge.query.filter_by(user_id=g.jwt_user_id).delete()

    db.session.commit()
    return jsonify({"success": True, "data": {"message": "2FA disabled successfully"}})


@api_v2_bp.route("/auth/2fa/disable/send-code", methods=["POST"])
@jwt_required
@limiter.limit("5 per minute")
def twofa_disable_send_code():
    """Send email confirmation code for OIDC-only users to disable 2FA."""
    user = db.session.get(User, g.jwt_user_id)

    if user.password_hash:
        return jsonify(
            {"success": False, "error": "Use password confirmation instead"}
        ), 400

    if not user.email:
        return jsonify({"success": False, "error": "No email address on account"}), 400

    # Generate and send code
    code = str(secrets.randbelow(900000) + 100000)
    code_hash = generate_password_hash(code)

    session_token = secrets.token_urlsafe(32)
    session_hash = hashlib.sha256(session_token.encode()).hexdigest()

    challenge = TwoFAChallenge(
        user_id=user.id,
        token_hash=session_hash,
        challenge_type="disable_2fa_confirm",
        otp_code_hash=code_hash,
        expires_at=_naive_utcnow() + datetime.timedelta(minutes=10),
    )
    db.session.add(challenge)
    db.session.commit()

    from services.email import send_2fa_code_email

    sent = send_2fa_code_email(user.email, code, user.username)
    if not sent:
        return jsonify(
            {"success": False, "error": "Failed to send confirmation code"}
        ), 502

    return jsonify(
        {"success": True, "data": {"message": "Confirmation code sent to your email"}}
    )


@api_v2_bp.route("/auth/2fa/challenge", methods=["POST"])
@limiter.limit("10 per minute")
def twofa_challenge():
    """Request a 2FA challenge. Sends email OTP if email_otp method is requested."""
    data = request.get_json(force=True, silent=True) or {}
    session_token = data.get("session_token")
    method = data.get("method", "email_otp")

    challenge, err = _verify_2fa_session(session_token)
    if err:
        return err

    user = db.session.get(User, challenge.user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    twofa_config = user.twofa_config
    if method == "email_otp" and (
        not twofa_config or not twofa_config.email_otp_enabled
    ):
        return jsonify({"success": False, "error": "Email OTP is not enabled"}), 400
    if method == "passkey" and (
        not twofa_config or not twofa_config.passkey_enabled
    ):
        return jsonify({"success": False, "error": "Passkey 2FA is not enabled"}), 400

    if method == "email_otp":
        if not user.email:
            return jsonify(
                {"success": False, "error": "No email address configured"}
            ), 400

        # Generate 6-digit code using cryptographic randomness (CRITICAL-2)
        code = str(secrets.randbelow(900000) + 100000)
        challenge.otp_code_hash = generate_password_hash(code)
        challenge.challenge_type = "email_otp"
        db.session.commit()

        from services.email import send_2fa_code_email

        sent = send_2fa_code_email(user.email, code, user.username)
        if not sent:
            return jsonify(
                {"success": False, "error": "Failed to send verification code"}
            ), 502

        return jsonify(
            {
                "success": True,
                "data": {"message": "Verification code sent to your email"},
            }
        )

    elif method == "passkey":
        return jsonify({"success": True, "data": {"message": "Use passkey to verify"}})

    return jsonify({"success": False, "error": f"Unknown 2FA method: {method}"}), 400


@api_v2_bp.route("/auth/2fa/verify/passkey/options", methods=["POST"])
@limiter.limit("10 per minute")
def twofa_passkey_auth_options():
    """Get WebAuthn authentication options for 2FA passkey verification."""
    if not ENABLE_PASSKEYS:
        return jsonify({"success": False, "error": "Passkeys are not enabled"}), 400

    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import UserVerificationRequirement

    data = request.get_json(force=True, silent=True) or {}
    session_token = data.get("session_token")

    challenge, err = _verify_2fa_session(session_token)
    if err:
        return err

    twofa_config = TwoFAConfig.query.filter_by(user_id=challenge.user_id).first()
    if not twofa_config or not twofa_config.passkey_enabled:
        return jsonify({"success": False, "error": "Passkey 2FA is not enabled"}), 400

    # Get user's passkeys
    creds = WebAuthnCredential.query.filter_by(user_id=challenge.user_id).all()
    if not creds:
        return jsonify({"success": False, "error": "No passkeys registered"}), 400

    allow_creds = [_webauthn_credential_descriptor(c) for c in creds]

    options = generate_authentication_options(
        rp_id=WEBAUTHN_RP_ID,
        allow_credentials=allow_creds,
        user_verification=UserVerificationRequirement.PREFERRED,
    )

    options_json = json.loads(options_to_json(options))

    # Store the challenge for verification
    challenge.otp_code_hash = options_json["challenge"]
    challenge.challenge_type = "passkey"
    db.session.commit()

    return jsonify({"success": True, "data": {"options": options_json}})


@api_v2_bp.route("/auth/2fa/verify", methods=["POST"])
@limiter.limit("5 per minute")
def twofa_verify():
    """Verify a 2FA challenge. On success, issues JWT tokens.

    Accepts: { session_token, method, code/credential/recovery_code }
    """
    data = request.get_json(force=True, silent=True) or {}
    session_token = data.get("session_token")
    method = data.get("method", "email_otp")

    challenge, err = _verify_2fa_session(session_token)
    if err:
        return err

    user = db.session.get(User, challenge.user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    twofa_config = user.twofa_config
    method_enabled = {
        "email_otp": bool(twofa_config and twofa_config.email_otp_enabled),
        "passkey": bool(twofa_config and twofa_config.passkey_enabled),
        "recovery": bool(twofa_config and twofa_config.is_enabled),
    }
    if method in method_enabled and not method_enabled[method]:
        return jsonify({"success": False, "error": "2FA method is not enabled"}), 400

    verified = False

    if method == "email_otp":
        code = data.get("code")
        if not code or not challenge.otp_code_hash:
            challenge.attempts += 1
            db.session.commit()
            return jsonify(
                {"success": False, "error": "Missing verification code"}
            ), 400

        from werkzeug.security import check_password_hash as check_hash

        if check_hash(challenge.otp_code_hash, code):
            verified = True
        else:
            challenge.attempts += 1
            db.session.commit()
            return jsonify(
                {"success": False, "error": "Invalid verification code"}
            ), 400

    elif method == "passkey":
        credential_data = data.get("credential")
        if not credential_data:
            return jsonify({"success": False, "error": "Missing credential"}), 400

        if not ENABLE_PASSKEYS:
            return jsonify({"success": False, "error": "Passkeys are not enabled"}), 400

        from webauthn import verify_authentication_response
        from webauthn.helpers.structs import (
            AuthenticationCredential,
            AuthenticatorAssertionResponse,
        )
        import base64

        expected_challenge = base64.urlsafe_b64decode(challenge.otp_code_hash + "==")

        # Find the matching credential
        cred_id_from_response = credential_data.get("id", "")
        stored_cred = WebAuthnCredential.query.filter_by(
            user_id=challenge.user_id, credential_id=cred_id_from_response
        ).first()

        if not stored_cred:
            challenge.attempts += 1
            db.session.commit()
            return jsonify({"success": False, "error": "Unrecognized credential"}), 400

        try:
            if not isinstance(credential_data, dict):
                raise ValueError("invalid credential payload")

            payload_json = json.dumps(credential_data)
            if hasattr(AuthenticationCredential, "parse_raw"):
                auth_credential = AuthenticationCredential.parse_raw(payload_json)
            elif hasattr(AuthenticationCredential, "model_validate_json"):
                auth_credential = AuthenticationCredential.model_validate_json(
                    payload_json
                )
            else:

                def _decode_b64url(value):
                    if not value:
                        return b""
                    padded = value + "=" * ((4 - (len(value) % 4)) % 4)
                    return base64.urlsafe_b64decode(padded)

                response_data = credential_data.get("response", {})
                if not isinstance(response_data, dict):
                    raise ValueError("invalid credential response payload")

                assertion_response = AuthenticatorAssertionResponse(
                    client_data_json=_decode_b64url(
                        response_data.get("clientDataJSON")
                    ),
                    authenticator_data=_decode_b64url(
                        response_data.get("authenticatorData")
                    ),
                    signature=_decode_b64url(response_data.get("signature")),
                    user_handle=(
                        _decode_b64url(response_data.get("userHandle"))
                        if response_data.get("userHandle")
                        else None
                    ),
                )

                auth_credential = AuthenticationCredential(
                    id=credential_data.get("id", ""),
                    raw_id=_decode_b64url(credential_data.get("rawId")),
                    type=credential_data.get("type", "public-key"),
                    response=assertion_response,
                )

            verification = verify_authentication_response(
                credential=auth_credential,
                expected_challenge=expected_challenge,
                expected_rp_id=WEBAUTHN_RP_ID,
                expected_origin=WEBAUTHN_EXPECTED_ORIGINS,
                credential_public_key=base64.urlsafe_b64decode(
                    stored_cred.public_key + "=="
                ),
                credential_current_sign_count=stored_cred.sign_count,
            )
            stored_cred.sign_count = verification.new_sign_count
            stored_cred.last_used_at = datetime.datetime.now(datetime.timezone.utc)
            verified = True
        except Exception as e:
            logger.error(f"Passkey verification failed: {e}")
            error_text = str(e).lower()
            if "origin" in error_text:
                message = "Passkey origin mismatch. Check WEBAUTHN_ORIGIN and WEBAUTHN_ANDROID_ORIGINS."
            elif "rp id" in error_text or "rp_id" in error_text:
                message = "Passkey RP ID mismatch. Check WEBAUTHN_RP_ID."
            elif "challenge" in error_text:
                message = "Passkey challenge expired. Please try again."
            elif "signature" in error_text:
                message = "Passkey signature verification failed. Try re-registering your passkey."
            elif "sign count" in error_text:
                message = "Passkey sign count check failed. Try re-registering your passkey."
            elif (
                "malformed" in error_text
                or "validation" in error_text
                or "field required" in error_text
                or "invalid credential payload" in error_text
            ):
                message = "Passkey payload was invalid. Try updating your app or password manager and retry."
            else:
                message = "Passkey verification failed"
            challenge.attempts += 1
            db.session.commit()
            return jsonify({"success": False, "error": message}), 400

    elif method == "recovery":
        recovery_code = data.get("recovery_code")
        if not recovery_code:
            return jsonify({"success": False, "error": "Missing recovery code"}), 400

        # Lock the TwoFAConfig row to prevent race condition (CRITICAL-3)
        config = (
            db.session.query(TwoFAConfig)
            .filter_by(user_id=challenge.user_id)
            .with_for_update()
            .first()
        )
        if not config or not config.recovery_codes_hash:
            return jsonify(
                {"success": False, "error": "No recovery codes available"}
            ), 400

        from werkzeug.security import check_password_hash as check_hash

        code_hashes = json.loads(config.recovery_codes_hash)
        matched_idx = None
        for idx, h in enumerate(code_hashes):
            if check_hash(h, recovery_code.upper()):
                matched_idx = idx
                break

        if matched_idx is not None:
            # Consume the recovery code (single-use) - row is locked, safe from races
            code_hashes.pop(matched_idx)
            config.recovery_codes_hash = json.dumps(code_hashes)
            verified = True
        else:
            challenge.attempts += 1
            db.session.commit()
            return jsonify({"success": False, "error": "Invalid recovery code"}), 400
    else:
        return jsonify(
            {"success": False, "error": f"Unknown 2FA method: {method}"}
        ), 400

    if not verified:
        return jsonify({"success": False, "error": "2FA verification failed"}), 401

    # Claim the challenge atomically. Concurrent successful verifiers lose the
    # conditional update and roll back any credential or recovery-code changes.
    claimed_challenge_id = db.session.execute(
        db.update(TwoFAChallenge)
        .where(
            TwoFAChallenge.id == challenge.id,
            TwoFAChallenge.used.is_(False),
            TwoFAChallenge.attempts < TwoFAChallenge.max_attempts,
            TwoFAChallenge.expires_at > _naive_utcnow(),
        )
        .values(used=True)
        .returning(TwoFAChallenge.id)
    ).scalar_one_or_none()
    if claimed_challenge_id is None:
        db.session.rollback()
        return jsonify({"success": False, "error": "2FA session already used"}), 401
    _record_login_if_due(user)
    db.session.commit()

    # Issue JWT tokens
    access_token = create_access_token(user.id, user.role)
    refresh_token = create_refresh_token(user.id, data.get("device_info"))
    databases = [
        {"id": d.id, "name": d.name, "display_name": d.display_name}
        for d in user.accessible_databases
    ]

    response = jsonify(
        {
            "success": True,
            "data": {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_in": int(JWT_ACCESS_TOKEN_EXPIRES.total_seconds()),
                "token_type": "Bearer",  # nosec B105
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "role": user.role,
                    "is_account_owner": user.is_account_owner if is_saas() else user.role == "admin",
                    "currency": user.currency,
                },
                "databases": databases,
            },
        }
    )
    return _set_refresh_cookie(response, refresh_token)


# ============ API v2 Admin Endpoints ============


def _can_manage_user(actor_user_id, target_user, *, allow_self=False):
    """Return whether an admin may manage a user in the active deployment mode."""
    if not is_saas():
        return True
    if allow_self and target_user.id == actor_user_id:
        return True
    # SaaS administration is intentionally one level deep: an admin manages
    # the users they directly created, while account owners and other tenants
    # remain outside that boundary.
    return target_user.created_by_id == actor_user_id


@api_v2_bp.route("/users", methods=["GET"])
@jwt_admin_required
def jwt_get_users():
    """Get all users (admin only)."""
    user_id = g.jwt_user_id
    current_user = db.session.get(User, user_id)
    if is_saas():
        if current_user.is_account_owner and get_user_effective_tier(current_user) == "free":
            users = [current_user]
        else:
            users = User.query.filter(
                (User.created_by_id == user_id) | (User.id == user_id)
            ).all()
    else:
        users = User.query.all()
    return jsonify(
        {
            "success": True,
            "data": [
                {
                    "id": u.id,
                    "username": u.username,
                    "role": u.role,
                    "email": u.email,
                    "created_at": u.created_at.isoformat()
                    if hasattr(u, "created_at") and u.created_at
                    else None,
                }
                for u in users
            ],
        }
    )


@api_v2_bp.route("/users", methods=["POST"])
@jwt_admin_required
def jwt_create_user():
    """Create a new user directly (admin only, primarily for self-hosted mode)."""
    data = request.get_json()
    username = data.get("username", "").strip().lower()
    password = data.get("password", "")
    email = data.get("email", "").strip().lower() if data.get("email") else None
    role = data.get("role", "user")
    database_ids = data.get("database_ids", [])

    # Validate username
    is_valid, error = validate_username(username)
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    # Validate password
    is_valid, error = validate_password(password)
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    # Validate email if provided
    if email:
        is_valid, error = validate_email(email)
        if not is_valid:
            return jsonify({"success": False, "error": error}), 400

    if role not in ["admin", "user"]:
        return jsonify({"success": False, "error": "Invalid role"}), 400

    # Check if username already exists
    if User.query.filter_by(username=username).first():
        return jsonify({"success": False, "error": "Username already taken"}), 400

    # Check if email already exists (if provided)
    if email and User.query.filter_by(email=email).first():
        return jsonify({"success": False, "error": "Email already in use"}), 400

    current_user_id = g.jwt_user_id
    current_user = db.session.get(User, current_user_id)

    # Check users limit (only enforced in SaaS mode)
    allowed, info = check_tier_limit(current_user, "users")
    if not allowed:
        return jsonify(
            {
                "success": False,
                "error": f"You have reached your user limit ({info.get('limit')}). Upgrade your plan for more.",
                "upgrade_required": True,
                "limit_info": info,
            }
        ), 403

    # Create the new user
    new_user = User(
        username=username, role=role, email=email, password_change_required=True
    )
    if is_saas():
        new_user.created_by_id = current_user_id
    new_user.set_password(password)

    # Grant database access
    for db_id in database_ids:
        d = db.session.get(Database, db_id)
        if d:
            # In SaaS mode, only allow assigning access to databases you own
            if is_saas() and d.owner_id != current_user_id:
                continue
            new_user.accessible_databases.append(d)

    db.session.add(new_user)
    db.session.commit()

    return jsonify(
        {
            "success": True,
            "data": {
                "id": new_user.id,
                "username": new_user.username,
                "role": new_user.role,
                "email": new_user.email,
            },
        }
    ), 201


@api_v2_bp.route("/users/<int:target_user_id>", methods=["PUT"])
@jwt_admin_required
def jwt_update_user(target_user_id):
    """Update user role (admin only)."""
    user = db.get_or_404(User, target_user_id)
    current_user_id = g.jwt_user_id
    if not _can_manage_user(current_user_id, user, allow_self=True):
        return jsonify({"success": False, "error": "Access denied"}), 403

    data = request.get_json()
    if "role" in data:
        new_role = data["role"]
        if new_role not in ["admin", "user"]:
            return jsonify(
                {"success": False, "error": 'Invalid role. Must be "admin" or "user"'}
            ), 400
        # Prevent demoting yourself
        if user.id == current_user_id and new_role != "admin":
            return jsonify(
                {"success": False, "error": "Cannot change your own role"}
            ), 400
        # In SaaS mode, prevent changing account owner's role
        if is_saas() and user.is_account_owner and new_role != "admin":
            return jsonify(
                {"success": False, "error": "Cannot demote account owner"}
            ), 400
        user.role = new_role
    if "email" in data:
        raw_email = data["email"]
        if raw_email is not None and not isinstance(raw_email, str):
            return jsonify({"success": False, "error": "Invalid email"}), 400
        new_email = raw_email.strip().lower() if raw_email else None
        if new_email != (user.email.strip().lower() if user.email else None):
            # Administrative authority is not proof of mailbox ownership.
            return jsonify({"success": False, "error": "Login email cannot be changed through user administration"}), 403
    db.session.commit()
    return jsonify(
        {
            "success": True,
            "data": {
                "id": user.id,
                "username": user.username,
                "role": user.role,
                "email": user.email,
            },
        }
    )


@api_v2_bp.route("/users/<int:target_user_id>", methods=["DELETE"])
@jwt_admin_required
def jwt_delete_user(target_user_id):
    """Delete a user (admin only)."""
    if target_user_id == g.jwt_user_id:
        return jsonify({"success": False, "error": "Cannot delete yourself"}), 400

    # Lock the target so a concurrent request cannot add a new dependent row
    # between cleanup and the final delete.
    user = db.first_or_404(
        db.select(User).where(User.id == target_user_id).with_for_update()
    )
    current_user_id = g.jwt_user_id
    current_user = db.session.get(User, current_user_id)

    if not _can_manage_user(current_user_id, user):
        return jsonify({"success": False, "error": "Access denied"}), 403

    # Never delete only the local record for a subscription that can still be
    # billed externally. Canceled/expired Stripe records are safe to remove.
    if (
        is_saas()
        and user.subscription
        and user.subscription.stripe_subscription_id
        and user.subscription.status not in {"canceled", "incomplete_expired"}
    ):
        return jsonify(
            {
                "success": False,
                "error": "Cancel the user's subscription before deleting the user",
            }
        ), 409

    owned_databases = Database.query.filter_by(owner_id=target_user_id).all()
    accessible_databases = list(user.accessible_databases)

    if is_saas():
        # Keep managed users and bill groups inside the same tenant. Direct
        # children are reparented and owned databases transfer to the actor.
        replacement_owner_id = current_user_id
        for database in owned_databases:
            if current_user_id not in {member.id for member in database.users}:
                database.users.append(current_user)
    else:
        replacement_owner_id = None
        # Ownership fields are unused in self-hosted mode, but deleting the
        # only user with access must not strand a surviving bill group.
        candidate_databases = {
            database.id: database
            for database in [*owned_databases, *accessible_databases]
        }
        for database in candidate_databases.values():
            remaining_user_ids = {
                member.id for member in database.users if member.id != target_user_id
            }
            if not remaining_user_ids:
                database.users.append(current_user)

    # Several tables reference users.id with no ON DELETE clause, so deleting
    # a user who had ever logged in, sent an invite, or shared a bill would
    # otherwise fail with a foreign key violation. Mirrors the cleanup done
    # in jwt_delete_account, scoped to just this one user.
    user.accessible_databases.clear()
    UserInvite.query.filter_by(invited_by_id=target_user_id).delete(synchronize_session=False)
    RefreshToken.query.filter_by(user_id=target_user_id).delete(synchronize_session=False)
    UserDevice.query.filter_by(user_id=target_user_id).delete(synchronize_session=False)
    Subscription.query.filter_by(user_id=target_user_id).delete(synchronize_session=False)
    OAuthAccount.query.filter_by(user_id=target_user_id).delete(synchronize_session=False)
    TwoFAChallenge.query.filter_by(user_id=target_user_id).delete(synchronize_session=False)
    TwoFAConfig.query.filter_by(user_id=target_user_id).delete(synchronize_session=False)
    WebAuthnCredential.query.filter_by(user_id=target_user_id).delete(synchronize_session=False)
    BillShare.query.filter(
        or_(
            BillShare.owner_user_id == target_user_id,
            BillShare.shared_with_user_id == target_user_id,
        )
    ).delete(synchronize_session=False)
    ShareAuditLog.query.filter(
        or_(
            ShareAuditLog.actor_user_id == target_user_id,
            ShareAuditLog.affected_user_id == target_user_id,
        )
    ).delete(synchronize_session=False)

    User.query.filter_by(created_by_id=target_user_id).update(
        {"created_by_id": replacement_owner_id}, synchronize_session=False
    )
    Database.query.filter_by(owner_id=target_user_id).update(
        {"owner_id": replacement_owner_id}, synchronize_session=False
    )

    db.session.delete(user)
    db.session.commit()
    return jsonify({"success": True, "data": {"message": "User deleted"}})


@api_v2_bp.route("/users/<int:target_user_id>/databases", methods=["GET"])
@jwt_admin_required
def jwt_get_user_databases(target_user_id):
    """Get databases a user has access to (admin only)."""
    user = db.get_or_404(User, target_user_id)
    current_user_id = g.jwt_user_id
    # In SaaS mode, only allow viewing databases of users you created (or yourself)
    if not _can_manage_user(current_user_id, user, allow_self=True):
        return jsonify({"success": False, "error": "Access denied"}), 403
    return jsonify(
        {
            "success": True,
            "data": [
                {"id": d.id, "name": d.name, "display_name": d.display_name}
                for d in user.accessible_databases
            ],
        }
    )


@api_v2_bp.route("/invitations", methods=["GET"])
@jwt_admin_required
def jwt_get_invitations():
    """Get pending invitations (admin only)."""
    current_user_id = g.jwt_user_id
    invites = (
        UserInvite.query.filter_by(invited_by_id=current_user_id, accepted_at=None)
        .filter(UserInvite.expires_at > datetime.datetime.now(datetime.timezone.utc))
        .all()
    )
    return jsonify(
        {
            "success": True,
            "data": [
                {
                    "id": inv.id,
                    "email": inv.email,
                    "role": inv.role,
                    "database_ids": [int(x) for x in inv.database_ids.split(",") if x]
                    if hasattr(inv, "database_ids") and inv.database_ids
                    else [],
                    "created_at": inv.created_at.isoformat(),
                    "expires_at": inv.expires_at.isoformat(),
                }
                for inv in invites
            ],
        }
    )


@api_v2_bp.route("/invitations", methods=["POST"])
@jwt_admin_required
def jwt_create_invitation():
    """Create a new invitation (admin only)."""
    import re
    import secrets

    data = request.get_json()
    email = data.get("email", "").strip().lower()
    role = data.get("role", "user")
    database_ids = data.get("database_ids", [])

    if not email:
        return jsonify({"success": False, "error": "Email is required"}), 400
    # Validate email: length check prevents ReDoS, simple check for @ and domain
    if len(email) > 254 or "@" not in email or "." not in email.split("@")[-1]:
        return jsonify({"success": False, "error": "Invalid email format"}), 400

    existing_user = User.query.filter_by(email=email).first()
    if existing_user:
        return jsonify(
            {"success": False, "error": "A user with this email already exists"}
        ), 400

    pending_invite = (
        UserInvite.query.filter_by(email=email, accepted_at=None)
        .filter(UserInvite.expires_at > datetime.datetime.now(datetime.timezone.utc))
        .first()
    )
    if pending_invite:
        return jsonify(
            {
                "success": False,
                "error": "An invitation has already been sent to this email",
            }
        ), 400

    current_user_id = g.jwt_user_id
    current_user = db.session.get(User, current_user_id)

    # Check users limit (only enforced in SaaS mode)
    allowed, info = check_tier_limit(current_user, "users")
    if not allowed:
        return jsonify(
            {
                "success": False,
                "error": f"You have reached your user limit ({info.get('limit')}). Upgrade your plan for more.",
                "upgrade_required": True,
                "limit_info": info,
            }
        ), 403

    if not isinstance(database_ids, list) or any(type(value) is not int or value <= 0 for value in database_ids):
        return jsonify({"success": False, "error": "Invalid database IDs"}), 400
    for db_id in database_ids:
        d = db.session.get(Database, db_id)
        if not d or (is_saas() and d.owner_id != current_user_id):
            return jsonify({"success": False, "error": "Invalid database grant"}), 403
    if role not in ("admin", "user"):
        return jsonify({"success": False, "error": "Invalid role"}), 400

    invite = UserInvite(
        email=email,
        role=role,
        invited_by_id=current_user_id,
        expires_at=datetime.datetime.now(datetime.timezone.utc) + timedelta(days=7),
    )
    token = invite.set_token()
    invite.database_ids = (
        ",".join(str(id) for id in database_ids) if database_ids else ""
    )

    db.session.add(invite)
    db.session.commit()

    invited_by_name = current_user.username
    email_sent = send_invite_email(email, token, invited_by_name)

    return jsonify(
        {
            "success": True,
            "data": {
                "id": invite.id,
                "message": "Invitation sent"
                if email_sent
                else "Invitation created but email failed to send",
            },
        }
    ), 201


@api_v2_bp.route("/invitations/info", methods=["GET"])
@limiter.limit("20 per minute")
def jwt_get_invitation_info():
    """Get public user-invitation details by token."""
    token = request.args.get("token", "").strip()
    if not token:
        return jsonify({"success": False, "error": "Token is required"}), 400

    invite = UserInvite.find_by_token(token)
    if not invite or not invite.verify_token(token):
        return jsonify({"success": False, "error": "Invalid invitation token"}), 404
    if invite.is_accepted:
        return jsonify(
            {"success": False, "error": "Invitation has already been accepted"}
        ), 400
    if invite.is_expired:
        return jsonify({"success": False, "error": "Invitation has expired"}), 400

    inviter = db.session.get(User, invite.invited_by_id)
    return jsonify(
        {
            "success": True,
            "data": {
                "email": invite.email,
                "invited_by": inviter.username if inviter else "Unknown",
                "expires_at": invite.expires_at.isoformat(),
            },
        }
    )


@api_v2_bp.route("/invitations/accept", methods=["POST"])
@limiter.limit("10 per minute")
def jwt_accept_invitation():
    """Accept a public user invitation and create the invited account."""
    data = request.get_json(silent=True) or {}
    token = data.get("token", "").strip()
    username = data.get("username", "").strip()
    password = data.get("password", "")

    if not token or not username or not password:
        return jsonify(
            {
                "success": False,
                "error": "Token, username, and password are required",
            }
        ), 400

    invite = UserInvite.find_by_token(token)
    if not invite or not invite.verify_token(token):
        return jsonify({"success": False, "error": "Invalid invitation token"}), 400
    if invite.is_accepted:
        return jsonify(
            {"success": False, "error": "Invitation has already been accepted"}
        ), 400
    if invite.is_expired:
        return jsonify({"success": False, "error": "Invitation has expired"}), 400

    inviter = db.session.get(User, invite.invited_by_id)
    account_owner = _get_account_owner(inviter) if inviter else None
    if is_saas() and (
        not account_owner or get_user_effective_tier(account_owner) != "pro"
    ):
        return jsonify({
            "success": False,
            "error": "Invitation requires an active Pro plan",
            "upgrade_required": True,
        }), 403

    if User.query.filter_by(username=username).first():
        return jsonify({"success": False, "error": "Username is already taken"}), 400

    granted_databases = []
    for value in invite.database_ids.split(",") if invite.database_ids else []:
        if not value.isdecimal():
            return jsonify({"success": False, "error": "Invalid invitation database grant"}), 400
        database = db.session.execute(
            db.select(Database).where(Database.id == int(value)).with_for_update()
        ).scalar_one_or_none()
        if not database or (is_saas() and database.owner_id != invite.invited_by_id):
            return jsonify({"success": False, "error": "Invitation database access is no longer valid"}), 403
        granted_databases.append(database)

    new_user = User(
        username=username,
        email=invite.email,
        role=invite.role,
        created_by_id=invite.invited_by_id,
        # An invite can only be accepted by someone who received its email.
        email_verified_at=datetime.datetime.now(datetime.timezone.utc),
    )
    new_user.set_password(password)
    db.session.add(new_user)

    new_user.accessible_databases.extend(granted_databases)

    invite.accepted_at = datetime.datetime.now(datetime.timezone.utc)
    db.session.commit()

    return jsonify(
        {
            "success": True,
            "data": {
                "message": "Account created successfully",
                "username": username,
            },
        }
    ), 201


@api_v2_bp.route("/invitations/<int:invite_id>", methods=["DELETE"])
@jwt_admin_required
def jwt_delete_invitation(invite_id):
    """Cancel a pending invitation (admin only)."""
    current_user_id = g.jwt_user_id
    invite = db.get_or_404(UserInvite, invite_id)
    if invite.invited_by_id != current_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403
    if invite.is_accepted:
        return jsonify({"success": False, "error": "Invitation already accepted"}), 400
    db.session.delete(invite)
    db.session.commit()
    return jsonify({"success": True, "data": {"message": "Invitation cancelled"}})


@api_v2_bp.route("/invitations/<int:invite_id>/resend", methods=["POST"])
@jwt_admin_required
@limiter.limit("5 per hour")
def jwt_resend_invitation(invite_id):
    """Resend an invitation email (admin only)."""
    current_user_id = g.jwt_user_id
    invite = db.get_or_404(UserInvite, invite_id)
    if invite.invited_by_id != current_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403
    if invite.is_accepted:
        return jsonify({"success": False, "error": "Invitation already accepted"}), 400
    if invite.is_expired:
        return jsonify({"success": False, "error": "Invitation expired"}), 400

    current_user = db.session.get(User, current_user_id)
    raw_token = invite.set_token()
    db.session.commit()
    email_sent = send_invite_email(invite.email, raw_token, current_user.username)

    return jsonify(
        {
            "success": True,
            "data": {
                "message": "Invitation resent"
                if email_sent
                else "Failed to resend invitation"
            },
        }
    )


@api_v2_bp.route("/databases", methods=["GET"])
@jwt_admin_required
def jwt_get_databases():
    """Get all databases with access info (admin only)."""
    current_user_id = g.jwt_user_id
    current_user = db.session.get(User, current_user_id)

    if is_saas():
        databases = Database.query.filter_by(owner_id=current_user_id).all()
    else:
        databases = Database.query.all()

    result = []
    for d in databases:
        users_with_access = []
        for u in d.users:
            users_with_access.append(
                {"user_id": u.id, "username": u.username, "role": u.role}
            )
        result.append(
            {
                "id": d.id,
                "name": d.name,
                "display_name": d.display_name,
                "description": d.description,
                "users": users_with_access,
            }
        )

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/databases", methods=["POST"])
@jwt_admin_required
def jwt_create_database():
    """Create a new database/bill group (admin only)."""
    data = request.get_json()
    name = data.get("name", "").strip().lower().replace(" ", "_")
    display_name = data.get("display_name", "").strip()

    # Validate database name
    is_valid, error = validate_database_name(name)
    if not is_valid:
        return jsonify({"success": False, "error": error}), 400

    # Check if name already exists
    if Database.query.filter_by(name=name).first():
        return jsonify(
            {"success": False, "error": "A database with this name already exists"}
        ), 400

    current_user_id = g.jwt_user_id
    current_user = db.session.get(User, current_user_id)

    # Check bill_groups limit (only enforced in SaaS mode)
    allowed, info = check_tier_limit(current_user, "bill_groups")
    if not allowed:
        return jsonify(
            {
                "success": False,
                "error": f"You have reached your bill group limit ({info.get('limit')}). Upgrade your plan for more.",
                "upgrade_required": True,
                "limit_info": info,
            }
        ), 403

    new_db = Database(
        name=name,
        display_name=display_name,
        description=data.get("description", ""),
    )
    if is_saas():
        new_db.owner_id = current_user_id

    new_db.users.append(current_user)
    db.session.add(new_db)
    db.session.commit()

    return jsonify(
        {
            "success": True,
            "data": {
                "id": new_db.id,
                "name": new_db.name,
                "display_name": new_db.display_name,
                "description": new_db.description,
            },
        }
    ), 201


@api_v2_bp.route("/databases/<int:database_id>", methods=["PUT"])
@jwt_admin_required
def jwt_update_database(database_id):
    """Update a database/bill group (admin only)."""
    database = db.get_or_404(Database, database_id)
    current_user_id = g.jwt_user_id

    if is_saas() and database.owner_id != current_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403

    data = request.get_json()
    if "display_name" in data:
        display_name = data["display_name"].strip()
        if not display_name:
            return jsonify(
                {"success": False, "error": "Display name cannot be empty"}
            ), 400
        database.display_name = display_name
    if "description" in data:
        database.description = (
            data["description"].strip() if data["description"] else ""
        )

    db.session.commit()
    return jsonify(
        {
            "success": True,
            "data": {
                "id": database.id,
                "name": database.name,
                "display_name": database.display_name,
                "description": database.description,
            },
        }
    )


@api_v2_bp.route("/databases/<int:database_id>", methods=["DELETE"])
@jwt_admin_required
def jwt_delete_database(database_id):
    """Delete a database/bill group (admin only)."""
    database = db.first_or_404(
        db.select(Database).where(Database.id == database_id).with_for_update()
    )
    current_user_id = g.jwt_user_id

    if is_saas() and database.owner_id != current_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403

    # Bills cascade-delete via the Database.bills relationship, but
    # share_audit_log.bill_id has no ON DELETE clause, so any bill in this
    # group that was ever shared would otherwise fail the whole delete with
    # a foreign key violation (same issue as jwt_delete_bill_permanent).
    # Lock existing bills as well as the group so concurrent share/audit
    # writes cannot recreate a dependent row after cleanup.
    bills = db.session.execute(
        db.select(Bill).where(Bill.database_id == database.id).with_for_update()
    ).scalars().all()
    bill_ids = [bill.id for bill in bills]
    if bill_ids:
        ShareAuditLog.query.filter(ShareAuditLog.bill_id.in_(bill_ids)).delete(
            synchronize_session=False
        )

    db.session.delete(database)
    db.session.commit()
    return jsonify({"success": True, "data": {"message": "Database deleted"}})


@api_v2_bp.route("/databases/<int:database_id>/access", methods=["GET", "POST"])
@jwt_admin_required
def jwt_database_access(database_id):
    """Get or grant user access to a database (admin only)."""
    database = db.get_or_404(Database, database_id)
    current_user_id = g.jwt_user_id

    if is_saas() and database.owner_id != current_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403

    if request.method == "GET":
        return jsonify(
            {
                "success": True,
                "data": [
                    {"id": u.id, "username": u.username, "role": u.role}
                    for u in database.users
                ],
            }
        )

    data = request.get_json()
    target_user_id = data.get("user_id")
    if not target_user_id:
        return jsonify({"success": False, "error": "user_id is required"}), 400

    target_user = db.get_or_404(User, target_user_id)

    # In SaaS mode, only allow granting access to users you created
    if (
        is_saas()
        and target_user.created_by_id != current_user_id
        and target_user.id != current_user_id
    ):
        return jsonify(
            {"success": False, "error": "Cannot grant access to users outside your account"}
        ), 403

    if target_user not in database.users:
        database.users.append(target_user)
        db.session.commit()
    return jsonify({"success": True, "data": {"message": "Access granted"}})


@api_v2_bp.route(
    "/databases/<int:database_id>/access/<int:target_user_id>", methods=["DELETE"]
)
@jwt_admin_required
def jwt_remove_database_access(database_id, target_user_id):
    """Revoke user access from a database (admin only)."""
    database = db.get_or_404(Database, database_id)
    current_user_id = g.jwt_user_id

    if is_saas() and database.owner_id != current_user_id:
        return jsonify({"success": False, "error": "Access denied"}), 403

    target_user = db.get_or_404(User, target_user_id)

    if target_user in database.users:
        database.users.remove(target_user)
        db.session.commit()
    return jsonify({"success": True, "data": {"message": "Access revoked"}})


@api_v2_bp.route("/version", methods=["GET"])
def jwt_get_version():
    """Get API version info."""
    return jsonify(
        {
            "success": True,
            "data": {
                "version": SERVER_VERSION,
                "api_version": "v2",
                "license": "O'Saasy",
                "license_url": "https://osaasy.dev/",
                "deployment_mode": DEPLOYMENT_MODE,
                "features": [
                    "jwt_auth",
                    "mobile_api",
                    "enhanced_frequencies",
                    "auto_payments",
                    "postgresql_saas",
                    "row_tenancy",
                    "user_invites",
                    "device_management",
                    "delta_sync",
                    "provider_neutral_email",
                    "conflict_resolution",
                    "push_notifications",
                    "shared_bills",
                    "self_hosted_oidc",
                ],
                "mobile": get_mobile_capabilities(),
            },
        }
    )


@api_v2_bp.route("/ping", methods=["GET"])
def jwt_ping():
    """Return a lightweight unauthenticated liveness response."""
    return jsonify({"success": True, "data": {"status": "ok"}})


@api_v2_bp.route("/config", methods=["GET"])
def get_config():
    """Return public configuration for frontend."""
    return jsonify({"success": True, "data": get_public_config()})


@api_v2_bp.route("/alerts/upcoming", methods=["GET"])
@limiter.limit("60 per minute")
@jwt_required
def jwt_get_upcoming_alerts():
    """Get reminder-aware bill alerts for the selected bill group(s)."""
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    result = resolve_accessible_db_ids()
    if not isinstance(result[0], list):
        return result
    accessible_db_ids, db_name_lookup = result

    today = datetime.date.today()
    try:
        horizon_days = int(request.args.get("horizon_days", 30))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "horizon_days must be a number"}), 400
    horizon_days = max(1, min(horizon_days, 90))
    end_date = today + datetime.timedelta(days=horizon_days)

    bills = (
        Bill.query.filter(
            Bill.database_id.in_(accessible_db_ids),
            Bill.archived == False,
            Bill.due_date <= end_date.isoformat(),
        )
        .order_by(Bill.due_date)
        .all()
    )

    severity_rank = {"critical": 0, "warning": 1, "info": 2}
    alerts = []

    for bill in bills:
        try:
            due_date = datetime.date.fromisoformat(bill.due_date)
        except ValueError:
            continue

        days_until_due = (due_date - today).days
        amount = bill.amount

        try:
            reminder_days = parse_reminder_days(bill.reminder_days)
        except ValueError:
            reminder_days = DEFAULT_REMINDER_DAYS

        alert = None
        if bill.type != "deposit" and days_until_due < 0:
            alert = {
                "type": "overdue",
                "severity": "critical",
                "title": f"{bill.name} is overdue",
                "message": f"Due {abs(days_until_due)} day(s) ago",
            }
        elif days_until_due == 0:
            alert = {
                "type": "due_today" if bill.type != "deposit" else "deposit_today",
                "severity": "warning" if bill.type != "deposit" else "info",
                "title": f"{bill.name} is due today" if bill.type != "deposit" else f"{bill.name} is expected today",
                "message": "Record payment when complete" if bill.type != "deposit" else "Expected deposit is due today",
            }
        elif bill.reminder_enabled and days_until_due in reminder_days:
            alert = {
                "type": "upcoming" if bill.type != "deposit" else "deposit_expected",
                "severity": "warning" if days_until_due <= 1 and bill.type != "deposit" else "info",
                "title": f"{bill.name} due in {days_until_due} day(s)" if bill.type != "deposit" else f"{bill.name} expected in {days_until_due} day(s)",
                "message": "Upcoming reminder window",
            }

        if not alert:
            continue

        alert.update(
            {
                "bill_id": bill.id,
                "bill_name": bill.name,
                "bill_type": bill.type,
                "amount": float(amount) if amount is not None else None,
                "due_date": bill.due_date,
                "days_until_due": days_until_due,
                "database_id": bill.database_id,
                "database_name": db_name_lookup.get(bill.database_id, "Unknown"),
                "category": bill.category,
                "account": bill.account,
            }
        )
        alerts.append(alert)

    alerts.sort(key=lambda item: (severity_rank[item["severity"]], item["days_until_due"]))
    return jsonify({"success": True, "data": alerts})


@api_v2_bp.route("/notifications/config", methods=["GET"])
@jwt_required
def get_notification_config():
    """Get push notification configuration status."""
    from services.push_notifications import is_push_enabled

    return jsonify(
        {
            "success": True,
            "data": {
                "push_enabled": is_push_enabled(),
                "supported_types": [
                    "bill_reminder",
                    "bill_alert",
                    "payment_confirmed",
                    "account_activity",
                    "security_alert",
                ],
            },
        }
    )


@api_v2_bp.route("/notifications/test", methods=["POST"])
@jwt_required
@limiter.limit("3 per minute")
def send_test_notification():
    """Send a test push notification to verify device setup."""
    from services.push_notifications import send_push_to_user, is_push_enabled

    if not is_push_enabled():
        return jsonify(
            {
                "success": False,
                "error": "Push notifications not configured (FCM_SERVER_KEY missing)",
            }
        ), 503

    data = request.get_json(force=True, silent=True) or {}
    title = data.get("title", "Test Notification")
    body = data.get("body", "This is a test notification from BillManager")

    sent_count = send_push_to_user(
        g.jwt_user_id, title, body, {"action": "test"}, notification_type="test"
    )

    return jsonify(
        {
            "success": True,
            "data": {
                "devices_notified": sent_count,
                "message": f"Test notification sent to {sent_count} device(s)",
            },
        }
    )


@api_v2_bp.route("/notifications/reminders", methods=["POST"])
@jwt_operator_required
def trigger_bill_reminders():
    """
    Trigger bill reminder notifications (admin only).

    This endpoint is meant to be called by a cron job or scheduler.
    It sends reminders for bills whose per-bill reminder windows match.

    Request body (optional):
    {
        "days_ahead": [0, 1, 3, 7, 14, 30]  // Days to check (default shown)
    }
    """
    from services.push_notifications import process_bill_reminders, is_push_enabled

    if not is_push_enabled():
        return jsonify(
            {"success": False, "error": "Push notifications not configured"}
        ), 503

    data = request.get_json(force=True, silent=True) or {}
    days_ahead = data.get("days_ahead")

    stats = process_bill_reminders(days_ahead)

    return jsonify({"success": True, "data": stats})


@api_v2_bp.route("/shares/cleanup-expired", methods=["POST"])
@limiter.limit("10 per hour")
@jwt_admin_required
def cleanup_expired_shares():
    """
    Clean up expired pending bill share invitations (admin only).

    This endpoint is meant to be called by a cron job or scheduler to
    automatically remove expired share invitations that were never accepted.
    Only affects shares with status='pending' and expires_at in the past.

    Returns:
    {
        "success": true,
        "data": {
            "deleted_count": 5,
            "oldest_deleted": "2026-01-01T00:00:00Z"
        }
    }

    Setup as cron job (run daily at 3 AM):
    0 3 * * * curl -X POST https://your-domain.com/api/v2/shares/cleanup-expired \
        -H "Authorization: Bearer YOUR_ADMIN_TOKEN"
    """
    try:
        stats = BillShare.cleanup_expired_shares()

        logger.info(
            f"Expired shares cleanup: deleted {stats['deleted_count']} share(s), "
            f"oldest from {stats['oldest_deleted'] or 'N/A'}"
        )

        return jsonify({"success": True, "data": stats})
    except Exception as e:
        logger.error(f"Failed to cleanup expired shares: {e}")
        return jsonify(
            {"success": False, "error": "Failed to cleanup expired shares"}
        ), 500


@api_v2_bp.route("/openapi.yaml", methods=["GET"])
def get_openapi_spec():
    """Serve the OpenAPI specification."""
    spec_path = os.path.join(os.path.dirname(__file__), "openapi.yaml")
    if os.path.exists(spec_path):
        with open(spec_path, "r") as f:
            return f.read(), 200, {"Content-Type": "text/yaml"}
    return jsonify({"success": False, "error": "OpenAPI spec not found"}), 404


@api_v2_bp.route("/docs", methods=["GET"])
def api_docs():
    """Serve Swagger UI for API documentation."""
    return (
        """<!DOCTYPE html>
<html>
<head>
    <title>BillManager API - Documentation</title>
    <link rel="stylesheet" href="/docs/swagger-ui.css">
</head>
<body>
    <div id="swagger-ui"></div>
    <script src="/docs/swagger-ui-bundle.js"></script>
    <script src="/docs/init.js"></script>
</body>
</html>""",
        200,
        {"Content-Type": "text/html"},
    )


# --- Push Notification Helpers ---


def notify_payment_recorded(
    user_id: int, bill_id: int, bill_name: str, amount: float, payment_date: str
):
    """Send push notification when a payment is recorded (async-safe)."""
    try:
        from services.push_notifications import (
            send_payment_confirmation,
            is_push_enabled,
        )

        if is_push_enabled():
            send_payment_confirmation(user_id, bill_id, bill_name, amount, payment_date)
    except Exception as e:
        logger.warning(f"Failed to send payment notification: {e}")


# --- Device Management Endpoints (API v2) ---


@api_v2_bp.route("/devices", methods=["GET"])
@jwt_required
def jwt_get_devices():
    """Get all registered devices for the current user."""
    devices = (
        UserDevice.query.filter_by(user_id=g.jwt_user_id)
        .order_by(desc(UserDevice.last_active_at))
        .all()
    )

    result = [
        {
            "id": d.id,
            "device_id": d.device_id,
            "device_name": d.device_name,
            "platform": d.platform,
            "app_version": d.app_version,
            "os_version": d.os_version,
            "last_active_at": d.last_active_at.isoformat()
            if d.last_active_at
            else None,
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "has_push_token": d.push_token is not None,
        }
        for d in devices
    ]

    return jsonify({"success": True, "data": result})


@api_v2_bp.route("/devices", methods=["POST"])
@jwt_required
@limiter.limit("10 per minute")
def jwt_register_device():
    """Register or update a device for push notifications."""
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    device_id = data.get("device_id")
    platform = data.get("platform")

    if not device_id or not platform:
        return jsonify(
            {"success": False, "error": "device_id and platform are required"}
        ), 400

    if platform not in ("ios", "android", "web", "desktop"):
        return jsonify(
            {
                "success": False,
                "error": "Invalid platform. Must be ios, android, web, or desktop",
            }
        ), 400

    # Check if device already exists for this user
    existing_device = UserDevice.query.filter_by(
        user_id=g.jwt_user_id, device_id=device_id
    ).first()
    is_new = existing_device is None

    max_devices = int(os.environ.get("MAX_PUSH_DEVICES_PER_USER", "10"))
    if is_new and UserDevice.query.filter_by(user_id=g.jwt_user_id).count() >= max_devices:
        return jsonify(
            {
                "success": False,
                "error": f"Device limit reached ({max_devices})",
            }
        ), 409

    if existing_device:
        # Update existing device
        device = existing_device
        device.device_name = data.get("device_name", device.device_name)
        device.platform = platform
        device.push_token = data.get("push_token", device.push_token)
        device.push_provider = data.get("push_provider", device.push_provider)
        device.app_version = data.get("app_version", device.app_version)
        device.os_version = data.get("os_version", device.os_version)
        device.last_active_at = datetime.datetime.now(datetime.timezone.utc)
        if data.get("notification_settings"):
            device.notification_settings = json.dumps(data["notification_settings"])
    else:
        # Create new device
        device = UserDevice(
            user_id=g.jwt_user_id,
            device_id=device_id,
            device_name=data.get("device_name"),
            platform=platform,
            push_token=data.get("push_token"),
            push_provider=data.get("push_provider"),
            app_version=data.get("app_version"),
            os_version=data.get("os_version"),
            notification_settings=json.dumps(data.get("notification_settings", {})),
        )
        db.session.add(device)

    db.session.commit()

    return jsonify(
        {
            "success": True,
            "data": {
                "id": device.id,
                "device_id": device.device_id,
                "message": "Device registered successfully",
            },
        }
    ), 201 if is_new else 200


@api_v2_bp.route("/devices/<int:device_id>", methods=["DELETE"])
@jwt_required
def jwt_unregister_device(device_id):
    """Unregister a device (remove from push notifications)."""
    device = UserDevice.query.filter_by(id=device_id, user_id=g.jwt_user_id).first()

    if not device:
        return jsonify({"success": False, "error": "Device not found"}), 404

    db.session.delete(device)
    db.session.commit()

    return jsonify({"success": True, "data": {"message": "Device unregistered"}})


@api_v2_bp.route("/devices/<int:device_id>/push-token", methods=["PUT"])
@jwt_required
def jwt_update_push_token(device_id):
    """Update push notification token for a device."""
    device = UserDevice.query.filter_by(id=device_id, user_id=g.jwt_user_id).first()

    if not device:
        return jsonify({"success": False, "error": "Device not found"}), 404

    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    device.push_token = data.get("push_token")
    device.push_provider = data.get("push_provider", device.push_provider)
    device.last_active_at = datetime.datetime.now(datetime.timezone.utc)
    db.session.commit()

    return jsonify({"success": True, "data": {"message": "Push token updated"}})


# --- Sync Endpoints (API v2) ---


@api_v2_bp.route("/sync/push", methods=["POST"])
@jwt_required
def jwt_sync_push():
    """
    Push local changes to server with conflict resolution.

    Uses optimistic concurrency based on client base timestamps.

    Request body:
    {
        "bills": [
            {"id": 1, "name": "...", "last_updated": "ISO timestamp", ...},
            {"id": null, "name": "...", ...}  // New bill (id=null)
        ],
        "payments": [
            {"id": 1, "bill_id": 1, "updated_at": "ISO timestamp", ...},
            {"id": null, "bill_id": 1, ...}  // New payment
        ],
        "deleted_bills": [
            {"id": 1, "base_updated_at": "RFC3339 timestamp"}
        ],
        "deleted_payments": [
            {"id": 1, "base_updated_at": "RFC3339 timestamp"}
        ]
    }

    Response includes:
    - accepted: changes that were applied
    - rejected: changes that lost to server version (includes current server data)
    - server_time: timestamp for next sync
    """
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    target_db = Database.query.filter_by(name=g.jwt_db_name).first()
    if not target_db:
        return jsonify({"success": False, "error": "Database not found"}), 404

    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict) or not data:
        return jsonify({"success": False, "error": "Invalid JSON body"}), 400

    sync_collection_names = (
        "bills",
        "payments",
        "deleted_bills",
        "deleted_payments",
    )
    max_sync_items = int(os.environ.get("MAX_SYNC_ITEMS_PER_COLLECTION", "500"))
    for collection_name in sync_collection_names:
        if collection_name in data and not isinstance(data[collection_name], list):
            return _error_response(
                "invalid_sync_payload",
                f"{collection_name} must be an array",
                400,
            )
        if len(data.get(collection_name, [])) > max_sync_items:
            return _error_response(
                "sync_collection_too_large",
                f"{collection_name} exceeds the {max_sync_items} item limit",
                413,
            )

    mutation, mutation_response = _prepare_client_mutation(
        data, target_db.id, "sync.push"
    )
    if mutation_response:
        return mutation_response

    accepted_bills = []
    rejected_bills = []
    accepted_payments = []
    rejected_payments = []
    bill_changes = data.get("bills", [])
    payment_changes = data.get("payments", [])
    bill_deletions = data.get("deleted_bills", [])
    payment_deletions = data.get("deleted_payments", [])
    duplicate_bill_ids = _duplicate_sync_entity_ids(bill_changes, bill_deletions)
    duplicate_payment_ids = _duplicate_sync_entity_ids(
        payment_changes, payment_deletions
    )

    # Process bill changes
    for bill_data in bill_changes:
        if not isinstance(bill_data, dict):
            rejected_bills.append({"id": None, "reason": "invalid_entry"})
            continue
        bill_id = bill_data.get("id")
        is_existing_bill = "id" in bill_data and bill_id is not None
        client_updated = bill_data.get("base_updated_at") or bill_data.get(
            "last_updated"
        )

        if is_existing_bill:
            if not _is_positive_integer_id(bill_id):
                rejected_bills.append({"id": bill_id, "reason": "invalid_id"})
                continue
            if bill_id in duplicate_bill_ids:
                rejected_bills.append(
                    {"id": bill_id, "reason": "duplicate_entity_mutation"}
                )
                continue
            client_time, timestamp_error = _parse_sync_timestamp(client_updated)
            if timestamp_error:
                rejected_bills.append({"id": bill_id, "reason": timestamp_error})
                continue

            # Update existing bill
            bill = _get_bill_for_mutation(bill_id, required=False)
            if not bill or bill.database_id != target_db.id:
                rejected_bills.append({"id": bill_id, "reason": "not_found"})
                continue

            # The row lock makes this conflict check and the write one transaction.
            if _sync_timestamp_conflicts(client_time, bill.last_updated):
                # Server wins - client data is stale
                rejected_bills.append(
                    {
                        "id": bill_id,
                        "reason": "conflict",
                        "code": "resource_conflict",
                        "server_data": _bill_conflict_data(bill),
                    }
                )
                continue

            if "amount" in bill_data or "varies" in bill_data:
                is_valid, _ = validate_amount(
                    bill_data.get("amount", bill.amount),
                    allow_none=bool(bill_data.get("varies", bill.is_variable)),
                    currency=_current_user_currency(),
                )
                if not is_valid:
                    rejected_bills.append({"id": bill_id, "reason": "invalid_amount"})
                    continue

            next_reminder_days = None
            if "reminder_days" in bill_data:
                try:
                    next_reminder_days = serialize_reminder_days(bill_data["reminder_days"])
                except ValueError:
                    rejected_bills.append({"id": bill_id, "reason": "invalid_reminder_days"})
                    continue

            # Client wins - apply changes
            if "name" in bill_data:
                bill.name = bill_data["name"]
            if "amount" in bill_data:
                bill.amount = bill_data["amount"]
            if "varies" in bill_data:
                bill.is_variable = bill_data["varies"]
            if "frequency" in bill_data:
                bill.frequency = bill_data["frequency"]
            if "frequency_type" in bill_data:
                bill.frequency_type = bill_data["frequency_type"]
            if "frequency_config" in bill_data:
                bill.frequency_config = bill_data["frequency_config"]
            if "next_due" in bill_data:
                bill.due_date = bill_data["next_due"]
            if "auto_payment" in bill_data:
                bill.auto_pay = bill_data["auto_payment"]
            if "icon" in bill_data:
                bill.icon = bill_data["icon"]
            if "type" in bill_data:
                bill.type = bill_data["type"]
            if "account" in bill_data:
                bill.account = bill_data["account"]
            if "category" in bill_data:
                bill.category = normalize_category(bill_data["category"])
            if "notes" in bill_data:
                bill.notes = normalize_notes(bill_data["notes"])
            if "reminder_enabled" in bill_data:
                bill.reminder_enabled = bool(bill_data["reminder_enabled"])
            if next_reminder_days is not None:
                bill.reminder_days = next_reminder_days

            accepted_bills.append({"id": bill.id, "action": "updated"})
        else:
            # Create new bill
            if not bill_data.get("name") or not bill_data.get("next_due"):
                rejected_bills.append(
                    {"id": None, "reason": "missing_required_fields", "data": bill_data}
                )
                continue

            is_valid, _ = validate_amount(
                bill_data.get("amount"),
                allow_none=bool(bill_data.get("varies", False)),
                currency=_current_user_currency(),
            )
            if not is_valid:
                rejected_bills.append({"id": None, "reason": "invalid_amount"})
                continue

            try:
                reminder_days = serialize_reminder_days(bill_data.get("reminder_days"))
            except ValueError:
                rejected_bills.append(
                    {"id": None, "reason": "invalid_reminder_days", "data": bill_data}
                )
                continue

            new_bill = Bill(
                database_id=target_db.id,
                name=bill_data["name"],
                amount=bill_data.get("amount"),
                is_variable=bill_data.get("varies", False),
                frequency=bill_data.get("frequency", "monthly"),
                frequency_type=bill_data.get("frequency_type", "simple"),
                frequency_config=bill_data.get("frequency_config", "{}"),
                due_date=bill_data["next_due"],
                auto_pay=bill_data.get("auto_payment", False),
                icon=bill_data.get("icon", "payment"),
                type=bill_data.get("type", "expense"),
                account=bill_data.get("account"),
                category=normalize_category(bill_data.get("category")),
                notes=normalize_notes(bill_data.get("notes")),
                reminder_enabled=bill_data.get("reminder_enabled", True),
                reminder_days=reminder_days,
                archived=False,
            )
            db.session.add(new_bill)
            db.session.flush()  # Get the ID
            accepted_bills.append(
                {
                    "id": new_bill.id,
                    "action": "created",
                    "client_ref": bill_data.get(
                        "client_ref"
                    ),  # For client to map temp ID
                }
            )

    # Process payment changes
    for payment_data in payment_changes:
        if not isinstance(payment_data, dict):
            rejected_payments.append({"id": None, "reason": "invalid_entry"})
            continue
        payment_id = payment_data.get("id")
        is_existing_payment = "id" in payment_data and payment_id is not None
        client_updated = payment_data.get("base_updated_at") or payment_data.get(
            "updated_at"
        )

        if is_existing_payment:
            if not _is_positive_integer_id(payment_id):
                rejected_payments.append(
                    {"id": payment_id, "reason": "invalid_id"}
                )
                continue
            if payment_id in duplicate_payment_ids:
                rejected_payments.append(
                    {"id": payment_id, "reason": "duplicate_entity_mutation"}
                )
                continue
            client_time, timestamp_error = _parse_sync_timestamp(client_updated)
            if timestamp_error:
                rejected_payments.append(
                    {"id": payment_id, "reason": timestamp_error}
                )
                continue

            # Update existing payment
            payment = _get_payment_for_mutation(payment_id, required=False)
            if not payment:
                rejected_payments.append({"id": payment_id, "reason": "not_found"})
                continue

            # Verify payment belongs to a bill in this database
            bill = db.session.get(Bill, payment.bill_id)
            if not bill or bill.database_id != target_db.id:
                rejected_payments.append({"id": payment_id, "reason": "access_denied"})
                continue

            # The row lock makes this conflict check and the write one transaction.
            if _sync_timestamp_conflicts(client_time, payment.updated_at):
                rejected_payments.append(
                    {
                        "id": payment_id,
                        "reason": "conflict",
                        "code": "resource_conflict",
                        "server_data": _payment_conflict_data(payment),
                    }
                )
                continue

            if "amount" in payment_data:
                is_valid, _ = validate_amount(
                    payment_data["amount"], currency=_current_user_currency()
                )
                if not is_valid:
                    rejected_payments.append(
                        {"id": payment_id, "reason": "invalid_amount"}
                    )
                    continue

            # Apply changes
            if "amount" in payment_data:
                payment.amount = payment_data["amount"]
            if "payment_date" in payment_data:
                payment.payment_date = payment_data["payment_date"]
            if "notes" in payment_data:
                payment.notes = payment_data["notes"]

            accepted_payments.append({"id": payment.id, "action": "updated"})
        else:
            # Create new payment
            bill_id = payment_data.get("bill_id")
            if not _is_positive_integer_id(bill_id):
                rejected_payments.append(
                    {"id": None, "reason": "invalid_bill_id", "data": payment_data}
                )
                continue
            if "amount" not in payment_data or not payment_data.get("payment_date"):
                rejected_payments.append(
                    {
                        "id": None,
                        "reason": "missing_required_fields",
                        "data": payment_data,
                    }
                )
                continue

            is_valid, _ = validate_amount(
                payment_data["amount"], currency=_current_user_currency()
            )
            if not is_valid:
                rejected_payments.append({"id": None, "reason": "invalid_amount"})
                continue

            # Verify bill exists and belongs to this database
            bill = db.session.get(Bill, bill_id)
            if not bill or bill.database_id != target_db.id:
                rejected_payments.append(
                    {"id": None, "reason": "invalid_bill_id", "data": payment_data}
                )
                continue

            new_payment = Payment(
                bill_id=bill_id,
                amount=payment_data["amount"],
                payment_date=payment_data["payment_date"],
                notes=payment_data.get("notes"),
            )
            db.session.add(new_payment)
            db.session.flush()
            accepted_payments.append(
                {
                    "id": new_payment.id,
                    "action": "created",
                    "client_ref": payment_data.get("client_ref"),
                }
            )

    # Process deletions (archive bills, delete payments)
    for bill_ref in bill_deletions:
        if not isinstance(bill_ref, dict):
            rejected_bills.append(
                {"id": bill_ref, "reason": "missing_base_updated_at"}
            )
            continue

        bill_id = bill_ref.get("id")
        if not _is_positive_integer_id(bill_id):
            rejected_bills.append({"id": bill_id, "reason": "invalid_id"})
            continue
        if bill_id in duplicate_bill_ids:
            rejected_bills.append(
                {"id": bill_id, "reason": "duplicate_entity_mutation"}
            )
            continue
        base_updated_at, timestamp_error = _parse_sync_timestamp(
            bill_ref.get("base_updated_at")
        )
        if timestamp_error:
            rejected_bills.append({"id": bill_id, "reason": timestamp_error})
            continue

        bill = _get_bill_for_mutation(bill_id, required=False)
        if bill and bill.database_id == target_db.id:
            if _sync_timestamp_conflicts(base_updated_at, bill.last_updated):
                rejected_bills.append(
                    {
                        "id": bill_id,
                        "reason": "conflict",
                        "code": "resource_conflict",
                        "server_data": _bill_conflict_data(bill),
                    }
                )
                continue
            bill.archived = True
            accepted_bills.append({"id": bill_id, "action": "archived"})

    for payment_ref in payment_deletions:
        if not isinstance(payment_ref, dict):
            rejected_payments.append(
                {"id": payment_ref, "reason": "missing_base_updated_at"}
            )
            continue

        payment_id = payment_ref.get("id")
        if not _is_positive_integer_id(payment_id):
            rejected_payments.append({"id": payment_id, "reason": "invalid_id"})
            continue
        if payment_id in duplicate_payment_ids:
            rejected_payments.append(
                {"id": payment_id, "reason": "duplicate_entity_mutation"}
            )
            continue
        base_updated_at, timestamp_error = _parse_sync_timestamp(
            payment_ref.get("base_updated_at")
        )
        if timestamp_error:
            rejected_payments.append({"id": payment_id, "reason": timestamp_error})
            continue

        payment = _get_payment_for_mutation(payment_id, required=False)
        if payment:
            bill = db.session.get(Bill, payment.bill_id)
            if bill and bill.database_id == target_db.id:
                if _sync_timestamp_conflicts(base_updated_at, payment.updated_at):
                    rejected_payments.append(
                        {
                            "id": payment_id,
                            "reason": "conflict",
                            "code": "resource_conflict",
                            "server_data": _payment_conflict_data(payment),
                        }
                    )
                    continue
                db.session.delete(payment)
                accepted_payments.append({"id": payment_id, "action": "deleted"})

    server_time = _isoformat_utc(datetime.datetime.now(datetime.timezone.utc))
    response_payload = {
        "success": True,
        "data": {
            "accepted_bills": accepted_bills,
            "rejected_bills": rejected_bills,
            "accepted_payments": accepted_payments,
            "rejected_payments": rejected_payments,
            "server_time": server_time,
        },
    }
    replay = _commit_with_client_mutation(mutation, response_payload)
    if replay:
        return replay
    return jsonify(response_payload)


@api_v2_bp.route("/sync", methods=["GET"])
@jwt_required
def jwt_sync():
    """
    Get changes since a given timestamp for offline sync.

    Query params:
    - since: ISO timestamp (required) - get changes after this time
    - include_archived: bool (optional) - include archived bills

    Returns bills and payments modified after the given timestamp.
    """
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    target_db = Database.query.filter_by(name=g.jwt_db_name).first()
    if not target_db:
        return jsonify({"success": False, "error": "Database not found"}), 404

    since_str = request.args.get("since")
    if not since_str:
        return jsonify(
            {"success": False, "error": "since parameter is required (ISO timestamp)"}
        ), 400

    try:
        since = datetime.datetime.fromisoformat(since_str.replace("Z", "+00:00"))
    except ValueError:
        return jsonify(
            {"success": False, "error": "Invalid since timestamp format. Use ISO 8601."}
        ), 400

    include_archived = request.args.get("include_archived", "false").lower() == "true"

    # Get bills modified after since timestamp
    bill_query = Bill.query.filter(
        Bill.database_id == target_db.id, Bill.last_updated > since
    )
    if not include_archived:
        bill_query = bill_query.filter_by(archived=False)
    bills = bill_query.all()

    # Get bill IDs for payment query
    all_bill_ids = [b.id for b in Bill.query.filter_by(database_id=target_db.id).all()]

    # Get payments modified after since timestamp
    payments = (
        Payment.query.filter(
            Payment.bill_id.in_(all_bill_ids), Payment.updated_at > since
        ).all()
        if all_bill_ids
        else []
    )

    # Format response
    bills_data = [
        {
            "id": b.id,
            "name": b.name,
            "amount": b.amount,
            "varies": b.is_variable,
            "frequency": b.frequency,
            "frequency_type": b.frequency_type,
            "frequency_config": b.frequency_config,
            "next_due": b.due_date,
            "auto_payment": b.auto_pay,
            "icon": b.icon,
            "type": b.type,
            "account": b.account,
            "category": b.category,
            "notes": b.notes,
            "reminder_enabled": b.reminder_enabled,
            "reminder_days": parse_reminder_days(b.reminder_days),
            "archived": b.archived,
            "last_updated": b.last_updated.isoformat() if b.last_updated else None,
        }
        for b in bills
    ]

    payments_data = [
        {
            "id": p.id,
            "bill_id": p.bill_id,
            "amount": p.amount,
            "payment_date": p.payment_date,
            "notes": p.notes,
            "created_at": p.created_at.isoformat() if p.created_at else None,
            "updated_at": p.updated_at.isoformat() if p.updated_at else None,
        }
        for p in payments
    ]

    # Server timestamp for next sync
    server_time = _isoformat_utc(datetime.datetime.now(datetime.timezone.utc))

    return jsonify(
        {
            "success": True,
            "data": {
                "bills": bills_data,
                "payments": payments_data,
                "server_time": server_time,
                "has_more": False,  # For future pagination
            },
        }
    )


@api_v2_bp.route("/sync/full", methods=["GET"])
@jwt_required
def jwt_sync_full():
    """
    Get full data dump for initial sync or recovery.

    Returns all bills and payments for the selected database.
    """
    if not g.jwt_db_name:
        return jsonify({"success": False, "error": "X-Database header required"}), 400

    target_db = Database.query.filter_by(name=g.jwt_db_name).first()
    if not target_db:
        return jsonify({"success": False, "error": "Database not found"}), 404

    include_archived = request.args.get("include_archived", "false").lower() == "true"

    # Get all bills
    bill_query = Bill.query.filter_by(database_id=target_db.id)
    if not include_archived:
        bill_query = bill_query.filter_by(archived=False)
    bills = bill_query.order_by(Bill.due_date).all()

    # Get all payments
    bill_ids = [b.id for b in bills]
    payments = (
        Payment.query.filter(Payment.bill_id.in_(bill_ids)).all() if bill_ids else []
    )

    # Format response
    bills_data = [
        {
            "id": b.id,
            "name": b.name,
            "amount": b.amount,
            "varies": b.is_variable,
            "frequency": b.frequency,
            "frequency_type": b.frequency_type,
            "frequency_config": b.frequency_config,
            "next_due": b.due_date,
            "auto_payment": b.auto_pay,
            "icon": b.icon,
            "type": b.type,
            "account": b.account,
            "category": b.category,
            "notes": b.notes,
            "reminder_enabled": b.reminder_enabled,
            "reminder_days": parse_reminder_days(b.reminder_days),
            "archived": b.archived,
            "last_updated": b.last_updated.isoformat() if b.last_updated else None,
        }
        for b in bills
    ]

    payments_data = [
        {
            "id": p.id,
            "bill_id": p.bill_id,
            "amount": p.amount,
            "payment_date": p.payment_date,
            "notes": p.notes,
            "created_at": p.created_at.isoformat() if p.created_at else None,
            "updated_at": p.updated_at.isoformat() if p.updated_at else None,
        }
        for p in payments
    ]

    server_time = _isoformat_utc(datetime.datetime.now(datetime.timezone.utc))

    return jsonify(
        {
            "success": True,
            "data": {
                "bills": bills_data,
                "payments": payments_data,
                "server_time": server_time,
            },
        }
    )


# --- Telemetry consent helpers ---


def _get_or_create_telemetry_settings():
    """Return the singleton consent row, conservatively deriving legacy state."""
    settings = db.session.get(TelemetrySettings, 1)
    if settings:
        return settings

    owners = User.query.filter(
        User.role == 'admin',
        User.created_by_id.is_(None),
    ).order_by(User.id).all()
    disabled_owner = next(
        (owner for owner in owners if owner.telemetry_opt_out is True),
        None,
    )
    accepted_owner = next(
        (
            owner for owner in owners
            if owner.telemetry_notice_shown_at
            and owner.telemetry_opt_out is not True
        ),
        None,
    )

    if disabled_owner:
        state = 'disabled'
        decided_by = disabled_owner
        decided_at = (
            disabled_owner.telemetry_notice_shown_at
            or datetime.datetime.now(datetime.timezone.utc)
        )
    elif accepted_owner:
        state = 'enabled'
        decided_by = accepted_owner
        decided_at = accepted_owner.telemetry_notice_shown_at
    else:
        state = 'pending'
        decided_by = None
        decided_at = None

    settings = TelemetrySettings(
        id=1,
        state=state,
        decided_by_user_id=decided_by.id if decided_by else None,
        decided_at=decided_at,
    )
    db.session.add(settings)
    db.session.commit()
    return settings


def _set_telemetry_consent(user, state):
    settings = _get_or_create_telemetry_settings()
    settings.state = state
    settings.decided_by_user_id = user.id
    settings.decided_at = datetime.datetime.now(datetime.timezone.utc)
    settings.updated_at = settings.decided_at
    db.session.commit()
    return settings


def _telemetry_notice_config(settings=None):
    """Return the effective instance-wide telemetry configuration."""
    config = {
        "telemetry_enabled": os.environ.get("TELEMETRY_ENABLED", "true").lower()
        == "true",
        "deployment_mode": DEPLOYMENT_MODE,
    }
    if settings:
        config["consent_state"] = settings.state
    return config


# --- Telemetry Consent Endpoints (V2 - JWT Auth) ---


@api_v2_bp.route("/telemetry/notice", methods=["GET"])
@jwt_required
def get_telemetry_notice():
    """
    Check if user needs to see telemetry notice.

    Returns notice status and telemetry configuration.
    """
    user = User.query.get(g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    # Only account owners see/manage telemetry settings
    if not user.is_account_owner:
        return jsonify(
            {
                "success": True,
                "data": {"show_notice": False, "reason": "not_account_owner"},
            }
        )

    settings = _get_or_create_telemetry_settings()
    telemetry_config = _telemetry_notice_config(settings)

    if not telemetry_config["telemetry_enabled"]:
        return jsonify(
            {
                "success": True,
                "data": {
                    "show_notice": False,
                    "reason": "globally_disabled",
                    **telemetry_config,
                },
            }
        )

    if settings.state != 'pending':
        return jsonify(
            {
                "success": True,
                "data": {
                    "show_notice": False,
                    "opted_out": settings.state == 'disabled',
                    "notice_shown_at": settings.decided_at.isoformat()
                    if settings.decided_at
                    else None,
                    **telemetry_config,
                },
            }
        )

    # User needs to see the notice
    return jsonify(
        {
            "success": True,
            "data": {
                "show_notice": True,
                **telemetry_config,
            },
        }
    )


@api_v2_bp.route("/telemetry/accept", methods=["POST"])
@jwt_operator_required
def accept_telemetry():
    """Accept telemetry (dismiss notice without opting out)."""
    user = User.query.get(g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    if not user.is_account_owner:
        return jsonify(
            {"success": False, "error": "Only account owners can manage telemetry"}
        ), 403

    _set_telemetry_consent(user, 'enabled')

    logger.info(f"User {user.username} accepted telemetry")

    return jsonify(
        {
            "success": True,
            "data": {
                "message": "Telemetry accepted",
                "opted_out": False,
                "consent_state": "enabled",
            },
        }
    )


@api_v2_bp.route("/telemetry/opt-out", methods=["POST"])
@jwt_operator_required
def opt_out_telemetry():
    """Opt out of telemetry."""
    user = User.query.get(g.jwt_user_id)
    if not user:
        return jsonify({"success": False, "error": "User not found"}), 404

    if not user.is_account_owner:
        return jsonify(
            {"success": False, "error": "Only account owners can manage telemetry"}
        ), 403

    _set_telemetry_consent(user, 'disabled')

    logger.info(f"User {user.username} opted out of telemetry")

    return jsonify(
        {
            "success": True,
            "data": {
                "message": "Telemetry disabled",
                "opted_out": True,
                "consent_state": "disabled",
            },
        }
    )


# --- SPA Catch-all Routes ---


def get_client_dir():
    """Return the path to the client directory (dist for production, client for dev)."""
    dist_dir = os.path.join(os.path.dirname(__file__), "..", "web", "dist")
    if os.path.exists(dist_dir):
        return dist_dir
    return os.path.join(os.path.dirname(__file__), "..", "web")


def get_well_known_dir():
    """Return built association files in production, or their source in development."""
    built_dir = os.path.join(get_client_dir(), ".well-known")
    if os.path.isdir(built_dir):
        return built_dir
    return os.path.join(
        os.path.dirname(__file__), "..", "web", "public", ".well-known"
    )


@spa_bp.route("/", methods=["GET"])
def index():
    return send_from_directory(get_client_dir(), "index.html")


@spa_bp.route("/.well-known/assetlinks.json", methods=["GET"])
def android_asset_links():
    """Publish the signed Android app association for links and passkeys."""
    return send_from_directory(get_well_known_dir(), "assetlinks.json")


@spa_bp.route("/.well-known/apple-app-site-association", methods=["GET"])
def apple_app_site_association():
    """Publish the signed iOS association for universal links and passkeys."""
    return send_from_directory(
        get_well_known_dir(),
        "apple-app-site-association",
        mimetype="application/json",
    )


@spa_bp.route("/auth/callback", methods=["POST"])
def oauth_callback_form_post_bridge():
    """Bridge IdP form_post callbacks to the SPA GET callback route."""
    params = {}
    for key in ("code", "state", "error", "error_description"):
        value = request.form.get(key)
        if value:
            params[key] = value

    from urllib.parse import urlencode

    query = urlencode(params)
    target = "/auth/callback"
    if _is_ios_app_oauth_form_post(params.get("state")):
        target = "/auth/callback/complete"
    if query:
        target = f"{target}?{query}"
    return redirect(target, code=303)


def _is_ios_app_oauth_form_post(state):
    """Whether a form_post callback belongs to a sign-in the iOS app started.

    The iOS sign-in sheet returns to the app when it reaches the registered
    https callback address, and it matches by URL alone. A form_post arrives at
    that same address, so the sheet would stop there and drop the posted code.
    The iOS app therefore waits on a separate address for these answers.
    Android returns through its verified app link on /auth/callback, and the
    web app reads /auth/callback itself, so both keep that address.
    """
    if not state or "android" in request.headers.get("User-Agent", "").lower():
        return False
    payload = _decode_oauth_state(state)
    return bool(
        payload
        and payload.get("client_challenge")
        and str(payload.get("redirect_uri") or "").startswith("https://")
    )


@spa_bp.route("/<path:path>", methods=["GET"])
def serve_static(path):
    client_dir = get_client_dir()
    # Use safe_join to prevent path traversal attacks
    full_path = safe_join(client_dir, path)
    if full_path and os.path.exists(full_path) and os.path.isfile(full_path):
        return send_from_directory(client_dir, path)
    return send_from_directory(client_dir, "index.html")


# --- Application Factory ---


def create_app():
    init_crash_reporting(SERVER_VERSION)
    app = Flask(__name__, static_folder=None)
    app.url_map.strict_slashes = False
    app.config["MAX_CONTENT_LENGTH"] = int(
        os.environ.get("MAX_REQUEST_BYTES", str(1024 * 1024))
    )

    # Get DATABASE_URL and convert to psycopg3 dialect if needed
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is required")
    if db_url.startswith("postgresql://"):
        db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)
    app.config["SQLALCHEMY_DATABASE_URI"] = db_url
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    # Check pooled connections before use so a PostgreSQL restart does not
    # hand a dead connection to the next request (HTTP 500 AdminShutdown).
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}

    # CORS Configuration with sensible defaults
    # Priority: ALLOWED_ORIGINS env var > APP_URL > localhost (development)
    allowed_origins_env = os.environ.get("ALLOWED_ORIGINS", "")
    app_url = os.environ.get("APP_URL", "")

    if allowed_origins_env:
        # Use explicit ALLOWED_ORIGINS if set (comma-separated list)
        allowed_origins = [
            origin.strip()
            for origin in allowed_origins_env.split(",")
            if origin.strip()
        ]
    elif app_url:
        # Use APP_URL for single-origin setup (typical for production)
        allowed_origins = [app_url]
    else:
        # Default to localhost for development
        allowed_origins = [
            "http://localhost:5173",  # Vite dev server
            "http://localhost:5001",  # Flask dev server
            "http://127.0.0.1:5173",
            "http://127.0.0.1:5001",
        ]

    logger.info(f"CORS allowed origins: {allowed_origins}")
    CORS(app, origins=allowed_origins, supports_credentials=True)
    db.init_app(app)
    Migrate(app, db)

    # Initialize telemetry and scheduler
    telemetry.init_app(app, db)
    scheduler.init_app(app)

    # Initialize rate limiter
    limiter.init_app(app)

    # Security headers with Talisman (only in production - check for production URL or explicit env var)
    is_production = _is_production_security_mode()
    if is_production:
        product_analytics_sources = analytics_sources(os.environ.get("UMAMI_SCRIPT_URL", ""))
        Talisman(
            app,
            force_https=True,
            strict_transport_security=True,
            strict_transport_security_max_age=31536000,
            content_security_policy={
                "default-src": "'self'",
                "script-src": [
                    "'self'",
                    *product_analytics_sources,
                ],
                "style-src": ["'self'", "'unsafe-inline'"],
                "img-src": ["'self'", "data:", "billmanager.app"],
                "connect-src": [
                    "'self'",
                    *product_analytics_sources,
                ],
                "frame-ancestors": "'none'",  # Prevent clickjacking
                "form-action": "'self'",  # Prevent form hijacking
                "base-uri": "'self'",  # Prevent base tag injection
                "object-src": "'none'",  # Prevent plugin-based attacks (Flash, Java)
            },
            referrer_policy="strict-origin-when-cross-origin",
            x_content_type_options=True,
            x_xss_protection=True,
            frame_options="DENY",  # Additional clickjacking protection
        )

    # Add request logging middleware (controlled by LOG_REQUESTS env var)
    # Also adds X-Request-ID header for request tracing
    request_logging_middleware(app)

    @app.route(
        "/api/<path:path>",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    def api_not_found(path):
        """Return JSON for removed or unknown API routes instead of the SPA shell."""
        return jsonify({"success": False, "error": "API endpoint not found"}), 404

    # Register the v2 API before the SPA fallback.
    app.register_blueprint(api_v2_bp)

    # Register telemetry receiver (only on production server for collecting telemetry)
    enable_telemetry_receiver = (
        os.environ.get("ENABLE_TELEMETRY_RECEIVER", "false").lower() == "true"
    )
    if enable_telemetry_receiver:
        from services.telemetry_receiver import telemetry_receiver_bp

        app.register_blueprint(telemetry_receiver_bp)
        logger.info(
            "📊 Telemetry receiver enabled - this server will collect installation statistics"
        )

    app.register_blueprint(spa_bp)

    with app.app_context():
        try:
            logger.info("🗺️  Registered Routes:")
            for rule in app.url_map.iter_rules():
                logger.info(f"    {rule.methods} {rule.rule} -> {rule.endpoint}")
            db.create_all()
            migrate_sqlite_to_pg(app)

            # Detect fresh install BEFORE running migrations
            # Fresh install = no users AND no schema_migrations table
            from sqlalchemy import inspect as sa_inspect

            inspector = sa_inspect(db.engine)
            is_fresh_install = (
                "schema_migrations" not in inspector.get_table_names()
                and User.query.count() == 0
            )

            # Run any pending database migrations (skip on fresh install - schema is already current)
            logger.info("🔄 Checking for pending database migrations...")
            if is_fresh_install:
                from db_migrations import (
                    ensure_migrations_table,
                    record_migration,
                    MIGRATIONS,
                )

                ensure_migrations_table(db)
                for version, description, _ in MIGRATIONS:
                    record_migration(db, version, description)
                logger.info(
                    f"✨ Fresh install - marked {len(MIGRATIONS)} migrations as applied (schema already current)"
                )
            else:
                run_pending_migrations(db)

            # First-run detection: only create defaults if NO users exist
            user_count = User.query.count()
            if user_count == 0:
                logger.info(
                    "🚀 First run detected - creating default admin and database"
                )
                # Generate secure random password for first admin
                initial_password = secrets.token_urlsafe(12)
                admin = User(
                    username="admin", role="admin", password_change_required=True
                )
                admin.set_password(initial_password)
                db.session.add(admin)
                p_db = Database(
                    name="personal",
                    display_name="Personal Finances",
                    description="Personal bills and expenses",
                )
                db.session.add(p_db)
                db.session.flush()  # Get IDs before linking
                admin.accessible_databases.append(p_db)
                db.session.commit()
                # Print credentials to stderr so Docker logs capture them
                import sys

                print("\n" + "=" * 60, file=sys.stderr)
                print("🔐 INITIAL ADMIN CREDENTIALS (save these now!)", file=sys.stderr)
                print(f"   Username: admin", file=sys.stderr)
                print(
                    "   Password: [REDACTED - read from ADMIN_INITIAL_PASSWORD env]",
                    file=sys.stderr,
                )
                print(
                    "   You will be required to change this password on first login.",
                    file=sys.stderr,
                )
                print("=" * 60 + "\n", file=sys.stderr)
                logger.info("✅ Default admin and database created")
            else:
                logger.info(
                    f"📦 Existing installation detected ({user_count} users) - skipping default creation"
                )
        except Exception as e:
            logger.error(f"❌ Startup Error: {e}")

    # Start background scheduler for telemetry and other periodic tasks
    try:
        scheduler.start()
        logger.info("✅ Background scheduler started")
    except Exception as e:
        logger.error(f"Failed to start scheduler: {e}")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001)  # nosec B104 - dev server bind
