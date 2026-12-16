"""Provider-neutral persistence for App Store and Google Play subscriptions."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from models import StoreNotificationEvent, StoreSubscription, User, db


@dataclass(frozen=True)
class StoreState:
    """Subscription state read from a store's server API (never from a client)."""
    provider: str
    store_key: str
    product_id: str
    tier: str
    interval: str
    status: str
    expires_at: Optional[datetime]
    auto_renew: Optional[bool]
    environment: str
    account_token: Optional[str]
    # Google Play: an upgrade/resubscribe token replaces this earlier token.
    replaces_key: Optional[str] = None


class StoreOwnershipError(Exception):
    """The store subscription is already bound to another account."""


def ms_to_datetime(value) -> Optional[datetime]:
    """Store epoch milliseconds as naive UTC, like the rest of the schema."""
    if value is None:
        return None
    return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).replace(tzinfo=None)


def user_for_account_token(token) -> Optional[User]:
    if not isinstance(token, str) or not token:
        return None
    return User.query.filter(
        db.func.lower(User.store_account_token) == token.lower()
    ).first()


def tokens_match(expected, actual) -> bool:
    return (
        isinstance(expected, str)
        and isinstance(actual, str)
        and bool(expected)
        and expected.lower() == actual.lower()
    )


def _lock(provider, store_key):
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"store-subscription:{provider}:{store_key}"},
    )


def find_store_subscription(provider, store_key, for_update=False):
    statement = select(StoreSubscription).where(
        StoreSubscription.provider == provider,
        StoreSubscription.store_key == store_key,
    )
    if for_update:
        statement = statement.with_for_update()
    return db.session.execute(statement).scalars().first()


def upsert_store_subscription(user, state: StoreState) -> StoreSubscription:
    """Write the store's current state for this account. Caller commits.

    Raises StoreOwnershipError when the subscription belongs to another account.
    """
    _lock(state.provider, state.store_key)
    row = find_store_subscription(state.provider, state.store_key, for_update=True)
    if row is None and state.replaces_key:
        _lock(state.provider, state.replaces_key)
        row = find_store_subscription(state.provider, state.replaces_key, for_update=True)
        if row is not None and row.user_id != user.id:
            raise StoreOwnershipError()
        if row is not None:
            row.store_key = state.store_key
    if row is not None and row.user_id != user.id:
        raise StoreOwnershipError()
    if row is None:
        row = StoreSubscription(
            user_id=user.id, provider=state.provider, store_key=state.store_key,
        )
        db.session.add(row)
    row.product_id = state.product_id
    row.tier = state.tier
    row.billing_interval = state.interval
    row.status = state.status
    row.expires_at = state.expires_at
    row.auto_renew = state.auto_renew
    row.environment = state.environment
    row.last_event_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    db.session.flush()
    return row


def notification_already_handled(provider, event_id) -> bool:
    return db.session.execute(
        select(StoreNotificationEvent.id).where(
            StoreNotificationEvent.provider == provider,
            StoreNotificationEvent.event_id == event_id,
        )
    ).first() is not None


def record_notification_and_commit(provider, event_id) -> bool:
    """Record a handled notification with the state it wrote, atomically.

    Returns False when a concurrent delivery recorded it first; that delivery's
    state is already committed, so this one is rolled back.
    """
    db.session.add(StoreNotificationEvent(provider=provider, event_id=event_id))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False
    return True


def store_state_response(row: StoreSubscription) -> dict:
    return {
        "provider": row.provider,
        "status": row.status,
        "entitled": row.entitles_pro,
        "billing_interval": row.billing_interval,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "auto_renew": row.auto_renew,
        "environment": row.environment,
    }
