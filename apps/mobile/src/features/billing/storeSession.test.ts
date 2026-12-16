import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { StorePurchaseLike } from './storeBilling';
import { startStoreSession, type StoreAdapter, type StoreResult, type StoreSessionEvents } from './storeSession';

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

function fakeAdapter(products = [
  { id: 'billmanager_pro_monthly', displayPrice: '$2.99' },
  { id: 'billmanager_pro_annual', displayPrice: '$24.00' },
]) {
  let purchaseListener: ((purchase: StorePurchaseLike) => void) | null = null;
  let errorListener: ((error: { code?: string }) => void) | null = null;
  const adapter = {
    init: vi.fn(async () => true),
    end: vi.fn(async () => undefined),
    fetchSubscriptions: vi.fn(async () => products),
    requestPurchase: vi.fn(async () => undefined),
    finish: vi.fn(async () => undefined),
    availablePurchases: vi.fn(async (): Promise<StorePurchaseLike[]> => []),
    onPurchase: vi.fn((listener) => { purchaseListener = listener; return { remove: vi.fn(() => { purchaseListener = null; }) }; }),
    onError: vi.fn((listener) => { errorListener = listener; return { remove: vi.fn() }; }),
    manageSubscriptions: vi.fn(async () => undefined),
  } satisfies StoreAdapter;
  return {
    adapter,
    emitPurchase: (purchase: StorePurchaseLike) => purchaseListener?.(purchase),
    emitError: (code: string) => errorListener?.({ code }),
    hasListener: () => purchaseListener !== null,
  };
}

function fakeEvents(verifyResponse: { success: boolean; code?: string; httpStatus?: number } = { success: true }) {
  const results: StoreResult[] = [];
  const state = { active: true, busy: false, offers: {} as Record<string, unknown> };
  const events = {
    isActive: () => state.active,
    verify: vi.fn(async () => verifyResponse),
    onOffers: vi.fn((offers) => { state.offers = offers; }),
    onBusy: vi.fn((busy: boolean) => { state.busy = busy; }),
    onResult: vi.fn((result: StoreResult) => { results.push(result); }),
  } satisfies StoreSessionEvents;
  return { events, results, state };
}

const iosPurchase = { productId: 'billmanager_pro_monthly', purchaseToken: 'jws-1', purchaseState: 'purchased' };

describe('store session', () => {
  let store: ReturnType<typeof fakeAdapter>;
  beforeEach(() => { store = fakeAdapter(); });

  it('loads store-localized offers', async () => {
    const { events, state } = fakeEvents();
    startStoreSession('ios', store.adapter, events);
    await flush();
    expect(store.adapter.fetchSubscriptions).toHaveBeenCalledWith(['billmanager_pro_monthly', 'billmanager_pro_annual']);
    expect(state.offers).toEqual({
      monthly: { interval: 'monthly', sku: 'billmanager_pro_monthly', displayPrice: '$2.99' },
      annual: { interval: 'annual', sku: 'billmanager_pro_annual', displayPrice: '$24.00' },
    });
  });

  it('reports the store as unavailable when it cannot connect', async () => {
    store.adapter.init.mockRejectedValue(new Error('no store'));
    const { events, results } = fakeEvents();
    startStoreSession('ios', store.adapter, events);
    await flush();
    expect(results).toEqual(['unavailable']);
  });

  it('purchases with the account token, verifies with the server, then finishes', async () => {
    const { events, results, state } = fakeEvents();
    const session = startStoreSession('ios', store.adapter, events);
    await flush();
    await session.purchase('annual', 'acct-1');
    expect(state.busy).toBe(true);
    expect(store.adapter.requestPurchase).toHaveBeenCalledWith({ type: 'subs', request: { apple: {
      sku: 'billmanager_pro_annual', appAccountToken: 'acct-1', andDangerouslyFinishTransactionAutomatically: false,
    } } });
    store.emitPurchase(iosPurchase);
    await flush();
    expect(events.verify).toHaveBeenCalledWith({ path: '/billing/app-store/verify', body: { signed_transaction: 'jws-1' } });
    expect(store.adapter.finish).toHaveBeenCalledWith(iosPurchase);
    expect(results).toEqual(['verified']);
    expect(state.busy).toBe(false);
  });

  it('leaves the transaction open when the server cannot confirm it yet', async () => {
    const { events, results } = fakeEvents({ success: false, code: 'app_store_unavailable', httpStatus: 502 });
    startStoreSession('ios', store.adapter, events);
    store.emitPurchase(iosPurchase);
    await flush();
    expect(store.adapter.finish).not.toHaveBeenCalled();
    expect(results).toEqual(['retry']);
  });

  it('never acknowledges an Android purchase that belongs to another account', async () => {
    const android = fakeAdapter([{ id: 'billmanager_pro', displayPrice: '', subscriptionOffers: [] } as never]);
    const { events, results } = fakeEvents({ success: false, code: 'purchase_belongs_to_another_account', httpStatus: 409 });
    startStoreSession('android', android.adapter, events);
    android.emitPurchase({ productId: 'billmanager_pro', purchaseToken: 'gp-1', purchaseState: 'purchased' });
    await flush();
    expect(events.verify).toHaveBeenCalledWith({ path: '/billing/google-play/verify', body: { purchase_token: 'gp-1' } });
    expect(android.adapter.finish).not.toHaveBeenCalled();
    expect(results).toEqual(['other_account']);
  });

  it('waits for pending purchases and ignores other products', async () => {
    const { events, results } = fakeEvents();
    startStoreSession('ios', store.adapter, events);
    store.emitPurchase({ ...iosPurchase, purchaseState: 'pending' });
    store.emitPurchase({ productId: 'someone_else', purchaseToken: 'x', purchaseState: 'purchased' });
    await flush();
    expect(events.verify).not.toHaveBeenCalled();
    expect(results).toEqual(['pending']);
  });

  it('verifies a replayed transaction only once', async () => {
    let finishVerify!: (value: { success: boolean }) => void;
    const { events } = fakeEvents();
    events.verify.mockImplementation(() => new Promise((resolve) => { finishVerify = resolve; }));
    const session = startStoreSession('ios', store.adapter, events);
    store.adapter.availablePurchases.mockResolvedValue([iosPurchase]);
    store.emitPurchase(iosPurchase);
    const restoring = session.restore();
    await flush();
    finishVerify({ success: true });
    await restoring;
    expect(events.verify).toHaveBeenCalledTimes(1);
  });

  it.each([
    [[{ success: true }], 'restored'],
    [[], 'nothing_to_restore'],
    [[{ success: false, code: 'purchase_belongs_to_another_account', httpStatus: 409 }], 'other_account'],
    [[{ success: false, httpStatus: 503 }], 'retry'],
  ] as const)('restores purchases (%j -> %s)', async (responses, expected) => {
    const { events, results, state } = fakeEvents();
    responses.forEach((response) => events.verify.mockResolvedValueOnce(response));
    store.adapter.availablePurchases.mockResolvedValue(responses.length ? [iosPurchase] : []);
    const session = startStoreSession('ios', store.adapter, events);
    await session.restore();
    expect(results).toEqual([expected]);
    expect(state.busy).toBe(false);
  });

  it('treats cancellation as no result and other store errors as failures', async () => {
    const { events, results, state } = fakeEvents();
    const session = startStoreSession('ios', store.adapter, events);
    await flush();
    store.adapter.requestPurchase.mockRejectedValueOnce({ code: 'user-cancelled' });
    await session.purchase('monthly', 'acct');
    store.emitError('user-cancelled');
    expect(results).toEqual([]);
    expect(state.busy).toBe(false);
    store.emitError('service-error');
    expect(results).toEqual(['store_error']);
  });

  it('does nothing without an offer or an account token', async () => {
    const { events } = fakeEvents();
    const session = startStoreSession('ios', store.adapter, events);
    await session.purchase('monthly', 'acct');
    await flush();
    await session.purchase('monthly', '');
    expect(store.adapter.requestPurchase).not.toHaveBeenCalled();
  });

  it('drops late results after the screen lease ends and releases the store', async () => {
    const { events, results, state } = fakeEvents();
    const session = startStoreSession('ios', store.adapter, events);
    state.active = false;
    store.emitPurchase(iosPurchase);
    await flush();
    expect(events.verify).not.toHaveBeenCalled();
    expect(results).toEqual([]);
    session.stop();
    expect(store.hasListener()).toBe(false);
    expect(store.adapter.end).toHaveBeenCalled();
  });

  it('opens the store subscription settings', async () => {
    const { events } = fakeEvents();
    await startStoreSession('android', store.adapter, events).manage();
    expect(store.adapter.manageSubscriptions).toHaveBeenCalled();
  });
});
