// QA-only capture of the App Review screenshot for the in-app purchase screen.
// Signs in as the synthetic expired reviewer (no Pro) on a Simulator build made with
// EXPO_PUBLIC_STORE_CAPTURE_FIXTURE=1, whose store fixture lists the App Store products
// at their configured prices (src/features/billing/captureStoreAdapter.ts). Nothing is
// bought: the flow never taps a plan. Same secrecy rules as ios-store-capture.mjs.
import { readFileSync, writeFileSync, mkdirSync, mkdtempSync, rmSync, copyFileSync, readdirSync, lstatSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';
import { waitUntilReady, shutdownForCleanup } from './ios-simulator-readiness.mjs';
import {
  loginFlow, absentAuth, wait, route, APP_READY, NO_OFFLINE_BANNER, CAPTURE_RETRIES, LOGIN_TIMEOUT_MS, CAPTURE_TIMEOUT_MS,
  safeCommandFailure, sealPrivateDiagnostics,
} from './ios-store-capture.mjs';

export const USERNAME = 'store-review-expired';
const GROUP = 'reviewer-demo-expired';
const API = 'https://app.billmanager.app/api/v2';
const ensure = condition => { if (!condition) throw new Error('QA boundary assertion failed'); };

class PreflightFailure extends Error {
  constructor(diagnostic) { super('QA boundary assertion failed'); this.diagnostic = diagnostic; }
}

// The account must be a sole-workspace owner without Pro, so the screen offers the store plans.
export async function verifyExpired(password, request = fetch) {
  let substage = 'login';
  const fail = category => { throw new PreflightFailure({ substage, category }); };
  const call = async (step, path, token, body) => {
    substage = step;
    let response;
    try {
      response = await request(API + path, { method: body ? 'POST' : 'GET', redirect: 'error',
        signal: AbortSignal.timeout(20000), headers: { 'Content-Type': 'application/json', 'X-Database': GROUP,
          ...(token ? { Authorization: `Bearer ${token}` } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
    } catch { fail('transport'); }
    if (response.status !== 200) fail('http_rejected');
    let result;
    try { result = await response.json(); } catch { fail('response_format'); }
    if (result?.success !== true) fail('api_contract');
    return result.data;
  };
  try {
    const login = await call('login', '/auth/login', null, { username: USERNAME, password });
    if (typeof login?.access_token !== 'string' || !login.access_token) fail('login_contract');
    const token = login.access_token;
    const me = await call('me', '/me', token);
    if (me?.user?.username !== USERNAME || me.user.is_account_owner !== true) fail('account_boundary');
    if (!Array.isArray(me.databases) || me.databases.length !== 1 || me.databases[0].name !== GROUP) fail('tenant_boundary');
    const billing = await call('billing', '/billing/status', token);
    if (billing?.effective_tier !== 'free' || billing.status === 'active' || billing.status === 'trialing'
      || typeof billing.store_account_token !== 'string' || !billing.store_account_token) fail('entitlement_boundary');
    const bills = await call('bills', '/bills?include_archived=true', token);
    // The sign-in flow waits for the demo rent bill; every bill must be synthetic.
    if (!Array.isArray(bills) || !bills.length || !bills.every(b => typeof b?.name === 'string' && b.name.startsWith('DEMO '))
      || !bills.some(b => b.name === 'DEMO Rent')) fail('bill_boundary');
    return { user: me.user.id, bills: bills.length };
  } catch (error) {
    if (error instanceof PreflightFailure) throw error;
    fail('contract');
  }
}

export const PURCHASE_SCREEN = 'purchase';
export const captureCommands = [{ retry: { maxRetries: CAPTURE_RETRIES, commands: [
  { launchApp: { clearState: false } }, APP_READY, ...route('settings/billing'), wait('Plan and billing'),
  { scrollUntilVisible: { element: { text: '^Choose Pro$' }, direction: 'DOWN', timeout: 30000, centerElement: true } },
  wait('.*\\$2\\.99 per month.*'), ...absentAuth, NO_OFFLINE_BANNER, { takeScreenshot: PURCHASE_SCREEN },
] } }];

export function safeScreenshot(directory, family) {
  const found = [];
  const walk = path => {
    for (const name of readdirSync(path)) {
      const file = join(path, name); const stat = lstatSync(file); ensure(!stat.isSymbolicLink());
      if (stat.isDirectory()) walk(file);
      else if (name === `${PURCHASE_SCREEN}.png`) found.push(file);
    }
  };
  walk(directory); ensure(found.length === 1);
  const bytes = readFileSync(found[0]); ensure(bytes.subarray(0, 8).equals(Buffer.from('89504e470d0a1a0a', 'hex')));
  const width = bytes.readUInt32BE(16), height = bytes.readUInt32BE(20);
  ensure(family === 'iphone' ? width === 1206 && height === 2622 : (width === 2048 && height === 2732) || (width === 2064 && height === 2752));
  return { file: found[0], family, width, height, sha256: createHash('sha256').update(bytes).digest('hex') };
}

export async function runPurchaseCapture(password, { runnerTemp = process.env.RUNNER_TEMP, run = spawnSync, request = fetch,
  diagnosticsRecipient = process.env.QA_DIAGNOSTICS_AGE_RECIPIENT } = {}) {
  ensure(password.length >= 16 && password.length <= 256 && !/[\r\n\0]/.test(password));
  ensure(runnerTemp && resolve(runnerTemp) !== resolve(tmpdir(), 'billmanager-ios-qa'));
  const output = join(runnerTemp, 'billmanager-ios-qa');
  const promoted = join(output, 'store-screenshots');
  const report = join(output, 'purchase-capture.json');
  const privateDir = mkdtempSync(join(runnerTemp, 'billmanager-ios-private-')); // umask 077
  const env = { ...process.env, MAESTRO_CLI_NO_ANALYTICS: 'true', MAESTRO_DRIVER_STARTUP_TIMEOUT: '300000' };
  delete env.QA_EXPIRED_REVIEWER_PASSWORD; delete env.QA_DIAGNOSTICS_AGE_RECIPIENT;
  let failure, stage = 'local-devices', active, devices;
  const execute = (command, args, secrets = false, timeout = 180000) => {
    const result = run(command, args, { cwd: privateDir, env: secrets ? { ...env, MAESTRO_QA_REVIEWER_PASSWORD: password } : env,
      encoding: 'utf8', timeout, ...(command === 'xcrun' ? { killSignal: 'SIGKILL' } : {}), maxBuffer: 16 * 1024 * 1024 });
    // Raw command output can include the password. Never format it into thrown errors.
    writeFileSync(join(privateDir, 'last-command.log'), `${result.stdout ?? ''}\n${result.stderr ?? ''}`, { mode: 0o600 });
    if (result.status !== 0 || result.error) { failure ??= { ...safeCommandFailure(privateDir, result), stage }; ensure(false); }
    return result;
  };
  const flow = (name, commands) => {
    const file = join(privateDir, `${name}.yaml`);
    writeFileSync(file, `appId: com.brdweb.billmanager\n---\n${JSON.stringify(commands, null, 2)}\n`, { mode: 0o600 }); return file;
  };
  const shots = [];
  try {
    const manifest = JSON.parse(readFileSync(join(output, 'manifest.json'), 'utf8'));
    ensure(manifest.storeCaptureFixture === true);
    devices = JSON.parse(readFileSync(join(output, 'selected-devices.json'), 'utf8'));
    const prepared = JSON.parse(readFileSync(join(output, 'simulator-readiness.json'), 'utf8'));
    ensure(prepared.passed === true && JSON.stringify(prepared.devices) === JSON.stringify(devices));
    stage = 'identity';
    const identity = await verifyExpired(password, request);
    const login = flow('login', loginFlow(USERNAME)), capture = flow('capture', captureCommands);
    for (const device of devices) {
      ensure(['iphone', 'ipad'].includes(device.family)); active = device.udid;
      waitUntilReady(device, (step, args, timeout) => { stage = `${device.family}-${step}`; return execute('xcrun', args, false, timeout); });
      const deviceDir = join(privateDir, device.family); mkdirSync(deviceDir);
      stage = `${device.family}-login`;
      execute('maestro', ['--device', active, 'test', login, '--test-output-dir', join(deviceDir, 'login'), '--debug-output', join(deviceDir, 'login-debug')], true, LOGIN_TIMEOUT_MS);
      stage = `${device.family}-purchase-capture`;
      execute('maestro', ['--device', active, 'test', capture, '--test-output-dir', join(deviceDir, 'capture'), '--debug-output', join(deviceDir, 'capture-debug')], false, CAPTURE_TIMEOUT_MS);
      stage = `${device.family}-png-validation`;
      shots.push(safeScreenshot(join(deviceDir, 'capture'), device.family));
      stage = `${device.family}-shutdown`;
      execute('xcrun', ['simctl', 'shutdown', active]); active = undefined;
    }
    ensure(shots.length === devices.length && shots.length > 0);
    stage = 'promotion';
    mkdirSync(promoted, { recursive: true });
    for (const shot of shots) copyFileSync(shot.file, join(promoted, `${shot.family}-${PURCHASE_SCREEN}.png`));
    const text = JSON.stringify({ passed: true, identity, devices, sourceCommit: manifest.sourceCommit,
      screenshots: shots.map(({ file, ...shot }) => ({ ...shot, name: `${shot.family}-${PURCHASE_SCREEN}.png` })),
      acceptance: 'Simulator purchase screen with fixture App Store products; App Review screenshot only' }, null, 2);
    ensure(!text.includes(password) && !/Bearer |access_token|refresh_token|eyJ[A-Za-z0-9_-]+\./.test(text));
    writeFileSync(report, text);
  } catch (error) {
    if (error instanceof PreflightFailure) failure = { preflight: error.diagnostic };
    if (failure?.stage) stage = failure.stage;
    for (const shot of shots) rmSync(join(promoted, `${shot.family}-${PURCHASE_SCREEN}.png`), { force: true });
    let diagnostics;
    try { diagnostics = sealPrivateDiagnostics(privateDir, output, diagnosticsRecipient, run); } catch { diagnostics = { sealed: false, reason: 'seal_error' }; }
    writeFileSync(report, JSON.stringify({ passed: false, code: 'private_capture_failed', stage, ...(failure ? { failure } : {}), diagnostics }));
    throw new Error('Private purchase screen capture failed; raw diagnostics withheld');
  } finally {
    try { if (active) shutdownForCleanup(devices.find(device => device.udid === active), run); } catch { /* No raw errors. */ }
    finally { rmSync(privateDir, { recursive: true, force: true }); }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.umask(0o077);
  const password = readFileSync(0, 'utf8'); delete process.env.QA_EXPIRED_REVIEWER_PASSWORD;
  runPurchaseCapture(password).catch(() => { console.error('Private purchase screen capture failed; no raw diagnostics published.'); process.exitCode = 1; });
}
