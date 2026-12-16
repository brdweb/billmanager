# In-app billing (App Store and Google Play)

Issue: https://github.com/brdweb/billmanager/issues/385

App Review requires in-app purchase to unlock Pro in the iOS app (guideline 3.1.1). Guideline 3.1.3(b) (multiplatform services) lets the app also honor a subscription bought on the web, as long as Pro can be bought in the app. Google Play has the same requirement for Android.

## Entitlement

The server is the only entitlement authority. An account is Pro when any of these is true:

- its Stripe subscription is active or trialing (`subscriptions` table, unchanged);
- an App Store or Google Play subscription in `store_subscriptions` has status `active` or `in_grace_period` and an `expires_at` in the future.

Sub-users inherit the account owner's tier, as before. Self-hosted servers have no billing and every account is Pro.

`store_subscriptions` is separate from `subscriptions` so an account can record more than one paid source. Double subscriptions happen (web checkout plus a later in-app purchase, an old app build). The money has been taken either way, so the server records both and `/billing/status` reports `duplicate_subscriptions: true`.

## Account binding

Each account owner gets a random UUID, `users.store_account_token`, created on first read of `/billing/status`. The app passes it as `appAccountToken` (StoreKit) and `obfuscatedAccountId` (Play Billing). The server accepts a store purchase only when the signed transaction carries this account's token, so one store purchase cannot unlock several accounts. A restore on another BillManager account is refused with `purchase_belongs_to_another_account`.

## Status

`/billing/status` adds:

- `provider`: `stripe`, `app_store`, `google_play` or null;
- `manage_via`: `web`, `app_store`, `google_play` or null. Clients show a management link only for their own store: the web links to Apple's or Google's subscription page, mobile shows "managed on the web" as plain text with no link;
- `duplicate_subscriptions`;
- `store_account_token` (account owner on SaaS only).

An entitling store subscription describes the account unless a paid Stripe subscription is also active. Stripe checkout returns 409 `subscription_active_elsewhere` while a store subscription grants Pro.

## Verification and notifications

Clients never report state. They send proof of purchase, and the server refreshes state from the store's server API:

- App Store: `POST /billing/app-store/verify` with the StoreKit 2 signed transaction. The server verifies the JWS chain against Apple Root CA G3, checks the bundle ID and account token, then reads `Get All Subscription Statuses`. App Store Server Notifications V2 arrive at `POST /webhooks/app-store`.
- Google Play: `POST /billing/google-play/verify` with the purchase token. The server reads `purchases.subscriptionsv2.get`, checks the package, product and `obfuscatedExternalAccountId`, and acknowledges the purchase (unacknowledged purchases are refunded after three days). Real-time developer notifications arrive through a Pub/Sub push subscription at `POST /webhooks/google-play`, authenticated with a Google-signed OIDC token.

Notifications are recorded in `store_notification_events` for idempotency. Store-side status maps to:

| Store state | status | Pro |
|---|---|---|
| Apple active / Google ACTIVE, CANCELED before expiry | `active` | yes |
| Apple grace period / Google IN_GRACE_PERIOD | `in_grace_period` | yes |
| Apple billing retry / Google ON_HOLD | `past_due` | no |
| Google PAUSED | `paused` | no |
| Google PENDING | `pending` | no |
| Apple expired / Google EXPIRED | `expired` | no |
| Apple revoked or refunded / Google revoked | `revoked` | no |

App Review and TestFlight purchase in the sandbox against the production server. The server accepts sandbox transactions and stores `environment = sandbox`; sandbox renewals expire within minutes.

## Products and prices

Store prices match the web: USD $2.99 a month and $24 a year. Store products have no introductory free trial; the server's 30-day trial stays.

| | Monthly | Annual |
|---|---|---|
| App Store product | `billmanager_pro_monthly` | `billmanager_pro_annual` |
| Google Play subscription / base plan | `billmanager_pro` / `monthly` | `billmanager_pro` / `annual` |

Product IDs are configurable (see the operator environment variables in the verification pull requests).

## Account deletion

Stripe subscriptions are canceled during erasure, as before. Google Play subscriptions are revoked through the Developer API. Apple subscriptions cannot be canceled by a server, so the app tells iOS subscribers to cancel in Settings before deleting their account.

## Mobile

The app uses `expo-iap`. The iOS link to web checkout is removed. Purchases finish only after the server verifies them; unfinished transactions are retried on launch. The paywall shows store-localized prices, a Restore Purchases button, and Terms of Use and Privacy Policy links. In-app purchase is offered only for the hosted SaaS server.
