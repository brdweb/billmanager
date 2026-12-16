"""App Store purchase verification and Server Notifications V2."""
import datetime
import uuid
from types import SimpleNamespace

import pytest

import app as server
import config
from models import StoreNotificationEvent, StoreSubscription, User, db
from services import app_store_service
from services.app_store_service import AppStoreError
from services.store_billing import StoreState

PRODUCTION = app_store_service.Environment.PRODUCTION
SANDBOX = app_store_service.Environment.SANDBOX


def _future(days=30):
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)).replace(tzinfo=None)


def _ms(days):
    return int((datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)).timestamp() * 1000)


@pytest.fixture
def apple(monkeypatch):
    """SaaS with App Store billing configured; store calls are replaced per test."""
    monkeypatch.setattr(server, 'is_saas', lambda: True)
    monkeypatch.setattr(config, 'is_saas', lambda: True)
    monkeypatch.setattr(app_store_service, 'is_configured', lambda: True)
    calls = SimpleNamespace(fetch=[], state=None, error=None)

    def verify(signed):
        if signed == 'bad':
            raise AppStoreError('invalid_signature')
        return PRODUCTION, SimpleNamespace(originalTransactionId='otx-1')

    def fetch(original_transaction_id, environment):
        calls.fetch.append((original_transaction_id, environment))
        if calls.error:
            raise AppStoreError(calls.error)
        return calls.state

    monkeypatch.setattr(app_store_service, 'verify_signed_transaction', verify)
    monkeypatch.setattr(app_store_service, 'fetch_state', fetch)
    return calls


def _state(token, status='active', key='otx-1', auto_renew=True, days=30):
    return StoreState(
        provider='app_store', store_key=key, product_id='billmanager_pro_monthly',
        tier='pro', interval='monthly', status=status, expires_at=_future(days),
        auto_renew=auto_renew, environment='production', account_token=token,
    )


def _token(client, headers):
    return client.get('/api/v2/billing/status', headers=headers).get_json()['data']['store_account_token']


def test_verify_records_subscription_and_grants_pro(apple, client, db_session, admin_user, admin_auth_headers):
    apple.state = _state(_token(client, admin_auth_headers).upper())
    response = client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers,
                           json={'signed_transaction': 'jws'})
    assert response.status_code == 200, response.get_json()
    data = response.get_json()['data']
    assert data['entitled'] is True
    assert data['status'] == 'active'
    assert apple.fetch == [('otx-1', PRODUCTION)]
    status = client.get('/api/v2/billing/status', headers=admin_auth_headers).get_json()['data']
    assert status['effective_tier'] == 'pro'
    assert status['provider'] == 'app_store'
    # Verifying again (restore) updates the same row.
    apple.state = _state(apple.state.account_token, auto_renew=False)
    assert client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers,
                       json={'signed_transaction': 'jws'}).status_code == 200
    rows = StoreSubscription.query.all()
    assert len(rows) == 1 and rows[0].auto_renew is False


def test_verify_rejects_purchase_for_another_account(apple, client, db_session, admin_user, admin_auth_headers):
    _token(client, admin_auth_headers)
    apple.state = _state(str(uuid.uuid4()))
    response = client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers,
                           json={'signed_transaction': 'jws'})
    assert response.status_code == 409
    assert response.get_json()['code'] == 'purchase_belongs_to_another_account'
    assert StoreSubscription.query.count() == 0


def test_verify_rejects_purchase_without_account_token(apple, client, db_session, admin_user, admin_auth_headers):
    apple.state = _state(None)
    response = client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers,
                           json={'signed_transaction': 'jws'})
    assert response.status_code == 409


def test_verify_refuses_subscription_bound_to_other_user(apple, client, db_session, admin_user, admin_auth_headers):
    other = User(username='other', role='admin', email='other@test.com')
    other.set_password('testpassword123')
    db.session.add(other)
    db.session.commit()
    db.session.add(StoreSubscription(
        user_id=other.id, provider='app_store', store_key='otx-1', product_id='billmanager_pro_monthly',
        status='active', expires_at=_future(), environment='production',
    ))
    db.session.commit()
    apple.state = _state(_token(client, admin_auth_headers))
    response = client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers,
                           json={'signed_transaction': 'jws'})
    assert response.status_code == 409
    assert StoreSubscription.query.one().user_id == other.id


@pytest.mark.parametrize('code,status', [
    ('invalid_signature', 400), ('unknown_product', 400), ('not_found', 400), ('unavailable', 502),
])
def test_verify_maps_store_failures(apple, client, db_session, admin_user, admin_auth_headers, code, status):
    apple.error = code
    response = client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers,
                           json={'signed_transaction': 'jws'})
    assert response.status_code == status
    assert response.get_json()['code'] == f'app_store_{code}'


def test_verify_rejects_invalid_signature(apple, client, db_session, admin_user, admin_auth_headers):
    response = client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers,
                           json={'signed_transaction': 'bad'})
    assert response.status_code == 400
    assert apple.fetch == []


def test_verify_requires_account_owner(apple, client, db_session, admin_user):
    admin_user.role = 'user'
    db.session.commit()
    headers = {'Authorization': f'Bearer {server.create_access_token(admin_user.id, "user")}'}
    response = client.post('/api/v2/billing/app-store/verify', headers=headers,
                           json={'signed_transaction': 'jws'})
    assert response.status_code == 403


def test_verify_unavailable_when_not_configured(client, db_session, admin_user, admin_auth_headers, monkeypatch):
    monkeypatch.setattr(app_store_service, 'is_configured', lambda: False)
    response = client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers,
                           json={'signed_transaction': 'jws'})
    assert response.status_code == 503


def _notify(monkeypatch, uuid_value, signed_transaction='jws', environment=PRODUCTION):
    notification = SimpleNamespace(
        notificationUUID=uuid_value,
        data=SimpleNamespace(signedTransactionInfo=signed_transaction),
    )
    monkeypatch.setattr(app_store_service, 'decode_notification', lambda payload: (environment, notification))


def test_notification_updates_existing_subscription(apple, client, db_session, admin_user, admin_auth_headers, monkeypatch):
    token = _token(client, admin_auth_headers)
    apple.state = _state(token)
    client.post('/api/v2/billing/app-store/verify', headers=admin_auth_headers, json={'signed_transaction': 'jws'})
    apple.state = _state(token, status='revoked')
    _notify(monkeypatch, 'n-1')
    response = client.post('/api/v2/webhooks/app-store', json={'signedPayload': 'payload'})
    assert response.status_code == 200
    assert StoreSubscription.query.one().status == 'revoked'
    status = client.get('/api/v2/billing/status', headers=admin_auth_headers).get_json()['data']
    assert status['effective_tier'] == 'free'
    # Redelivery is recognized without another App Store request.
    fetches = len(apple.fetch)
    again = client.post('/api/v2/webhooks/app-store', json={'signedPayload': 'payload'})
    assert again.get_json()['duplicate'] is True
    assert len(apple.fetch) == fetches


def test_notification_binds_new_subscription_by_account_token(apple, client, db_session, admin_user, admin_auth_headers, monkeypatch):
    apple.state = _state(_token(client, admin_auth_headers))
    _notify(monkeypatch, 'n-2')
    assert client.post('/api/v2/webhooks/app-store', json={'signedPayload': 'p'}).status_code == 200
    assert StoreSubscription.query.one().user_id == admin_user.id


def test_notification_for_unknown_account_is_acknowledged(apple, client, db_session, monkeypatch):
    apple.state = _state(str(uuid.uuid4()))
    _notify(monkeypatch, 'n-3')
    response = client.post('/api/v2/webhooks/app-store', json={'signedPayload': 'p'})
    assert response.status_code == 200 and response.get_json()['ignored'] is True
    assert StoreSubscription.query.count() == 0
    assert StoreNotificationEvent.query.count() == 1


def test_notification_without_transaction_is_acknowledged(apple, client, db_session, monkeypatch):
    _notify(monkeypatch, 'n-test', signed_transaction=None)
    response = client.post('/api/v2/webhooks/app-store', json={'signedPayload': 'p'})
    assert response.status_code == 200
    assert apple.fetch == []


def test_notification_retried_when_app_store_unavailable(apple, client, db_session, monkeypatch):
    apple.error = 'unavailable'
    _notify(monkeypatch, 'n-4')
    assert client.post('/api/v2/webhooks/app-store', json={'signedPayload': 'p'}).status_code == 503
    assert StoreNotificationEvent.query.count() == 0


def test_invalid_notification_signature_rejected(apple, client, db_session, monkeypatch):
    def reject(payload):
        raise AppStoreError('invalid_signature')
    monkeypatch.setattr(app_store_service, 'decode_notification', reject)
    assert client.post('/api/v2/webhooks/app-store', json={'signedPayload': 'p'}).status_code == 400


def test_sandbox_notification_fetches_from_sandbox(apple, client, db_session, admin_user, admin_auth_headers, monkeypatch):
    apple.state = _state(_token(client, admin_auth_headers))
    _notify(monkeypatch, 'n-5', environment=SANDBOX)
    client.post('/api/v2/webhooks/app-store', json={'signedPayload': 'p'})
    assert apple.fetch[-1] == ('otx-1', SANDBOX)


# --- Status mapping from Apple's signed data ---

def _tx(**overrides):
    values = dict(
        originalTransactionId='otx-9', productId='billmanager_pro_annual', expiresDate=_ms(10),
        revocationDate=None, appAccountToken='tok',
    )
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize('raw,expected', [(1, 'active'), (2, 'expired'), (3, 'past_due'), (4, 'in_grace_period'), (5, 'revoked')])
def test_apple_status_mapping(raw, expected):
    state = app_store_service.state_from_apple(raw, _tx(), None, PRODUCTION)
    assert state.status == expected
    assert state.interval == 'annual'
    assert state.environment == 'production'


def test_apple_revocation_and_renewal_fields():
    renewal = SimpleNamespace(rawAutoRenewStatus=0, gracePeriodExpiresDate=_ms(20))
    revoked = app_store_service.state_from_apple(1, _tx(revocationDate=_ms(-1)), renewal, SANDBOX)
    assert revoked.status == 'revoked'
    assert revoked.auto_renew is False
    assert revoked.environment == 'sandbox'
    grace = app_store_service.state_from_apple(4, _tx(expiresDate=_ms(-1)), renewal, PRODUCTION)
    assert grace.expires_at > _future(19)


def test_apple_unknown_product_rejected():
    with pytest.raises(AppStoreError) as raised:
        app_store_service.state_from_apple(1, _tx(productId='other'), None, PRODUCTION)
    assert raised.value.code == 'unknown_product'


def test_real_verifier_rejects_malformed_jws(monkeypatch):
    monkeypatch.setattr(app_store_service, 'APPLE_IAP_APP_APPLE_ID', '1234567890')
    monkeypatch.setattr(app_store_service, 'APPLE_IAP_ONLINE_CHECKS', False)
    app_store_service._verifier.cache_clear()
    try:
        for value in ('not-a-jws', 'a.b.c', '', None, 'x' * 20001):
            with pytest.raises(AppStoreError) as raised:
                app_store_service.verify_signed_transaction(value)
            assert raised.value.code == 'invalid_signature'
    finally:
        app_store_service._verifier.cache_clear()
