import { useQuery } from '@tanstack/react-query';
import * as Linking from 'expo-linking';
import React from 'react';
import { Alert, Platform } from 'react-native';

import { api } from '../../api/client';
import { useAuth } from '../../context/AuthContext';
import { useMobileRuntime } from '../../context/MobileRuntimeContext';
import { useServerProfiles } from '../../context/ServerProfileContext';
import { formatDate, getFormattingConfig } from '../../i18n/format';
import type { ApiResponse, BillingUsage, SubscriptionStatus } from '../../types';
import BillingScreen from './BillingScreen';
import type { SubscriptionState } from './models';
import { proPlans } from './pricing';
import { expoIapAdapter } from './expoIapAdapter';
import { selectStoreAdapter } from './captureStoreAdapter';
import { storeManagement, storePlatform, type StoreInterval } from './storeBilling';
import { startStoreSession, type StoreOffers, type StoreResult, type StoreSession } from './storeSession';
import { useActionScope } from '../useActionScope';
import { useTranslation } from 'react-i18next';

// The Simulator QA build swaps in a fixture to photograph the purchase screen (captureStoreAdapter.ts).
const storeAdapter = selectStoreAdapter(process.env.EXPO_PUBLIC_STORE_CAPTURE_FIXTURE, expoIapAdapter);

export const LEGAL_URLS = {
  terms: 'https://billmanager.app/terms',
  privacy: 'https://billmanager.app/privacy',
} as const;

const RESULT_MESSAGES: Record<StoreResult, [title: string, body: string]> = {
  verified: ['mobileParity.billing.purchaseConfirmedTitle', 'mobileParity.billing.purchaseConfirmedBody'],
  restored: ['mobileParity.billing.purchaseConfirmedTitle', 'mobileParity.billing.restoredBody'],
  nothing_to_restore: ['mobileParity.billing.restorePurchases', 'mobileParity.billing.nothingToRestore'],
  pending: ['mobileParity.billing.titleCloud', 'mobileParity.billing.purchasePending'],
  other_account: ['mobileParity.billing.unavailableTitle', 'mobileParity.billing.otherAccountPurchase'],
  rejected: ['mobileParity.billing.unavailableTitle', 'mobileParity.billing.purchaseRejected'],
  retry: ['mobileParity.billing.unavailableTitle', 'mobileParity.billing.verifyRetry'],
  store_error: ['mobileParity.billing.unavailableTitle', 'mobileParity.billing.storeError'],
  unavailable: ['mobileParity.billing.unavailableTitle', 'mobileParity.billing.storeUnavailable'],
};

export default function BillingContainer() {
  const { t } = useTranslation();
  const { user } = useAuth();
  const { activeProfile } = useServerProfiles();
  const runtime = useMobileRuntime();
  const formatting = getFormattingConfig();
  const selfHosted = activeProfile.deploymentMode !== 'saas' || !activeProfile.capabilities?.billing;
  const authScope = api.captureAuthSessionScope();
  const requestedScope = { ...authScope, serverProfileId: activeProfile.id, principalId: user ? String(user.id) : undefined, databaseId: authScope.databaseId ?? '' };
  const query = useQuery({
    queryKey: ['billing', activeProfile.id, user?.id],
    enabled: !selfHosted && runtime.online && Boolean(user),
    queryFn: async () => {
      const [status, usage] = await Promise.all([
        api.requestScopedGet<ApiResponse<SubscriptionStatus>>('/billing/status', requestedScope),
        api.requestScopedGet<ApiResponse<BillingUsage>>('/billing/usage', requestedScope),
      ]);
      if (!status.success || !usage.success) throw new Error(status.error ?? usage.error ?? t('mobileParity.billing.unavailableBody'));
      return { status: status.data!, usage: usage.data! };
    },
  });
  const subscription = query.data?.status;
  const tier = subscription?.effective_tier ?? 'free';
  const state: SubscriptionState = selfHosted
    ? 'unlimited'
    : subscription?.is_trialing
      ? 'trialing'
      : subscription?.status ?? (subscription?.has_subscription ? 'active' : 'free');
  const actionScope = useActionScope(JSON.stringify([activeProfile.id, user?.id]));
  const isActionCurrent = () => {
    const active = api.captureAuthSessionScope();
    return actionScope.isActive() && active.serverProfileId === requestedScope.serverProfileId
      && active.principalId === requestedScope.principalId;
  };

  const platform = storePlatform(Platform.OS);
  const isOwner = Boolean(user?.is_account_owner);
  const accountToken = subscription?.store_account_token ?? '';
  // In-app purchase only for the hosted service's account owner (never self-hosted servers).
  const storeAvailable = Boolean(platform && !selfHosted && isOwner && accountToken);
  const [offers, setOffers] = React.useState<StoreOffers>({});
  const sessionRef = React.useRef<StoreSession | null>(null);
  const refetchRef = React.useRef(query.refetch);
  refetchRef.current = query.refetch;
  const isCurrentRef = React.useRef(isActionCurrent);
  isCurrentRef.current = isActionCurrent;

  React.useEffect(() => {
    if (!storeAvailable || !platform) return undefined;
    const scope = requestedScope;
    const session = startStoreSession(platform, storeAdapter, {
      isActive: () => isCurrentRef.current(),
      verify: async (request) => {
        if (!await api.isPrincipalScopeAuthenticated(scope)) return { success: false, httpStatus: 401 };
        return api.verifyStorePurchase(request, scope);
      },
      onOffers: setOffers,
      onBusy: actionScope.setBusy,
      onResult: (result) => {
        const [title, body] = RESULT_MESSAGES[result];
        Alert.alert(t(title), t(body));
        if (result === 'verified' || result === 'restored') void refetchRef.current();
      },
    });
    sessionRef.current = session;
    return () => {
      session.stop();
      if (sessionRef.current === session) sessionRef.current = null;
      setOffers({});
    };
    // The session belongs to one server profile, principal and account token.
  }, [storeAvailable, platform, activeProfile.id, user?.id, accountToken]);

  // An account with active Pro from any source cannot buy again; the server is the authority.
  const purchasable = state !== 'active' && runtime.online;
  const plans = proPlans(t, tier, subscription?.billing_interval, purchasable)
    .map((plan) => {
      const offer = offers[plan.interval === 'month' ? 'monthly' : 'annual'];
      return offer ? { ...plan, priceLabel: offer.displayPrice } : null;
    })
    .filter((plan): plan is NonNullable<typeof plan> => plan !== null);
  // Ended subscriptions can never bill again, so they have no renewal or cancellation date.
  const storedStatus: string | undefined = subscription?.status;
  const periodEnd = storedStatus === 'canceled' || storedStatus === 'incomplete_expired' ? undefined : subscription?.current_period_end;
  const management = selfHosted ? null : storeManagement(platform, subscription?.manage_via);
  const manageVia = subscription?.manage_via;

  const purchase = (planId: string) => {
    if (!/^pro-(month|year)$/.test(planId) || !isActionCurrent() || actionScope.busy) return;
    const interval: StoreInterval = planId.endsWith('-month') ? 'monthly' : 'annual';
    void sessionRef.current?.purchase(interval, accountToken);
  };

  return (
    <BillingScreen
      model={{
        status: selfHosted ? 'ready' : !runtime.online ? 'error' : query.isLoading ? 'loading' : query.error ? 'error' : 'ready',
        errorMessage: !runtime.online
          ? t('mobileParity.billing.connectFresh')
          : query.error instanceof Error ? query.error.message : undefined,
        offline: !runtime.online,
        lastUpdatedLabel: runtime.lastSyncedAt ? formatDate(runtime.lastSyncedAt) : undefined,
        deploymentMode: selfHosted ? 'self_hosted' : 'saas',
        locale: formatting.locale,
        currency: formatting.currency,
        subscription: {
          state,
          planName: selfHosted ? t('mobileParity.billing.selfHostedUnlimited') : tier !== 'free' ? t('billingPage.proPlan') : t('billingPage.tierFree'),
          renewalLabel: periodEnd && !subscription?.cancel_at_period_end ? t('mobileParity.billing.renews', { date: formatDate(periodEnd) }) : undefined,
          cancelAtLabel: periodEnd && subscription?.cancel_at_period_end ? t('mobileParity.billing.cancels', { date: formatDate(periodEnd) }) : undefined,
          trialDaysRemaining: subscription?.trial_days_remaining,
        },
        usage: selfHosted ? [
          { id: 'bills', label: t('billingPage.billsLabel'), used: runtime.bills.length, limit: null, unitLabel: t('mobileParity.billing.billsUnit') },
          { id: 'groups', label: t('billingPage.billGroupsLabel'), used: runtime.groups.length, limit: null, unitLabel: t('mobileParity.billing.groupsUnit') },
        ] : Object.entries(query.data?.usage.usage ?? {}).map(([id, value]) => ({
          id,
          label: id.replace('_', ' ').replace(/\b\w/g, (character) => character.toUpperCase()),
          used: value.used,
          limit: value.unlimited ? null : value.limit,
          unitLabel: id.replace('_', ' '),
        })),
        plans: storeAvailable ? plans : [],
        canManageBilling: storeAvailable,
        storeManagement: management,
        otherStore: management === 'other_store' && (manageVia === 'app_store' || manageVia === 'google_play') ? manageVia : undefined,
        storePurchases: storeAvailable,
        duplicateSubscriptions: subscription?.duplicate_subscriptions === true,
        actionBusy: actionScope.busy,
        refreshing: query.isFetching,
      }}
      actions={{
        onSelectPlan: purchase,
        onManageStore: () => { if (isActionCurrent() && management === 'this_store') void sessionRef.current?.manage(); },
        onRestore: () => { if (isActionCurrent() && !actionScope.busy) void sessionRef.current?.restore(); },
        onOpenLegal: (document) => { void Linking.openURL(LEGAL_URLS[document]); },
        onRefresh: () => { if (isActionCurrent()) void query.refetch(); },
        onRetry: () => { if (isActionCurrent()) void query.refetch(); },
      }}
    />
  );
}
