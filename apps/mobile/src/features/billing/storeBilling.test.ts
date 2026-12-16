import { describe, expect, it } from 'vitest';

import {
  buildPurchaseRequest,
  classifyVerification,
  findStoreOffer,
  shouldFinishTransaction,
  storeManagement,
  storePlatform,
  storeSkus,
  verificationRequest,
} from './storeBilling';

const iosProducts = [
  { id: 'billmanager_pro_monthly', displayPrice: '$2.99' },
  { id: 'billmanager_pro_annual', displayPrice: '$24.00' },
];
const androidProducts = [{
  id: 'billmanager_pro',
  displayPrice: '$2.99',
  subscriptionOffers: [
    { id: 'monthly', basePlanIdAndroid: 'monthly', offerTokenAndroid: 'tok-month', displayPrice: '2,99 €' },
    { id: 'promo', basePlanIdAndroid: 'annual', offerTokenAndroid: 'tok-promo', displayPrice: '12,00 €' },
    { id: 'annual', basePlanIdAndroid: 'annual', offerTokenAndroid: 'tok-year', displayPrice: '24,00 €' },
    { id: 'broken', basePlanIdAndroid: 'monthly', offerTokenAndroid: null, displayPrice: '1 €' },
  ],
}];

describe('store products', () => {
  it('offers only iOS and Android', () => {
    expect(storePlatform('ios')).toBe('ios');
    expect(storePlatform('android')).toBe('android');
    expect(storePlatform('web')).toBeNull();
    expect(storeSkus('ios')).toEqual(['billmanager_pro_monthly', 'billmanager_pro_annual']);
    expect(storeSkus('android')).toEqual(['billmanager_pro']);
  });

  it('uses store-localized prices and the Android base plan rather than a promotional offer', () => {
    expect(findStoreOffer('ios', iosProducts, 'annual')).toEqual({ interval: 'annual', sku: 'billmanager_pro_annual', displayPrice: '$24.00' });
    expect(findStoreOffer('android', androidProducts, 'annual')).toEqual({
      interval: 'annual', sku: 'billmanager_pro', displayPrice: '24,00 €', offerToken: 'tok-year',
    });
    expect(findStoreOffer('android', androidProducts, 'monthly')?.offerToken).toBe('tok-month');
  });

  it('returns no offer when the store did not return the product', () => {
    expect(findStoreOffer('ios', [], 'monthly')).toBeNull();
    expect(findStoreOffer('android', [{ id: 'billmanager_pro', displayPrice: '', subscriptionOffers: [] }], 'monthly')).toBeNull();
  });

  it('binds every purchase to the account token and never auto-finishes', () => {
    const ios = buildPurchaseRequest('ios', { interval: 'monthly', sku: 'billmanager_pro_monthly', displayPrice: '$2.99' }, 'acct');
    expect(ios).toEqual({ type: 'subs', request: { apple: {
      sku: 'billmanager_pro_monthly', appAccountToken: 'acct', andDangerouslyFinishTransactionAutomatically: false,
    } } });
    const android = buildPurchaseRequest('android', findStoreOffer('android', androidProducts, 'annual')!, 'acct');
    expect(android).toEqual({ type: 'subs', request: { google: {
      skus: ['billmanager_pro'], subscriptionOffers: [{ sku: 'billmanager_pro', offerToken: 'tok-year' }], obfuscatedAccountId: 'acct',
    } } });
  });
});

describe('verification', () => {
  it('sends the platform proof of purchase only for BillManager products', () => {
    expect(verificationRequest('ios', { productId: 'billmanager_pro_annual', purchaseToken: 'jws' }))
      .toEqual({ path: '/billing/app-store/verify', body: { signed_transaction: 'jws' } });
    expect(verificationRequest('android', { productId: 'billmanager_pro', purchaseToken: 'gp' }))
      .toEqual({ path: '/billing/google-play/verify', body: { purchase_token: 'gp' } });
    expect(verificationRequest('ios', { productId: 'other', purchaseToken: 'jws' })).toBeNull();
    expect(verificationRequest('android', { productId: 'billmanager_pro', purchaseToken: null })).toBeNull();
  });

  it.each([
    [{ success: true }, 'verified'],
    [{ success: false, code: 'purchase_belongs_to_another_account', httpStatus: 409 }, 'other_account'],
    [{ success: false, code: 'google_play_unavailable', httpStatus: 502 }, 'retry'],
    [{ success: false, code: 'store_billing_unavailable', httpStatus: 503 }, 'retry'],
    [{ success: false, error: 'Network error' }, 'retry'],
    [{ success: false, httpStatus: 429 }, 'retry'],
    [{ success: false, code: 'app_store_unknown_product', httpStatus: 400 }, 'rejected'],
  ] as const)('classifies %j as %s', (response, expected) => {
    expect(classifyVerification(response)).toBe(expected);
  });

  it('finishes only decided transactions, and never acknowledges a refused Android purchase', () => {
    expect(shouldFinishTransaction('ios', 'verified')).toBe(true);
    expect(shouldFinishTransaction('android', 'verified')).toBe(true);
    expect(shouldFinishTransaction('ios', 'retry')).toBe(false);
    expect(shouldFinishTransaction('android', 'retry')).toBe(false);
    expect(shouldFinishTransaction('ios', 'other_account')).toBe(true);
    expect(shouldFinishTransaction('android', 'other_account')).toBe(false);
    expect(shouldFinishTransaction('android', 'rejected')).toBe(false);
  });
});

describe('management', () => {
  it('opens only this device store and never links to web purchasing', () => {
    expect(storeManagement('ios', 'app_store')).toBe('this_store');
    expect(storeManagement('android', 'google_play')).toBe('this_store');
    expect(storeManagement('ios', 'google_play')).toBe('other_store');
    expect(storeManagement('android', 'app_store')).toBe('other_store');
    expect(storeManagement('ios', 'web')).toBe('web');
    expect(storeManagement('android', null)).toBeNull();
  });
});
