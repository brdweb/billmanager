import {
  deepLinkToSubscriptions,
  endConnection,
  fetchProducts,
  finishTransaction,
  getAvailablePurchases,
  initConnection,
  purchaseErrorListener,
  purchaseUpdatedListener,
  requestPurchase,
  type Purchase,
} from 'expo-iap';

import { STORE_PRODUCTS, type StoreProductLike } from './storeBilling';
import type { StoreAdapter } from './storeSession';

export const expoIapAdapter: StoreAdapter = {
  init: () => initConnection(),
  end: () => endConnection(),
  async fetchSubscriptions(skus) {
    const products = await fetchProducts({ skus, type: 'subs' });
    return (Array.isArray(products) ? products : []) as unknown as StoreProductLike[];
  },
  requestPurchase: (request) => requestPurchase(request),
  finish: (purchase) => finishTransaction({ purchase: purchase as Purchase, isConsumable: false }),
  async availablePurchases() {
    return getAvailablePurchases({ onlyIncludeActiveItemsIOS: true });
  },
  onPurchase: (listener) => purchaseUpdatedListener(listener),
  onError: (listener) => purchaseErrorListener(listener),
  manageSubscriptions: () => deepLinkToSubscriptions({
    skuAndroid: STORE_PRODUCTS.android.subscriptionId,
    packageNameAndroid: STORE_PRODUCTS.android.packageName,
  }),
};
