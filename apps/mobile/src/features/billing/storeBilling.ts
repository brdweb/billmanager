/**
 * App Store / Google Play subscription logic shared by the billing screen.
 * The server is the entitlement authority (docs/in-app-billing.md): the app
 * only buys, hands proof of purchase to the server, and finishes the store
 * transaction once the server has recorded it.
 */

export type StorePlatform = 'ios' | 'android';
export type StoreInterval = 'monthly' | 'annual';

export const STORE_PRODUCTS = {
  ios: { monthly: 'billmanager_pro_monthly', annual: 'billmanager_pro_annual' },
  android: {
    subscriptionId: 'billmanager_pro',
    basePlans: { monthly: 'monthly', annual: 'annual' },
    packageName: 'com.brdweb.billmanagermobile',
  },
} as const;

export const STORE_INTERVALS: readonly StoreInterval[] = ['monthly', 'annual'];

export function storePlatform(os: string): StorePlatform | null {
  return os === 'ios' || os === 'android' ? os : null;
}

export function storeSkus(platform: StorePlatform): string[] {
  return platform === 'ios'
    ? [STORE_PRODUCTS.ios.monthly, STORE_PRODUCTS.ios.annual]
    : [STORE_PRODUCTS.android.subscriptionId];
}

export interface StoreOfferLike {
  id: string;
  displayPrice: string;
  basePlanIdAndroid?: string | null;
  offerTokenAndroid?: string | null;
}

export interface StoreProductLike {
  id: string;
  displayPrice: string;
  subscriptionOffers?: StoreOfferLike[] | null;
}

export interface StoreOffer {
  interval: StoreInterval;
  sku: string;
  /** Store-localized price, shown instead of the web's USD price. */
  displayPrice: string;
  offerToken?: string;
}

/** The purchasable store offer for an interval, or null when the store did not return it. */
export function findStoreOffer(
  platform: StorePlatform,
  products: readonly StoreProductLike[],
  interval: StoreInterval,
): StoreOffer | null {
  if (platform === 'ios') {
    const sku = STORE_PRODUCTS.ios[interval];
    const product = products.find((candidate) => candidate.id === sku);
    return product ? { interval, sku, displayPrice: product.displayPrice } : null;
  }
  const sku = STORE_PRODUCTS.android.subscriptionId;
  const basePlan = STORE_PRODUCTS.android.basePlans[interval];
  const product = products.find((candidate) => candidate.id === sku);
  const offers = (product?.subscriptionOffers ?? []).filter(
    (offer) => offer.basePlanIdAndroid === basePlan && Boolean(offer.offerTokenAndroid),
  );
  // The base plan itself (no promotional offer) has the base plan's ID.
  const offer = offers.find((candidate) => candidate.id === basePlan) ?? offers[0];
  return offer?.offerTokenAndroid
    ? { interval, sku, displayPrice: offer.displayPrice, offerToken: offer.offerTokenAndroid }
    : null;
}

export function buildPurchaseRequest(platform: StorePlatform, offer: StoreOffer, accountToken: string) {
  if (platform === 'ios') {
    return {
      type: 'subs' as const,
      request: {
        apple: { sku: offer.sku, appAccountToken: accountToken, andDangerouslyFinishTransactionAutomatically: false },
      },
    };
  }
  return {
    type: 'subs' as const,
    request: {
      google: {
        skus: [offer.sku],
        subscriptionOffers: offer.offerToken ? [{ sku: offer.sku, offerToken: offer.offerToken }] : [],
        obfuscatedAccountId: accountToken,
      },
    },
  };
}

export interface StorePurchaseLike {
  productId: string;
  purchaseToken?: string | null;
  purchaseState?: string;
}

export function isOurProduct(platform: StorePlatform, productId: string): boolean {
  return storeSkus(platform).includes(productId);
}

export interface VerificationRequest {
  path: '/billing/app-store/verify' | '/billing/google-play/verify';
  body: { signed_transaction: string } | { purchase_token: string };
}

/** What the server needs as proof of purchase; null when the store gave nothing to verify. */
export function verificationRequest(platform: StorePlatform, purchase: StorePurchaseLike): VerificationRequest | null {
  const token = purchase.purchaseToken;
  if (!token || !isOurProduct(platform, purchase.productId)) return null;
  return platform === 'ios'
    ? { path: '/billing/app-store/verify', body: { signed_transaction: token } }
    : { path: '/billing/google-play/verify', body: { purchase_token: token } };
}

export type VerificationOutcome = 'verified' | 'retry' | 'other_account' | 'rejected';

export function classifyVerification(response: { success: boolean; code?: string; httpStatus?: number }): VerificationOutcome {
  if (response.success) return 'verified';
  if (response.code === 'purchase_belongs_to_another_account') return 'other_account';
  if (
    response.httpStatus === undefined
    || response.httpStatus >= 500
    || response.httpStatus === 429
    || response.code === 'store_billing_unavailable'
  ) {
    return 'retry';
  }
  return 'rejected';
}

/**
 * Finish (acknowledge) only what the server has decided on. A retry leaves the
 * transaction open so the store redelivers it. On iOS a definitive refusal is
 * finished so StoreKit stops replaying it; on Android finishing acknowledges
 * the purchase, which only the account that owns it may do.
 */
export function shouldFinishTransaction(platform: StorePlatform, outcome: VerificationOutcome): boolean {
  if (outcome === 'verified') return true;
  if (outcome === 'retry') return false;
  return platform === 'ios';
}

export type StoreManagement = 'this_store' | 'other_store' | 'web' | null;

/** How this app may refer to the subscription's management: never a link to web purchasing. */
export function storeManagement(platform: StorePlatform | null, manageVia?: string | null): StoreManagement {
  if (!manageVia) return null;
  if (manageVia === 'web') return 'web';
  if ((manageVia === 'app_store' && platform === 'ios') || (manageVia === 'google_play' && platform === 'android')) {
    return 'this_store';
  }
  return 'other_store';
}
