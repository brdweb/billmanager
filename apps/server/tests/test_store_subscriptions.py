"""Store (App Store / Google Play) subscriptions share one Pro entitlement with Stripe."""
import datetime
import uuid

import pytest

import app as server
import config
from models import StoreSubscription, Subscription, User, db


def _now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


@pytest.fixture
def saas(monkeypatch):
    monkeypatch.setattr(server, 'is_saas', lambda: True)
    monkeypatch.setattr(config, 'is_saas', lambda: True)


def _store(user, provider='app_store', status='active', days=30, auto_renew=True, key=None):
    store = StoreSubscription(
        user_id=user.id,
        provider=provider,
        store_key=key or f'key-{uuid.uuid4()}',
        product_id='billmanager_pro_monthly',
        tier='pro',
        billing_interval='monthly',
        status=status,
        expires_at=_now() + datetime.timedelta(days=days),
        auto_renew=auto_renew,
        environment='production',
    )
    db.session.add(store)
    db.session.commit()
    return store


@pytest.mark.parametrize('status,days,expected', [
    ('active', 3, True),
    ('in_grace_period', 1, True),
    ('active', -1, False),
    ('past_due', 3, False),
    ('paused', 3, False),
    ('expired', 3, False),
    ('revoked', 3, False),
    ('pending', 3, False),
])
def test_store_entitlement_requires_entitled_status_and_unexpired_period(
    db_session, admin_user, status, days, expected,
):
    assert _store(admin_user, status=status, days=days).entitles_pro is expected


def test_store_subscription_grants_pro_without_stripe(saas, db_session, admin_user):
    assert server.get_user_effective_tier(admin_user) == 'free'
    _store(admin_user, provider='google_play')
    db.session.refresh(admin_user)
    assert server.get_user_effective_tier(admin_user) == 'pro'


def test_store_subscription_overrides_expired_trial_row(saas, db_session, admin_user):
    db.session.add(Subscription(
        user_id=admin_user.id, status='trialing', tier='pro',
        trial_ends_at=_now() - datetime.timedelta(days=1),
    ))
    db.session.commit()
    db.session.refresh(admin_user)
    assert server.get_user_effective_tier(admin_user) == 'free'
    _store(admin_user)
    db.session.refresh(admin_user)
    assert server.get_user_effective_tier(admin_user) == 'pro'


def test_sub_user_inherits_owner_store_entitlement(saas, db_session, admin_user):
    member = User(username='member', role='user', email='member@test.com', created_by_id=admin_user.id)
    member.set_password('testpassword123')
    db.session.add(member)
    db.session.commit()
    _store(admin_user)
    db.session.refresh(admin_user)
    assert server.get_user_effective_tier(member.account_owner) == 'pro'


def test_status_reports_store_provider_and_token(saas, client, db_session, admin_user, admin_auth_headers):
    store = _store(admin_user, auto_renew=False, days=10)
    data = client.get('/api/v2/billing/status', headers=admin_auth_headers).get_json()['data']
    assert data['provider'] == 'app_store'
    assert data['manage_via'] == 'app_store'
    assert data['effective_tier'] == 'pro'
    assert data['is_active'] is True
    assert data['has_subscription'] is True
    assert data['cancel_at_period_end'] is True
    assert data['billing_interval'] == 'monthly'
    assert data['duplicate_subscriptions'] is False
    assert data['can_manage_subscription'] is False
    token = data['store_account_token']
    assert str(uuid.UUID(token)) == token
    # The token is stable and store identifiers stay private.
    again = client.get('/api/v2/billing/status', headers=admin_auth_headers).get_json()['data']
    assert again['store_account_token'] == token
    assert store.store_key not in client.get(
        '/api/v2/billing/status', headers=admin_auth_headers
    ).get_data(as_text=True)


def test_status_without_any_subscription_has_neutral_fields(saas, client, db_session, admin_user, admin_auth_headers):
    data = client.get('/api/v2/billing/status', headers=admin_auth_headers).get_json()['data']
    assert data['provider'] is None
    assert data['manage_via'] is None
    assert data['effective_tier'] == 'free'
    assert data['duplicate_subscriptions'] is False


def test_paid_stripe_and_store_are_flagged_as_duplicates(saas, client, db_session, admin_user, admin_auth_headers):
    db.session.add(Subscription(
        user_id=admin_user.id, status='active', tier='pro',
        stripe_customer_id='cus_unit', stripe_subscription_id='sub_unit',
        current_period_end=_now() + datetime.timedelta(days=5),
    ))
    db.session.commit()
    _store(admin_user, provider='google_play')
    data = client.get('/api/v2/billing/status', headers=admin_auth_headers).get_json()['data']
    assert data['duplicate_subscriptions'] is True
    # The paid Stripe subscription keeps describing the account's period.
    assert data['status'] == 'active'
    assert data['provider'] == 'google_play'


def test_sub_user_seat_works_through_owner_store_plan_without_token(saas, client, db_session, admin_user):
    _store(admin_user)
    member = User(username='member2', role='user', email='member2@test.com', created_by_id=admin_user.id)
    member.set_password('testpassword123')
    db.session.add(member)
    db.session.commit()
    token = server.create_access_token(member.id, member.role)
    headers = {'Authorization': f'Bearer {token}'}
    response = client.get('/api/v2/billing/status', headers=headers)
    # Managed seats need the owner's Pro plan; the store plan provides it.
    assert response.status_code == 200
    assert response.get_json()['data']['store_account_token'] is None


def test_stripe_checkout_refused_while_store_subscription_active(
    saas, client, db_session, admin_user, admin_auth_headers, monkeypatch,
):
    monkeypatch.setattr(server, 'get_billing_readiness', lambda: {'ready': True, 'billing_enabled': True, 'reason': 'ready'})

    def forbidden(*args, **kwargs):
        raise AssertionError('Checkout must not reach Stripe')

    monkeypatch.setattr(server, 'create_checkout_session', forbidden)
    _store(admin_user)
    response = client.post('/api/v2/billing/create-checkout', headers=admin_auth_headers, json={'interval': 'monthly'})
    assert response.status_code == 409
    assert response.get_json()['code'] == 'subscription_active_elsewhere'


def test_expired_store_subscription_does_not_block_checkout(
    saas, client, db_session, admin_user, admin_auth_headers, monkeypatch,
):
    monkeypatch.setattr(server, 'get_billing_readiness', lambda: {'ready': True, 'billing_enabled': True, 'reason': 'ready'})
    monkeypatch.setattr(server, 'create_checkout_session', lambda *a, **k: {
        'url': 'https://checkout.invalid/s', 'session_id': 'cs_unit', 'customer_id': 'cus_unit',
        'tier': 'pro', 'interval': 'monthly',
    })
    _store(admin_user, status='expired', days=-3)
    response = client.post('/api/v2/billing/create-checkout', headers=admin_auth_headers, json={'interval': 'monthly'})
    assert response.status_code == 200


def test_deleting_user_cascades_store_rows(db_session, admin_user):
    _store(admin_user)
    db.session.execute(db.text('DELETE FROM users WHERE id = :id'), {'id': admin_user.id})
    db.session.commit()
    assert db.session.query(StoreSubscription).count() == 0
