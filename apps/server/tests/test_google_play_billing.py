"""Google Play purchase verification and real-time developer notifications."""
import base64
import datetime
import json
import uuid
from types import SimpleNamespace

import pytest

import app as server
import config
from models import StoreNotificationEvent, StoreSubscription, User, db
from services import google_play_service
from services.google_play_service import GooglePlayError

PACKAGE = google_play_service.GOOGLE_PLAY_PACKAGE_NAME


def _iso(days):
    moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)
    return moment.strftime('%Y-%m-%dT%H:%M:%S.123Z')


def _purchase(token_value, state='SUBSCRIPTION_STATE_ACTIVE', base_plan='monthly', days=30,
              ack='ACKNOWLEDGEMENT_STATE_PENDING', linked=None, test=False, product='billmanager_pro'):
    purchase = {
        'subscriptionState': state,
        'acknowledgementState': ack,
        'externalAccountIdentifiers': {'obfuscatedExternalAccountId': token_value},
        'lineItems': [{
            'productId': product,
            'expiryTime': _iso(days),
            'autoRenewingPlan': {'autoRenewEnabled': True},
            'offerDetails': {'basePlanId': base_plan},
        }],
    }
    if linked:
        purchase['linkedPurchaseToken'] = linked
    if test:
        purchase['testPurchase'] = {}
    return purchase


@pytest.fixture
def play(monkeypatch):
    """SaaS with Google Play configured; Play Developer API calls are recorded."""
    monkeypatch.setattr(server, 'is_saas', lambda: True)
    monkeypatch.setattr(config, 'is_saas', lambda: True)
    monkeypatch.setattr(google_play_service, 'is_configured', lambda: True)
    monkeypatch.setattr(google_play_service, 'notifications_configured', lambda: True)
    calls = SimpleNamespace(purchases={}, requests=[], fail_ack=False, unavailable=False)

    def request(method, path, body=None):
        calls.requests.append((method, path))
        if calls.unavailable:
            raise GooglePlayError('unavailable')
        if path.endswith(':acknowledge'):
            if calls.fail_ack:
                raise GooglePlayError('unavailable')
            return {}
        token = path.rsplit('/', 1)[1]
        if token not in calls.purchases:
            raise GooglePlayError('not_found')
        return calls.purchases[token]

    monkeypatch.setattr(google_play_service, '_request', request)
    monkeypatch.setattr(google_play_service, 'verify_push_authorization', lambda header: {'email': 'push@test'})
    return calls


def _token(client, headers):
    return client.get('/api/v2/billing/status', headers=headers).get_json()['data']['store_account_token']


def _verify(client, headers, token='tok-1'):
    return client.post('/api/v2/billing/google-play/verify', headers=headers, json={'purchase_token': token})


def _acks(play):
    return [path for _, path in play.requests if path.endswith(':acknowledge')]


def test_verify_records_acknowledges_and_grants_pro(play, client, db_session, admin_user, admin_auth_headers):
    play.purchases['tok-1'] = _purchase(_token(client, admin_auth_headers), base_plan='annual')
    response = _verify(client, admin_auth_headers)
    assert response.status_code == 200, response.get_json()
    data = response.get_json()['data']
    assert data['entitled'] is True and data['billing_interval'] == 'annual'
    assert _acks(play) == ['purchases/subscriptions/billmanager_pro/tokens/tok-1:acknowledge']
    status = client.get('/api/v2/billing/status', headers=admin_auth_headers).get_json()['data']
    assert status['provider'] == 'google_play' and status['effective_tier'] == 'pro'


def test_acknowledged_purchase_is_not_acknowledged_again(play, client, db_session, admin_user, admin_auth_headers):
    play.purchases['tok-1'] = _purchase(_token(client, admin_auth_headers), ack='ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED')
    assert _verify(client, admin_auth_headers).status_code == 200
    assert _acks(play) == []


def test_failed_acknowledgement_keeps_state_and_asks_for_retry(play, client, db_session, admin_user, admin_auth_headers):
    play.purchases['tok-1'] = _purchase(_token(client, admin_auth_headers))
    play.fail_ack = True
    response = _verify(client, admin_auth_headers)
    assert response.status_code == 502
    assert StoreSubscription.query.one().status == 'active'


def test_pending_purchase_is_not_acknowledged_or_entitled(play, client, db_session, admin_user, admin_auth_headers):
    play.purchases['tok-1'] = _purchase(_token(client, admin_auth_headers), state='SUBSCRIPTION_STATE_PENDING')
    data = _verify(client, admin_auth_headers).get_json()['data']
    assert data['entitled'] is False and data['status'] == 'pending'
    assert _acks(play) == []


def test_verify_rejects_purchase_for_another_account(play, client, db_session, admin_user, admin_auth_headers):
    _token(client, admin_auth_headers)
    play.purchases['tok-1'] = _purchase(str(uuid.uuid4()))
    response = _verify(client, admin_auth_headers)
    assert response.status_code == 409
    assert StoreSubscription.query.count() == 0
    assert _acks(play) == []


@pytest.mark.parametrize('purchase_token,code,status', [
    ('missing', 'google_play_not_found', 400),
    ('', 'google_play_invalid_token', 400),
    (None, 'google_play_invalid_token', 400),
])
def test_verify_rejects_unknown_tokens(play, client, db_session, admin_user, admin_auth_headers, purchase_token, code, status):
    response = _verify(client, admin_auth_headers, purchase_token)
    assert response.status_code == status
    assert response.get_json()['code'] == code


def test_verify_rejects_other_products(play, client, db_session, admin_user, admin_auth_headers):
    play.purchases['tok-1'] = _purchase(_token(client, admin_auth_headers), product='other_app_sub')
    assert _verify(client, admin_auth_headers).get_json()['code'] == 'google_play_unknown_product'


def test_verify_reports_unavailable(play, client, db_session, admin_user, admin_auth_headers):
    play.unavailable = True
    assert _verify(client, admin_auth_headers).status_code == 502


def test_upgrade_token_replaces_linked_token(play, client, db_session, admin_user, admin_auth_headers):
    token = _token(client, admin_auth_headers)
    play.purchases['tok-1'] = _purchase(token)
    _verify(client, admin_auth_headers)
    play.purchases['tok-2'] = _purchase(token, base_plan='annual', linked='tok-1')
    assert _verify(client, admin_auth_headers, 'tok-2').status_code == 200
    row = StoreSubscription.query.one()
    assert row.store_key == 'tok-2' and row.billing_interval == 'annual'


def _push(client, payload, message_id='m-1'):
    data = base64.b64encode(json.dumps(payload).encode()).decode()
    return client.post('/api/v2/webhooks/google-play', headers={'Authorization': 'Bearer t'},
                       json={'message': {'data': data, 'messageId': message_id}, 'subscription': 's'})


def _subscription_notice(purchase_token):
    return {'packageName': PACKAGE, 'subscriptionNotification': {
        'notificationType': 4, 'purchaseToken': purchase_token, 'subscriptionId': 'billmanager_pro'}}


def test_notification_binds_and_acknowledges_by_account_token(play, client, db_session, admin_user, admin_auth_headers):
    play.purchases['tok-1'] = _purchase(_token(client, admin_auth_headers))
    response = _push(client, _subscription_notice('tok-1'))
    assert response.status_code == 200
    assert StoreSubscription.query.one().user_id == admin_user.id
    assert len(_acks(play)) == 1
    # Redelivered message is not processed again.
    requests_before = len(play.requests)
    assert _push(client, _subscription_notice('tok-1')).get_json()['duplicate'] is True
    assert len(play.requests) == requests_before


def test_notification_updates_expiry(play, client, db_session, admin_user, admin_auth_headers):
    token = _token(client, admin_auth_headers)
    play.purchases['tok-1'] = _purchase(token)
    _verify(client, admin_auth_headers)
    play.purchases['tok-1'] = _purchase(token, state='SUBSCRIPTION_STATE_EXPIRED', days=-1,
                                        ack='ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED')
    assert _push(client, _subscription_notice('tok-1'), 'm-2').status_code == 200
    status = client.get('/api/v2/billing/status', headers=admin_auth_headers).get_json()['data']
    assert status['effective_tier'] == 'free'


def test_voided_purchase_revokes(play, client, db_session, admin_user, admin_auth_headers):
    play.purchases['tok-1'] = _purchase(_token(client, admin_auth_headers))
    _verify(client, admin_auth_headers)
    response = _push(client, {'packageName': PACKAGE, 'voidedPurchaseNotification': {
        'purchaseToken': 'tok-1', 'orderId': 'GPA.1', 'productType': 1}}, 'm-3')
    assert response.status_code == 200
    assert StoreSubscription.query.one().status == 'revoked'


def test_other_package_and_test_notifications_are_ignored(play, client, db_session):
    assert _push(client, {'packageName': 'other.app', 'subscriptionNotification': {'purchaseToken': 'x'}}).get_json()['ignored']
    assert _push(client, {'packageName': PACKAGE, 'testNotification': {'version': '1.0'}}, 'm-4').get_json()['ignored']
    assert play.requests == []
    assert StoreNotificationEvent.query.count() == 2


def test_notification_retried_when_acknowledgement_fails(play, client, db_session, admin_user, admin_auth_headers):
    play.purchases['tok-1'] = _purchase(_token(client, admin_auth_headers))
    play.fail_ack = True
    assert _push(client, _subscription_notice('tok-1')).status_code == 503
    assert StoreNotificationEvent.query.count() == 0
    play.fail_ack = False
    assert _push(client, _subscription_notice('tok-1')).status_code == 200


def test_unauthenticated_push_rejected(play, client, db_session, monkeypatch):
    def reject(header):
        raise GooglePlayError('unauthorized')
    monkeypatch.setattr(google_play_service, 'verify_push_authorization', reject)
    assert _push(client, _subscription_notice('tok-1')).status_code == 401
    assert play.requests == []


def test_malformed_push_rejected(play, client, db_session):
    response = client.post('/api/v2/webhooks/google-play', headers={'Authorization': 'Bearer t'},
                           json={'message': {'data': '!!!', 'messageId': 'm'}})
    assert response.status_code == 400


# --- Unit behavior of the service ---

@pytest.mark.parametrize('state,expected', [
    ('SUBSCRIPTION_STATE_ACTIVE', 'active'),
    ('SUBSCRIPTION_STATE_CANCELED', 'active'),
    ('SUBSCRIPTION_STATE_IN_GRACE_PERIOD', 'in_grace_period'),
    ('SUBSCRIPTION_STATE_ON_HOLD', 'past_due'),
    ('SUBSCRIPTION_STATE_PAUSED', 'paused'),
    ('SUBSCRIPTION_STATE_PENDING', 'pending'),
    ('SUBSCRIPTION_STATE_EXPIRED', 'expired'),
    ('SUBSCRIPTION_STATE_PENDING_PURCHASE_CANCELED', 'expired'),
    ('SOMETHING_NEW', 'expired'),
])
def test_google_state_mapping(state, expected):
    assert google_play_service.state_from_google('t', _purchase('a', state=state)).status == expected


def test_google_test_purchase_is_sandbox_and_time_parsed():
    state = google_play_service.state_from_google('t', _purchase('a', test=True, days=2))
    assert state.environment == 'sandbox'
    assert state.expires_at > datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    assert google_play_service._parse_time('2026-12-16T20:00:00Z') == datetime.datetime(2026, 12, 16, 20, 0)
    assert google_play_service._parse_time('2026-12-16T20:00:00.123456789Z').microsecond == 123456


def test_push_authorization_requires_configured_service_account(monkeypatch):
    monkeypatch.setattr(google_play_service, 'GOOGLE_PLAY_PUBSUB_SERVICE_ACCOUNT', 'push@test')
    monkeypatch.setattr(google_play_service.id_token, 'verify_oauth2_token',
                        lambda token, request, audience=None: {'email': 'attacker@test', 'email_verified': True})
    for header in (None, 'Basic x', 'Bearer x'):
        with pytest.raises(GooglePlayError):
            google_play_service.verify_push_authorization(header)
    monkeypatch.setattr(google_play_service.id_token, 'verify_oauth2_token',
                        lambda token, request, audience=None: {'email': 'push@test', 'email_verified': True})
    assert google_play_service.verify_push_authorization('Bearer x')['email'] == 'push@test'
