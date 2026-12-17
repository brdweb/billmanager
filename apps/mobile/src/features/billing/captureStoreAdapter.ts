import { STORE_PRODUCTS, type StoreProductLike } from './storeBilling';
import type { StoreAdapter } from './storeSession';

/**
 * Simulator-only stand-in for StoreKit, used to capture the App Review
 * screenshot of the purchase screen (an unsigned Simulator app cannot load App
 * Store products). It returns the App Store Connect products at their
 * configured US prices and never completes, restores or manages a purchase.
 *
 * Only a build made with EXPO_PUBLIC_STORE_CAPTURE_FIXTURE=1 uses it, and only
 * the iOS Simulator QA workflow sets that (scripts/ios-simulator-qa.sh).
 */
export const CAPTURE_PRODUCTS: readonly StoreProductLike[] = [
  { id: STORE_PRODUCTS.ios.monthly, displayPrice: '$2.99' },
  { id: STORE_PRODUCTS.ios.annual, displayPrice: '$24.00' },
];

const cancelled = () => Promise.reject(Object.assign(new Error('Store capture fixture'), { code: 'user-cancelled' }));
const noListener = { remove() {} };

export const captureStoreAdapter: StoreAdapter = {
  init: async () => true,
  end: async () => true,
  fetchSubscriptions: async (skus) => CAPTURE_PRODUCTS.filter((product) => skus.includes(product.id)),
  requestPurchase: cancelled,
  finish: async () => undefined,
  availablePurchases: async () => [],
  onPurchase: () => noListener,
  onError: () => noListener,
  manageSubscriptions: cancelled,
};

export function selectStoreAdapter(captureFlag: string | undefined, live: StoreAdapter): StoreAdapter {
  return captureFlag === '1' ? captureStoreAdapter : live;
}
