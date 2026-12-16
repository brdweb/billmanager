import React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import BillingContainer from './BillingContainer';
import type { BillingActions, BillingViewModel } from './models';
import type { StorePurchaseLike } from './storeBilling';

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
const mocks = vi.hoisted(() => ({
  profile: 'one', principal: 1, owner: true, platform: 'ios', deploymentMode: 'saas',
  status: {} as Record<string, unknown>,
  actions: null as BillingActions | null, model: null as BillingViewModel | null,
  verify: vi.fn(), refetch: vi.fn(), openUrl: vi.fn(), alert: vi.fn(),
  purchaseListener: null as ((purchase: StorePurchaseLike) => void) | null,
  adapter: {
    init: vi.fn(), end: vi.fn(), fetchSubscriptions: vi.fn(), requestPurchase: vi.fn(), finish: vi.fn(),
    availablePurchases: vi.fn(), onPurchase: vi.fn(), onError: vi.fn(), manageSubscriptions: vi.fn(),
  },
}));
vi.mock('react-native', () => ({ Platform: { get OS() { return mocks.platform; } }, Alert: { alert: mocks.alert } }));
vi.mock('expo-linking', () => ({ openURL: mocks.openUrl }));
vi.mock('@tanstack/react-query', () => ({ useQuery: () => ({ data: { status: mocks.status, usage: {} }, refetch: mocks.refetch }) }));
vi.mock('./expoIapAdapter', () => ({ expoIapAdapter: mocks.adapter }));
vi.mock('../../api/client', () => ({ api: {
  captureAuthSessionScope: () => ({ serverProfileId: mocks.profile, principalId: String(mocks.principal), databaseId: 'home' }),
  isPrincipalScopeAuthenticated: async () => true, verifyStorePurchase: mocks.verify,
} }));
vi.mock('../../context/AuthContext', () => ({ useAuth: () => ({ user: { id: mocks.principal, is_account_owner: mocks.owner } }) }));
vi.mock('../../context/MobileRuntimeContext', () => ({ useMobileRuntime: () => ({ online: true, bills: [], groups: [] }) }));
vi.mock('../../context/ServerProfileContext', () => ({ useServerProfiles: () => ({ activeProfile: { id: mocks.profile, deploymentMode: mocks.deploymentMode, capabilities: { billing: true } } }) }));
vi.mock('../../i18n/format', () => ({ getFormattingConfig: () => ({ locale: 'en-US', currency: 'USD' }), formatDate: (date: string) => date.slice(0, 10) }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string, params?: { date?: string }) => params?.date ? `${key} ${params.date}` : key }) }));
vi.mock('./BillingScreen', () => ({ default: ({ actions, model }: { actions: BillingActions; model: BillingViewModel }) => { mocks.actions = actions; mocks.model = model; return null; } }));

const flush = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
let root: ReactTestRenderer;
const mount = async () => { await act(async () => { root = create(React.createElement(BillingContainer)); }); await flush(); };

beforeEach(async () => {
  vi.clearAllMocks();
  Object.assign(mocks, { profile: 'one', principal: 1, owner: true, platform: 'ios', deploymentMode: 'saas', purchaseListener: null });
  mocks.status = { status: 'trialing', is_trialing: true, effective_tier: 'pro', store_account_token: 'acct-token' };
  mocks.adapter.init.mockResolvedValue(true);
  mocks.adapter.end.mockResolvedValue(undefined);
  mocks.adapter.fetchSubscriptions.mockResolvedValue([
    { id: 'billmanager_pro_monthly', displayPrice: '2,99 €' },
    { id: 'billmanager_pro_annual', displayPrice: '24,00 €' },
  ]);
  mocks.adapter.requestPurchase.mockResolvedValue(undefined);
  mocks.adapter.finish.mockResolvedValue(undefined);
  mocks.adapter.availablePurchases.mockResolvedValue([]);
  mocks.adapter.onPurchase.mockImplementation((listener) => { mocks.purchaseListener = listener; return { remove: () => { mocks.purchaseListener = null; } }; });
  mocks.adapter.onError.mockReturnValue({ remove: vi.fn() });
  mocks.verify.mockResolvedValue({ success: true, data: { entitled: true } });
});
afterEach(async () => { await act(async () => { root?.unmount(); }); });

it('offers store-priced plans to the hosted account owner and buys with the account token', async () => {
  await mount();
  expect(mocks.model!.storePurchases).toBe(true);
  expect(mocks.model!.plans.map((plan) => plan.priceLabel)).toEqual(['2,99 €', '24,00 €']);
  await act(async () => { mocks.actions!.onSelectPlan('pro-year'); });
  expect(mocks.adapter.requestPurchase).toHaveBeenCalledWith({ type: 'subs', request: { apple: {
    sku: 'billmanager_pro_annual', appAccountToken: 'acct-token', andDangerouslyFinishTransactionAutomatically: false,
  } } });
});

it('verifies a purchase with the server before finishing it, then refreshes the plan', async () => {
  await mount();
  const purchase = { productId: 'billmanager_pro_monthly', purchaseToken: 'jws', purchaseState: 'purchased' };
  await act(async () => { mocks.purchaseListener!(purchase); });
  await flush();
  expect(mocks.verify).toHaveBeenCalledWith(
    { path: '/billing/app-store/verify', body: { signed_transaction: 'jws' } },
    expect.objectContaining({ serverProfileId: 'one', principalId: '1' }),
  );
  expect(mocks.adapter.finish).toHaveBeenCalledWith(purchase);
  expect(mocks.alert).toHaveBeenCalledWith('mobileParity.billing.purchaseConfirmedTitle', 'mobileParity.billing.purchaseConfirmedBody');
  expect(mocks.refetch).toHaveBeenCalled();
});

it.each(['profile', 'principal'] as const)('drops a late verification after the %s changes', async (change) => {
  let finishVerify!: (value: unknown) => void;
  mocks.verify.mockImplementation(() => new Promise((resolve) => { finishVerify = resolve; }));
  await mount();
  await act(async () => { mocks.purchaseListener!({ productId: 'billmanager_pro_monthly', purchaseToken: 'jws', purchaseState: 'purchased' }); });
  await act(async () => {
    if (change === 'profile') mocks.profile = 'two'; else mocks.principal = 2;
    root.update(React.createElement(BillingContainer));
  });
  await act(async () => { finishVerify({ success: true }); });
  await flush();
  expect(mocks.alert).not.toHaveBeenCalled();
  expect(mocks.adapter.end).toHaveBeenCalled();
});

it.each([
  ['self-hosted', () => { mocks.deploymentMode = 'self_hosted'; }],
  ['sub-user', () => { mocks.owner = false; }],
  ['no account token', () => { mocks.status = { ...mocks.status, store_account_token: null }; }],
  ['unsupported platform', () => { mocks.platform = 'web'; }],
])('never starts in-app purchase for a %s', async (_label, arrange) => {
  arrange();
  await mount();
  expect(mocks.adapter.init).not.toHaveBeenCalled();
  expect(mocks.model!.storePurchases).toBe(false);
  expect(mocks.model!.plans).toEqual([]);
});

it('marks plans unpurchasable while any subscription grants Pro', async () => {
  mocks.status = { status: 'active', effective_tier: 'pro', billing_interval: 'monthly', manage_via: 'web', store_account_token: 'acct-token' };
  await mount();
  expect(mocks.model!.plans.every((plan) => plan.selectable === false)).toBe(true);
  expect(mocks.model!.storeManagement).toBe('web');
});

it('opens store management only for this device store', async () => {
  mocks.status = { status: 'active', effective_tier: 'pro', manage_via: 'google_play', store_account_token: 'acct-token' };
  await mount();
  expect(mocks.model!.storeManagement).toBe('other_store');
  expect(mocks.model!.otherStore).toBe('google_play');
  await act(async () => { mocks.actions!.onManageStore(); });
  expect(mocks.adapter.manageSubscriptions).not.toHaveBeenCalled();
  mocks.status = { ...mocks.status, manage_via: 'app_store' };
  await act(async () => { root.update(React.createElement(BillingContainer)); });
  await act(async () => { mocks.actions!.onManageStore(); });
  expect(mocks.adapter.manageSubscriptions).toHaveBeenCalled();
});

it('restores purchases and opens legal documents', async () => {
  await mount();
  await act(async () => { mocks.actions!.onRestore(); });
  await flush();
  expect(mocks.adapter.availablePurchases).toHaveBeenCalled();
  expect(mocks.alert).toHaveBeenCalledWith('mobileParity.billing.restorePurchases', 'mobileParity.billing.nothingToRestore');
  mocks.actions!.onOpenLegal('terms');
  mocks.actions!.onOpenLegal('privacy');
  expect(mocks.openUrl.mock.calls).toEqual([['https://billmanager.app/terms'], ['https://billmanager.app/privacy']]);
});
