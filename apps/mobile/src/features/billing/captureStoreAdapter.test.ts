import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

import { captureStoreAdapter, selectStoreAdapter } from './captureStoreAdapter';
import { findStoreOffer, storeSkus } from './storeBilling';
import type { StoreAdapter } from './storeSession';

const live = { init: async () => 'live' } as unknown as StoreAdapter;

describe('purchase screen capture fixture', () => {
  it('is used only when the build sets the capture flag to 1', () => {
    expect(selectStoreAdapter('1', live)).toBe(captureStoreAdapter);
    for (const flag of [undefined, '', '0', 'true']) expect(selectStoreAdapter(flag, live)).toBe(live);
  });

  it('lists both App Store products at their configured prices', async () => {
    const products = await captureStoreAdapter.fetchSubscriptions(storeSkus('ios'));
    expect(findStoreOffer('ios', products, 'monthly')?.displayPrice).toBe('$2.99');
    expect(findStoreOffer('ios', products, 'annual')?.displayPrice).toBe('$24.00');
  });

  it('never completes, restores or manages a purchase', async () => {
    await expect(captureStoreAdapter.requestPurchase({} as never)).rejects.toMatchObject({ code: 'user-cancelled' });
    await expect(captureStoreAdapter.manageSubscriptions()).rejects.toMatchObject({ code: 'user-cancelled' });
    expect(await captureStoreAdapter.availablePurchases()).toEqual([]);
  });

  it('is never enabled by store build configuration', () => {
    const root = join(__dirname, '..', '..', '..');
    for (const file of ['eas.json', '../../.github/workflows/release-ios.yml', '../../.github/workflows/release-android.yml']) {
      expect(readFileSync(join(root, file), 'utf8')).not.toContain('EXPO_PUBLIC_STORE_CAPTURE_FIXTURE');
    }
  });
});
