import type { FeatureLoadStatus } from '../payments/models';
import type { StoreManagement } from './storeBilling';

export type BillingDeploymentMode = 'saas' | 'self_hosted';
export type SubscriptionState = 'trialing' | 'active' | 'past_due' | 'canceled' | 'free' | 'unlimited';
export type BillingInterval = 'month' | 'year';

export interface BillingPlanItem {
  id: string;
  name: string;
  description: string;
  amount: number;
  /** Store-localized price; shown instead of amount/currency when present. */
  priceLabel?: string;
  interval: BillingInterval;
  currency: string;
  features: string[];
  current: boolean;
  /** False when checkout would be refused, so no purchase button is shown. */
  selectable?: boolean;
  recommended?: boolean;
}

export interface BillingUsageItem {
  id: string;
  label: string;
  used: number;
  limit: number | null;
  unitLabel: string;
}

export interface BillingSubscription {
  state: SubscriptionState;
  planName: string;
  renewalLabel?: string;
  cancelAtLabel?: string;
  trialEndsLabel?: string;
  trialDaysRemaining?: number;
}

export interface BillingViewModel {
  status: FeatureLoadStatus;
  errorMessage?: string;
  permissionMessage?: string;
  offline: boolean;
  lastUpdatedLabel?: string;
  deploymentMode: BillingDeploymentMode;
  locale: string;
  currency: string;
  subscription: BillingSubscription;
  usage: BillingUsageItem[];
  plans: BillingPlanItem[];
  canManageBilling: boolean;
  /** Where the active subscription is managed, as this app may present it. */
  storeManagement: StoreManagement;
  /** The store the subscription was bought in, when it is not this device's store. */
  otherStore?: 'app_store' | 'google_play';
  /** In-app purchase is available here: plans, Restore purchases and the store disclosure show. */
  storePurchases: boolean;
  duplicateSubscriptions?: boolean;
  actionBusy?: boolean;
  refreshing?: boolean;
}

export interface BillingActions {
  onSelectPlan: (planId: string) => void;
  onManageStore: () => void;
  onRestore: () => void;
  onOpenLegal: (document: 'terms' | 'privacy') => void;
  onRefresh: () => void;
  onRetry: () => void;
}

export function usagePercent(usage: Pick<BillingUsageItem, 'used' | 'limit'>): number | null {
  if (usage.limit === null || usage.limit <= 0) return null;
  return Math.max(0, Math.min(100, (usage.used / usage.limit) * 100));
}

export function planPriceLabel(plan: Pick<BillingPlanItem, 'amount' | 'currency' | 'interval'>, locale = 'en-US'): string {
  if (plan.amount === 0) return 'Free';
  return `${new Intl.NumberFormat(locale, { style: 'currency', currency: plan.currency }).format(plan.amount)}/${plan.interval === 'month' ? 'month' : 'year'}`;
}

export function subscriptionStateLabel(state: SubscriptionState): string {
  const labels: Record<SubscriptionState, string> = {
    trialing: 'Trial',
    active: 'Active',
    past_due: 'Payment due',
    canceled: 'Canceled',
    free: 'Free',
    unlimited: 'Self-hosted unlimited',
  };
  return labels[state];
}
