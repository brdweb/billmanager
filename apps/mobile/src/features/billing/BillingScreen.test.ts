import React from 'react';
import { createRequire } from 'node:module';
import { describe, expect, it, vi } from 'vitest';
import BillingScreen from './BillingScreen';
import type { BillingViewModel } from './models';

const { renderToStaticMarkup } = createRequire(import.meta.url)('react-dom/server') as { renderToStaticMarkup: (element: React.ReactNode) => string };

vi.mock('react-native', () => {
  const host = (tag: string) => ({ children, disabled, accessibilityLabel, testID }: { children?: React.ReactNode; disabled?: boolean; accessibilityLabel?: string; testID?: string }) => React.createElement(tag, { disabled, 'aria-label': accessibilityLabel, 'data-testid': testID }, children);
  return { Platform: { OS: 'android' }, StyleSheet: { create: (s: unknown) => s, hairlineWidth: 1 },
    View: host('div'), Text: host('span'), ScrollView: host('main'), Pressable: host('button'), ActivityIndicator: host('span'), RefreshControl: () => null };
});
vi.mock('lucide-react-native', () => Object.fromEntries(['AlertTriangle', 'Check', 'ChevronRight', 'Crown', 'ExternalLink', 'Infinity', 'RotateCcw', 'Server', 'Sparkles'].map((key) => [key, 'i'])));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock('../../design/useAdaptiveTheme', () => ({ useAdaptiveTheme: () => ({ colors: {}, minimumHitSize: 48 }) }));
vi.mock('../../design/StatusBarScrim', () => ({ default: () => null }));
vi.mock('../../design/useAndroidTopInset', () => ({ useAndroidTopInset: () => 0 }));
vi.mock('../../design/useAdaptiveLayout', () => ({ useAdaptiveLayout: () => ({ horizontalPadding: 16 }) }));
vi.mock('../../components/adaptive/AdaptiveSurface', () => ({ default: ({ children }: { children: React.ReactNode }) => React.createElement('section', null, children) }));
vi.mock('../../components/adaptive/SectionHeader', () => ({ default: ({ title }: { title: string }) => React.createElement('h2', null, title) }));

const model: BillingViewModel = { status: 'ready', offline: false, deploymentMode: 'saas', locale: 'en-US', currency: 'USD',
  subscription: { state: 'trialing', planName: 'Trial account' }, usage: [], canManageBilling: true,
  storeManagement: null, storePurchases: true,
  plans: [{ id: 'pro-month', name: 'Pro', amount: 2.99, priceLabel: '2,99 €', currency: 'USD', interval: 'month', description: 'Paid plan', features: [], current: false }] };
const actions = { onSelectPlan: vi.fn(), onManageStore: vi.fn(), onRestore: vi.fn(), onOpenLegal: vi.fn(), onRefresh: vi.fn(), onRetry: vi.fn() };
const render = (overrides: Partial<BillingViewModel>, platform: 'ios' | 'android' = 'ios') =>
  renderToStaticMarkup(React.createElement(BillingScreen, { model: { ...model, ...overrides }, actions, platform }));

describe('billing purchase surfaces', () => {
  it.each(['ios', 'android'] as const)('offers in-app purchase on %s with store prices, restore, disclosure and legal links', (platform) => {
    const html = render({}, platform);
    expect(html).toContain('billing.choose');
    expect(html).toContain('2,99 €');
    expect(html).not.toContain('$2.99');
    expect(html).toContain('billing.restorePurchases');
    expect(html).toContain(platform === 'ios' ? 'billing.autoRenewIos' : 'billing.autoRenewAndroid');
    expect(html).toContain('billing.termsOfUse');
    expect(html).toContain('billing.privacyPolicy');
  });

  it('never shows a link to web checkout or the web billing portal', () => {
    const html = render({ storeManagement: 'web' });
    expect(html).not.toContain('openPortalA11y');
    expect(html).not.toContain('billing.manageStoreSubscription');
    expect(html).toContain('billing.managedOnWeb');
  });

  it('opens this device store only for its own subscription', () => {
    expect(render({ storeManagement: 'this_store' })).toContain('billing.manageStoreSubscription');
    const other = render({ storeManagement: 'other_store', otherStore: 'google_play' });
    expect(other).not.toContain('billing.manageStoreSubscription');
    expect(other).toContain('billing.managedOnGooglePlay');
    expect(render({ storeManagement: 'other_store', otherStore: 'app_store' }, 'android')).toContain('billing.managedOnAppStore');
  });

  it('hides purchasing without store purchases (self-hosted or not the account owner)', () => {
    const html = render({ storePurchases: false, canManageBilling: false });
    expect(html).not.toContain('billing.availablePlans');
    expect(html).not.toContain('billing.restorePurchases');
    expect(render({ storeManagement: 'this_store', canManageBilling: false })).not.toContain('billing.manageStoreSubscription');
  });

  it('disables purchase and restore while a store request is pending', () => {
    const html = render({ actionBusy: true });
    expect(html.match(/disabled=""/g)).toHaveLength(2);
  });

  it('lists plans without a purchase button when Pro is already active', () => {
    const plans = model.plans.map((plan) => ({ ...plan, selectable: false }));
    const html = render({ plans, subscription: { state: 'active', planName: 'Pro' } });
    expect(html).toContain('billing.availablePlans');
    expect(html).not.toContain('billing.choose');
  });

  it('warns about duplicate subscriptions', () => {
    expect(render({ duplicateSubscriptions: true })).toContain('billing.duplicateSubscriptions');
  });
});
