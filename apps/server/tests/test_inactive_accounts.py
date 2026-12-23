"""Removal of SaaS accounts nobody has used for 180 days."""

from datetime import datetime, timedelta, timezone

import pytest

import config
from models import Bill, Database, RefreshToken, StoreSubscription, Subscription, User, db
from services import email as email_service, inactive_accounts

pytestmark = pytest.mark.skipif(
    not config.is_saas(), reason="requires a SaaS-mode application process"
)

NOW = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _ago(days):
    return NOW - timedelta(days=days)


@pytest.fixture
def warnings(monkeypatch):
    sent = []

    def send(email, username, removal_date):
        sent.append((email, removal_date))
        return True

    monkeypatch.setattr(inactive_accounts, "INACTIVE_ACCOUNT_REMOVAL_ENABLED", True)
    monkeypatch.setattr(inactive_accounts, "send_inactivity_warning_email", send)
    return sent


def _account(db_session, name="stale", *, idle=400, warned=None, creator=None):
    """An account last used `idle` days ago and warned `warned` days ago."""
    user = User(
        username=name,
        email=f"{name}@test.com",
        role="user" if creator else "admin",
        created_by_id=creator.id if creator else None,
        created_at=_ago(500),
        last_login_at=_ago(idle),
        inactivity_warned_at=None if warned is None else _ago(warned),
    )
    db_session.add(user)
    db_session.commit()
    return user


def _run():
    counts = inactive_accounts.process_inactive_accounts(NOW)
    db.session.expire_all()
    return counts


def test_long_idle_account_is_warned_before_it_is_removed(db_session, warnings):
    user_id = _account(db_session).id

    assert _run() == {"warned": 1, "removed": 0, "failed": 0}
    deadline = NOW + timedelta(days=30)
    assert warnings == [
        ("stale@test.com", f"{deadline:%B} {deadline.day}, {deadline.year}")
    ]
    assert db.session.get(User, user_id).inactivity_warned_at == NOW

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}
    assert len(warnings) == 1


def test_warned_account_and_all_data_are_removed(db_session, warnings):
    owner = _account(db_session, idle=180, warned=30)
    member = _account(db_session, "member", creator=owner)
    database = Database(name="stale-db", display_name="Stale", owner_id=owner.id)
    bill = Bill(
        database=database, name="Rent", amount=1, frequency="monthly",
        due_date="2026-01-01", type="expense",
    )
    db_session.add_all([database, bill])
    db_session.commit()
    ids = [(User, owner.id), (User, member.id), (Database, database.id), (Bill, bill.id)]
    bystander_id = _account(db_session, "bystander", idle=1).id

    assert _run() == {"warned": 0, "removed": 1, "failed": 0}
    assert all(db.session.get(model, row_id) is None for model, row_id in ids)
    assert db.session.get(User, bystander_id) is not None


@pytest.mark.parametrize("idle,warned", [(179, 30), (400, 29)])
def test_account_is_kept_until_both_periods_have_passed(
    db_session, warnings, idle, warned
):
    user_id = _account(db_session, idle=idle, warned=warned).id

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}
    assert db.session.get(User, user_id) is not None


def test_token_refresh_counts_as_activity(db_session, warnings):
    """Clients stay signed in by refreshing, without a new login."""
    user = _account(db_session, warned=40)
    db_session.add(RefreshToken(
        user_id=user.id, token_hash="t", expires_at=_ago(-6), created_at=_ago(1)
    ))
    db_session.commit()

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}
    assert warnings == []


def test_managed_user_activity_keeps_the_account(db_session, warnings):
    owner = _account(db_session, warned=40)
    _account(db_session, "member", idle=2, creator=owner)

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}


def test_warning_from_an_earlier_absence_does_not_count(db_session, warnings):
    user_id = _account(db_session, idle=370, warned=390).id

    assert _run() == {"warned": 1, "removed": 0, "failed": 0}
    assert db.session.get(User, user_id) is not None


@pytest.mark.parametrize("plan", [
    {"tier": "pro", "status": "active"},
    {"tier": "pro", "status": "past_due", "stripe_subscription_id": "sub_1"},
])
def test_stripe_plans_are_exempt(db_session, warnings, plan):
    user = _account(db_session, warned=40)
    db_session.add(Subscription(user_id=user.id, **plan))
    db_session.commit()

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}


def test_renewing_store_subscription_is_exempt(db_session, warnings):
    user = _account(db_session, warned=40)
    db_session.add(StoreSubscription(
        user_id=user.id, provider="app_store", store_key="k", product_id="p",
        status="billing_retry", auto_renew=True, expires_at=_ago(1),
    ))
    db_session.commit()

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}


def test_expired_trial_is_not_exempt(db_session, warnings):
    user = _account(db_session, warned=40)
    db_session.add(Subscription(
        user_id=user.id, tier="free", status="trialing", trial_ends_at=_ago(370)
    ))
    db_session.commit()

    assert _run()["removed"] == 1


def test_instance_operator_is_exempt(db_session, warnings, monkeypatch):
    user = _account(db_session, warned=40)
    monkeypatch.setenv("INSTANCE_OPERATOR_USER_IDS", str(user.id))

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}


def test_unsent_warning_is_retried_and_never_leads_to_removal(
    db_session, warnings, monkeypatch
):
    user_id = _account(db_session).id
    monkeypatch.setattr(
        inactive_accounts, "send_inactivity_warning_email", lambda *args: False
    )

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}
    assert db.session.get(User, user_id).inactivity_warned_at is None


def test_one_failing_account_does_not_block_the_rest(
    db_session, warnings, monkeypatch
):
    failing_id = _account(db_session, "failing", warned=40).id
    other_id = _account(db_session, "other", warned=40).id
    import app

    erase = app._erase_account

    def fail_first(owner_id):
        if owner_id == failing_id:
            raise app.AccountErasureError("provider unavailable")
        erase(owner_id)

    monkeypatch.setattr(app, "_erase_account", fail_first)

    assert _run() == {"warned": 0, "removed": 1, "failed": 1}
    assert db.session.get(User, failing_id) is not None
    assert db.session.get(User, other_id) is None


def test_nothing_happens_unless_enabled(db_session, warnings, monkeypatch):
    monkeypatch.setattr(inactive_accounts, "INACTIVE_ACCOUNT_REMOVAL_ENABLED", False)
    user_id = _account(db_session, warned=40).id

    assert _run() == {"warned": 0, "removed": 0, "failed": 0}
    assert db.session.get(User, user_id) is not None


def test_warning_email_states_the_date_and_escapes_the_username(monkeypatch):
    sent = []
    monkeypatch.setattr(
        email_service, "send_email", lambda *args: sent.append(args) or True
    )

    assert email_service.send_inactivity_warning_email(
        "a@test.com", "<b>x</b>", "January 22, 2027"
    )
    to, subject, html = sent[0]
    assert to == "a@test.com"
    assert "January 22, 2027" in subject and "January 22, 2027" in html
    assert "<b>x</b>" not in html
    assert "/login" in html
