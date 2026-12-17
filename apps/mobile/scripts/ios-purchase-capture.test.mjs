import { describe, expect, it } from 'vitest';
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, existsSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { verifyExpired, captureCommands, runPurchaseCapture, USERNAME, PURCHASE_SCREEN } from './ios-purchase-capture.mjs';
import { CONFIRM_OPEN, loginFlow } from './ios-store-capture.mjs';

const password = 'synthetic-fixture-only-not-a-credential';
const data = {
  '/auth/login': { access_token: 'fixture-token' },
  '/me': { user: { id: 26, username: USERNAME, is_account_owner: true }, databases: [{ id: 24, name: 'reviewer-demo-expired' }] },
  '/billing/status': { effective_tier: 'free', status: 'canceled', store_account_token: '6b1f2c1e-0000-4000-8000-000000000000' },
  '/bills?include_archived=true': ['Salary', 'Rent', 'Utilities', 'Internet'].map((n, i) => ({ id: 80 + i, name: `DEMO ${n}` })),
};
const api = (values = data, calls = []) => async (url, options) => {
  calls.push({ url, options }); return { status: 200, json: async () => ({ success: true, data: values[url.replace('https://app.billmanager.app/api/v2', '')] }) };
};
const png = (width, height) => { const b = Buffer.alloc(24); Buffer.from('89504e470d0a1a0a', 'hex').copy(b); b.writeUInt32BE(width, 16); b.writeUInt32BE(height, 20); return b; };
const devices = [{ family: 'iphone', udid: 'phone' }, { family: 'ipad', udid: 'pad' }];
const prepare = (out, fixture = true) => {
  writeFileSync(join(out, 'selected-devices.json'), JSON.stringify(devices));
  writeFileSync(join(out, 'simulator-readiness.json'), JSON.stringify({ passed: true, devices }));
  writeFileSync(join(out, 'manifest.json'), JSON.stringify({ sourceCommit: 'reviewed-fixture', storeCaptureFixture: fixture }));
};
const stateResult = () => ({ status: 0, stdout: JSON.stringify({ devices: { 'iOS-26-5': ['phone', 'pad'].map(udid => ({ udid, state: 'Booted' })) } }) });
const flat = commands => commands.flatMap(c => [c, ...flat(c.runFlow?.commands ?? c.retry?.commands ?? [])]);

describe('App Review purchase screen capture', () => {
  it('requires a sole-workspace owner without Pro and with a store account token', async () => {
    const calls = [];
    expect(await verifyExpired(password, api(data, calls))).toEqual({ user: 26, bills: 4 });
    expect(calls.filter(c => c.options.method === 'POST').map(c => c.url)).toEqual(['https://app.billmanager.app/api/v2/auth/login']);
    expect(calls.every(c => c.options.redirect === 'error')).toBe(true);
    const mutations = [
      bad => { bad['/billing/status'].effective_tier = 'pro'; },
      bad => { bad['/billing/status'].status = 'active'; },
      bad => { bad['/billing/status'].store_account_token = null; },
      bad => { bad['/me'].user.is_account_owner = false; },
      bad => { bad['/me'].databases.push({ id: 23, name: 'reviewer-demo' }); },
      bad => { bad['/bills?include_archived=true'][0].name = 'Customer bill'; },
    ];
    for (const mutate of mutations) {
      const bad = structuredClone(data); mutate(bad);
      await expect(verifyExpired(password, api(bad))).rejects.toThrow('QA boundary');
    }
  });

  it('signs in as the expired reviewer and never taps a plan', () => {
    expect(JSON.stringify(loginFlow(USERNAME))).toContain(`"inputText":"${USERNAME}"`);
    expect(JSON.stringify(loginFlow(USERNAME))).toContain('${MAESTRO_QA_REVIEWER_PASSWORD}');
    const capture = flat(captureCommands);
    expect(capture.some(c => c.inputText)).toBe(false);
    expect(capture.filter(c => c.tapOn)).toEqual([CONFIRM_OPEN]);
    expect(capture.find(c => c.openLink)).toEqual({ openLink: 'billmanager://settings/billing' });
    expect(capture.filter(c => c.takeScreenshot).map(c => c.takeScreenshot)).toEqual([PURCHASE_SCREEN]);
    expect(capture.some(c => c.scrollUntilVisible?.element?.text === '^Choose Pro$')).toBe(true);
  });

  it('refuses a build made without the store fixture', async () => {
    const root = mkdtempSync(join(tmpdir(), 'qa-purchase-test-')); const out = join(root, 'billmanager-ios-qa'); mkdirSync(out);
    prepare(out, false);
    const calls = [];
    try {
      await expect(runPurchaseCapture(password, { runnerTemp: root, request: api(), run: (...args) => { calls.push(args); return { status: 0 }; } }))
        .rejects.toThrow('raw diagnostics withheld');
      expect(calls).toHaveLength(0);
      expect(JSON.parse(readFileSync(join(out, 'purchase-capture.json'), 'utf8'))).toMatchObject({ passed: false, stage: 'local-devices' });
      expect(readdirSync(root)).toEqual(['billmanager-ios-qa']);
    } finally { rmSync(root, { recursive: true }); }
  });

  it('promotes one validated PNG per device and keeps the password out of arguments and reports', async () => {
    const root = mkdtempSync(join(tmpdir(), 'qa-purchase-test-')); const out = join(root, 'billmanager-ios-qa'); mkdirSync(out);
    prepare(out);
    const calls = [];
    const run = (command, args, options) => {
      calls.push({ command, args, options });
      if (command === 'xcrun' && args[1] === 'list') return stateResult();
      if (command === 'maestro' && args[3].endsWith('capture.yaml')) {
        const dir = args[args.indexOf('--test-output-dir') + 1]; mkdirSync(dir, { recursive: true });
        writeFileSync(join(dir, `${PURCHASE_SCREEN}.png`), png(...(args[1] === 'phone' ? [1206, 2622] : [2064, 2752])));
      }
      return { status: 0 };
    };
    try {
      await runPurchaseCapture(password, { runnerTemp: root, request: api(), run });
      expect(readdirSync(join(out, 'store-screenshots')).sort()).toEqual(['ipad-purchase.png', 'iphone-purchase.png']);
      const report = readFileSync(join(out, 'purchase-capture.json'), 'utf8');
      expect(JSON.parse(report)).toMatchObject({ passed: true, identity: { user: 26 } });
      expect(report).not.toContain(password);
      expect(calls.every(c => !JSON.stringify(c.args).includes(password))).toBe(true);
      expect(calls.filter(c => c.options.env?.MAESTRO_QA_REVIEWER_PASSWORD).map(c => c.args[3])).toEqual(
        [expect.stringMatching(/login\.yaml$/), expect.stringMatching(/login\.yaml$/)]);
      expect(readdirSync(root)).toEqual(['billmanager-ios-qa']);
    } finally { rmSync(root, { recursive: true }); }
  });

  it('promotes nothing when a later device fails', async () => {
    const root = mkdtempSync(join(tmpdir(), 'qa-purchase-test-')); const out = join(root, 'billmanager-ios-qa'); mkdirSync(out);
    prepare(out);
    const run = (command, args) => {
      if (command === 'xcrun' && args[1] === 'list') return stateResult();
      if (command === 'maestro' && args[3].endsWith('capture.yaml')) {
        if (args[1] === 'pad') return { status: 1, stdout: password };
        const dir = args[args.indexOf('--test-output-dir') + 1]; mkdirSync(dir, { recursive: true });
        writeFileSync(join(dir, `${PURCHASE_SCREEN}.png`), png(1206, 2622));
      }
      return { status: 0 };
    };
    try {
      await expect(runPurchaseCapture(password, { runnerTemp: root, request: api(), run })).rejects.toThrow();
      expect(existsSync(join(out, 'store-screenshots'))).toBe(false);
      const report = readFileSync(join(out, 'purchase-capture.json'), 'utf8');
      expect(JSON.parse(report)).toMatchObject({ passed: false, stage: 'ipad-purchase-capture' });
      expect(report).not.toContain(password);
    } finally { rmSync(root, { recursive: true }); }
  });
});
