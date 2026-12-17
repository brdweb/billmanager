import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

import { statusBarScrimHeight } from './statusBarScrimHeight';

describe('status bar scrim', () => {
  it('covers the status bar only on iOS screens without a native header', () => {
    expect(statusBarScrimHeight('ios', false, 62)).toBe(62);
    expect(statusBarScrimHeight('ios', true, 62)).toBe(0);
    expect(statusBarScrimHeight('android', false, 24)).toBe(0);
    expect(statusBarScrimHeight('ios', false, undefined)).toBe(0);
  });

  it('is drawn on every headerless iOS scrolling screen', () => {
    const features = join(__dirname, '..', 'features');
    for (const file of [
      'billing/BillingScreen.tsx', 'administration/AdministrationScreen.tsx', 'collaboration/CollaborationScreen.tsx',
      'analytics/AnalyticsScreen.tsx', 'settlements/SettlementsScreen.tsx', 'payments/PaymentHistoryScreen.tsx',
      'bills/BillsHomeScreen.shared.tsx', 'home/HomeScreen.ios.tsx',
    ]) {
      expect(readFileSync(join(features, file), 'utf8'), file).toMatch(/<StatusBarScrim platform=/);
    }
  });
});
