"""
Removal of inactive SaaS accounts.

An account is the owner plus every user they manage. It is removed when nobody
in it has used BillManager for INACTIVE_ACCOUNT_DAYS and the owner was emailed
at least INACTIVE_ACCOUNT_NOTICE_DAYS earlier. Accounts with a paid or
complimentary plan, and instance operators, are never removed.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select

from config import (
    INACTIVE_ACCOUNT_DAYS,
    INACTIVE_ACCOUNT_NOTICE_DAYS,
    INACTIVE_ACCOUNT_REMOVAL_ENABLED,
)
from models import RefreshToken, User, db
from services.email import send_inactivity_warning_email

logger = logging.getLogger(__name__)

INACTIVE_AFTER = timedelta(days=INACTIVE_ACCOUNT_DAYS)
NOTICE_PERIOD = timedelta(days=INACTIVE_ACCOUNT_NOTICE_DAYS)


def _last_activity(user_ids):
    """Latest use by any of the users.

    last_login_at alone is not enough: clients stay signed in by rotating their
    refresh token, so a daily user may not log in again for years. Each
    rotation inserts a refresh token row.
    """
    last_login, created = db.session.execute(
        select(func.max(User.last_login_at), func.max(User.created_at)).where(
            User.id.in_(user_ids)
        )
    ).one()
    last_refresh = db.session.execute(
        select(func.max(RefreshToken.created_at)).where(
            RefreshToken.user_id.in_(user_ids)
        )
    ).scalar()
    return max(value for value in (last_login, created, last_refresh) if value)


def _has_plan(user):
    """Whether the user has Pro, or a subscription that could still bill."""
    from app import TERMINAL_STRIPE_SUBSCRIPTION_STATUSES, get_user_effective_tier

    if get_user_effective_tier(user) == "pro":
        return True
    subscription = user.subscription
    if (
        subscription
        and subscription.stripe_subscription_id
        and subscription.status not in TERMINAL_STRIPE_SUBSCRIPTION_STATUSES
    ):
        return True
    return any(
        store.auto_renew is not False and store.status not in {"expired", "revoked"}
        for store in user.store_subscriptions
    )


def _process_account(owner_id, now):
    """Warn or remove one account. Returns 'warned', 'removed' or None."""
    from app import _erase_account, _is_instance_operator, _lock_account_users

    # The locks stop anyone in the account from signing in between this check
    # and the deletion.
    users, _ = _lock_account_users(owner_id)
    owner = users[0]
    last_activity = _last_activity([user.id for user in users])
    if (
        now - last_activity < INACTIVE_AFTER - NOTICE_PERIOD
        or _is_instance_operator(owner)
        or any(_has_plan(user) for user in users)
    ):
        db.session.rollback()
        return None

    # A warning sent before the latest activity belongs to an earlier absence.
    warned_at = owner.inactivity_warned_at
    if warned_at and warned_at > last_activity:
        if now - last_activity >= INACTIVE_AFTER and now - warned_at >= NOTICE_PERIOD:
            # The erasure bulk-deletes rows that the plan check loaded; drop the
            # loaded copies so the session does not try to update them.
            db.session.expire_all()
            _erase_account(owner_id)
            return "removed"
        db.session.rollback()
        return None

    email, username = owner.email, owner.username
    db.session.rollback()  # Do not hold locks while sending email.
    removal_date = max(last_activity + INACTIVE_AFTER, now + NOTICE_PERIOD)
    if not email or not send_inactivity_warning_email(
        email, username, f"{removal_date:%B} {removal_date.day}, {removal_date.year}"
    ):
        logger.warning("Inactive account %s could not be warned; keeping it", owner_id)
        return None
    db.session.execute(
        db.update(User).where(User.id == owner_id).values(inactivity_warned_at=now)
    )
    db.session.commit()
    return "warned"


def process_inactive_accounts(now=None):
    """Warn owners of accounts nearing the limit and remove expired accounts."""
    counts = {"warned": 0, "removed": 0, "failed": 0}
    if not INACTIVE_ACCOUNT_REMOVAL_ENABLED:
        return counts

    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    warn_before = now - (INACTIVE_AFTER - NOTICE_PERIOD)
    owner_ids = db.session.execute(
        select(User.id)
        .where(
            User.role == "admin",
            User.created_by_id.is_(None),
            User.created_at <= warn_before,
            or_(User.last_login_at.is_(None), User.last_login_at <= warn_before),
        )
        .order_by(User.id)
    ).scalars().all()
    db.session.rollback()

    for owner_id in owner_ids:
        try:
            outcome = _process_account(owner_id, now)
        except Exception:
            # One account must not block the rest; it is retried tomorrow.
            db.session.rollback()
            logger.exception("Failed to process inactive account %s", owner_id)
            outcome = "failed"
        if outcome:
            counts[outcome] += 1
            logger.info("Inactive account %s: %s", owner_id, outcome)
    return counts
