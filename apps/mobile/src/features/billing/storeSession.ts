import {
  buildPurchaseRequest,
  classifyVerification,
  findStoreOffer,
  isOurProduct,
  shouldFinishTransaction,
  STORE_INTERVALS,
  storeSkus,
  verificationRequest,
  type StoreInterval,
  type StoreOffer,
  type StorePlatform,
  type StoreProductLike,
  type StorePurchaseLike,
  type VerificationOutcome,
  type VerificationRequest,
} from './storeBilling';

/** The store SDK surface the billing screen uses; expo-iap in the app, a fake in tests. */
export interface StoreAdapter {
  init(): Promise<unknown>;
  end(): Promise<unknown>;
  fetchSubscriptions(skus: string[]): Promise<StoreProductLike[]>;
  requestPurchase(request: ReturnType<typeof buildPurchaseRequest>): Promise<unknown>;
  finish(purchase: StorePurchaseLike): Promise<unknown>;
  availablePurchases(): Promise<StorePurchaseLike[]>;
  onPurchase(listener: (purchase: StorePurchaseLike) => void): { remove(): void };
  onError(listener: (error: { code?: string; message?: string }) => void): { remove(): void };
  manageSubscriptions(): Promise<unknown>;
}

export type StoreResult =
  | 'verified'
  | 'restored'
  | 'nothing_to_restore'
  | 'pending'
  | 'other_account'
  | 'rejected'
  | 'retry'
  | 'store_error'
  | 'unavailable';

export type StoreOffers = Partial<Record<StoreInterval, StoreOffer>>;

export interface StoreSessionEvents {
  /** False once the screen's profile/principal lease has ended; late results are dropped. */
  isActive(): boolean;
  verify(request: VerificationRequest): Promise<{ success: boolean; code?: string; httpStatus?: number }>;
  onOffers(offers: StoreOffers): void;
  onBusy(busy: boolean): void;
  onResult(result: StoreResult): void;
}

export interface StoreSession {
  purchase(interval: StoreInterval, accountToken: string): Promise<void>;
  restore(): Promise<void>;
  manage(): Promise<void>;
  stop(): void;
}

const USER_CANCELLED = 'user-cancelled';

export function startStoreSession(platform: StorePlatform, adapter: StoreAdapter, events: StoreSessionEvents): StoreSession {
  let stopped = false;
  let offers: StoreOffers = {};
  const inFlight = new Map<string, Promise<VerificationOutcome | null>>();
  const live = () => !stopped && events.isActive();

  const handle = (purchase: StorePurchaseLike): Promise<VerificationOutcome | null> => {
    if (!isOurProduct(platform, purchase.productId)) return Promise.resolve(null);
    if (purchase.purchaseState === 'pending') return Promise.resolve(null);
    const request = verificationRequest(platform, purchase);
    if (!request) return Promise.resolve(null);
    const key = purchase.purchaseToken!;
    const existing = inFlight.get(key);
    if (existing) return existing;
    const work = (async () => {
      if (!live()) return null;
      let outcome: VerificationOutcome;
      try {
        outcome = classifyVerification(await events.verify(request));
      } catch {
        outcome = 'retry';
      }
      if (shouldFinishTransaction(platform, outcome)) {
        try {
          await adapter.finish(purchase);
        } catch {
          // Android purchases the server acknowledged may already be finished.
        }
      }
      return outcome;
    })();
    inFlight.set(key, work);
    void work.finally(() => inFlight.delete(key));
    return work;
  };

  const purchaseListener = adapter.onPurchase((purchase) => {
    if (!live()) return;
    if (purchase.purchaseState === 'pending' && isOurProduct(platform, purchase.productId)) {
      events.onBusy(false);
      events.onResult('pending');
      return;
    }
    void handle(purchase).then((outcome) => {
      if (!outcome || !live()) return;
      events.onBusy(false);
      events.onResult(outcome);
    });
  });
  const errorListener = adapter.onError((error) => {
    if (!live()) return;
    events.onBusy(false);
    if (error.code !== USER_CANCELLED) events.onResult('store_error');
  });

  void (async () => {
    try {
      await adapter.init();
      const products = await adapter.fetchSubscriptions(storeSkus(platform));
      offers = {};
      for (const interval of STORE_INTERVALS) {
        const offer = findStoreOffer(platform, products, interval);
        if (offer) offers[interval] = offer;
      }
      if (live()) events.onOffers(offers);
    } catch {
      if (live()) {
        events.onOffers({});
        events.onResult('unavailable');
      }
    }
  })();

  return {
    async purchase(interval, accountToken) {
      const offer = offers[interval];
      if (!live() || !offer || !accountToken) return;
      events.onBusy(true);
      try {
        await adapter.requestPurchase(buildPurchaseRequest(platform, offer, accountToken));
      } catch (error) {
        if (!live()) return;
        events.onBusy(false);
        if ((error as { code?: string } | null)?.code !== USER_CANCELLED) events.onResult('store_error');
      }
    },
    async restore() {
      if (!live()) return;
      events.onBusy(true);
      try {
        const purchases = (await adapter.availablePurchases()).filter((purchase) => isOurProduct(platform, purchase.productId));
        const outcomes = await Promise.all(purchases.map(handle));
        if (!live()) return;
        if (outcomes.includes('verified')) events.onResult('restored');
        else if (outcomes.includes('other_account')) events.onResult('other_account');
        else if (outcomes.includes('retry')) events.onResult('retry');
        else events.onResult('nothing_to_restore');
      } catch {
        if (live()) events.onResult('store_error');
      } finally {
        if (live()) events.onBusy(false);
      }
    },
    async manage() {
      if (!live()) return;
      try {
        await adapter.manageSubscriptions();
      } catch {
        if (live()) events.onResult('store_error');
      }
    },
    stop() {
      stopped = true;
      purchaseListener.remove();
      errorListener.remove();
      void adapter.end().catch(() => undefined);
    },
  };
}
