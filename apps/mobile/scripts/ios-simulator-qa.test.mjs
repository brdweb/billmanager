import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, globSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { Script } from 'node:vm';
import { describe, expect, it } from 'vitest';
import { parse, parseAllDocuments } from 'yaml';

const workflow = parse(readFileSync(new URL('../../../.github/workflows/ios-simulator-qa.yml', import.meta.url), 'utf8'));
const scriptUrl = new URL('./ios-simulator-qa.sh', import.meta.url);
const script = readFileSync(scriptUrl, 'utf8');
const flow = parseAllDocuments(readFileSync(new URL('../.maestro/ios/auth-entry.yaml', import.meta.url), 'utf8'));

describe('credential-free iOS Simulator lane boundaries', () => {
  it('runs only manually from reviewed main on a standard bounded Mac runner', () => {
    expect(Object.keys(workflow.on)).toEqual(['workflow_dispatch']);
    expect(workflow.permissions).toEqual({ contents: 'read', actions: 'read' });
    const job = workflow.jobs.simulator;
    expect(job.if).toBe("github.ref == 'refs/heads/main'");
    expect(job['runs-on']).toBe('macos-26');
    expect(job['timeout-minutes']).toBe(150);
    expect(JSON.stringify(workflow)).not.toMatch(/eas-cli|workflow_call/);
    expect(workflow.on.workflow_dispatch.inputs.authenticated.default).toBe(false);
    expect(workflow.on.workflow_dispatch.inputs.purchase_screen.default).toBe(false);
    expect(job.environment).toBe("${{ (inputs.authenticated || inputs.purchase_screen) && 'ios-production' || '' }}");
    const secretSteps = job.steps.filter(step => JSON.stringify(step).includes('secrets.'));
    expect(secretSteps.map(step => [step.name, step.if])).toEqual([
      ['Capture private synthetic reviewer screens', 'inputs.authenticated'],
      ['Capture the App Review purchase screen', 'inputs.purchase_screen'],
    ]);
    expect(Object.keys(secretSteps[1].env).filter(key => JSON.stringify(secretSteps[1].env[key]).includes('secrets.'))).toEqual(['QA_EXPIRED_REVIEWER_PASSWORD']);
    // The store fixture is built in only for the purchase capture, which refuses a reused archive.
    expect(job.env.EXPO_PUBLIC_STORE_CAPTURE_FIXTURE).toBe("${{ inputs.purchase_screen && '1' || '0' }}");
    expect(secretSteps[1].run).toContain('[[ -z "$PINNED_RUN_ID" ]]');
    expect(job.steps.find(step => step.uses?.startsWith('actions/upload-artifact')).with.path).not.toMatch(/private|debug|simulator\.log|final-screen/);
    // The only failure diagnostic uploaded is the age-encrypted archive, gated by the recipient variable.
    expect(job.steps.find(step => step.uses?.startsWith('actions/upload-artifact')).with.path).toContain('billmanager-ios-qa/sealed-capture-failure.tar.age');
    expect(job.steps.find(step => step.uses?.startsWith('actions/upload-artifact')).with.path).not.toMatch(/ios-seal|\.tar\.gz/);
    expect(job.steps.find(step => step.name === 'Install verified age for sealed failure diagnostics').run).toContain('shasum -a 256 --check');
    expect(job.steps.find(step => step.name === 'Install verified age for sealed failure diagnostics').if).toContain("vars.QA_DIAGNOSTICS_AGE_RECIPIENT != ''");
    expect(job.steps.find(step => step.uses?.startsWith('actions/upload-artifact')).with['retention-days']).toBe(14);
  });

  it('keeps real native Release code and HTTPS policy while declaring QA exceptions', () => {
    const env = workflow.jobs.simulator.env;
    expect(env.BILLMANAGER_DEVELOPMENT_BUILD).toBe('false');
    expect(env.EXPO_PUBLIC_DESIGN_PREVIEW).toBe('0');
    expect(env.SENTRY_DSN).toBe('');
    expect(env.SENTRY_DISABLE_AUTO_UPLOAD).toBe('true');
    expect(script).toContain('-configuration Release -sdk iphonesimulator');
    expect(script).toContain('CODE_SIGNING_ALLOWED=YES CODE_SIGN_IDENTITY=- CODE_SIGN_STYLE=Manual');
    expect(script).toContain('-jobs 2');
    expect(script).toContain('Print :NSAppTransportSecurity:NSAllowsArbitraryLoads');
    expect(script).toContain('Print :NSAppTransportSecurity:NSAllowsLocalNetworking');
    expect(script).toContain('Set :EXUpdatesEnabled false');
    expect(script).toContain("sourceTree: git('rev-parse','HEAD^{tree}')");
    expect(script).toContain('embeddedJavaScriptSha256:hash');
  });

  it('builds and verifies only the active ARM64 Simulator binary and exposes phases', () => {
    expect(script).toContain('ONLY_ACTIVE_ARCH=YES CODE_SIGNING_ALLOWED=YES');
    expect(script).not.toContain('CODE_SIGNING_ALLOWED=NO');
    expect(script).toContain('Print :CFBundleExecutable');
    expect(script).toContain('xcrun lipo -archs "$app/$executable"');
    expect(script).toContain('[[ "$(cat "$output/binary-architectures.txt")" == arm64 ]]');
    expect(script).toContain("binaryArchitectures:fs.readFileSync(`${output}/binary-architectures.txt`,'utf8')");
    const phases = [...script.matchAll(/QA phase: ([^\\\n']+)/g)].map(match => match[1]);
    expect(phases.map(phase => phase.split(' ')[0])).toEqual(['prebuild', 'pods', 'compile', 'sign', 'install', 'Maestro']);
    // Unsigned Simulator apps lack entitlements, so secure-store keychain writes fail (-34018).
    // Restricted entitlements in an ad-hoc signature make macOS refuse to launch the app; Xcode
    // instead links them into __TEXT,__entitlements, which the build verifies before packaging.
    expect(script).not.toContain('codesign --force');
    expect(script).toContain('xcrun segedit "$app/$executable" -extract __TEXT __entitlements "$entitlements_dir/simulated.plist"');
    expect(script).toContain('node scripts/ios-simulated-entitlements.mjs "$entitlements_dir/simulated.plist"');
    expect(script).not.toContain('otool -s __TEXT __entitlements -V');
    expect(script).toContain(`if [[ "$signature_entitlements" == *'application-identifier'* ]]; then`);
    expect(script.indexOf('QA phase: sign')).toBeLessThan(script.indexOf('ditto -c -k'));
  });

  it('captures actual anonymous navigation without credentials or submissions', () => {
    const commands = flow[1].toJS();
    expect(commands[0]).toEqual({ launchApp: { clearState: true } });
    expect(commands.filter(command => command.takeScreenshot).map(command => command.takeScreenshot))
      .toEqual(['auth-login', 'auth-password-recovery']);
    expect(commands.some(command => command.inputText)).toBe(false);
    expect(commands.filter(command => command.tapOn).map(command => command.tapOn.text))
      .toEqual(['Forgot password?', 'Back to sign in']);
    expect(script).toContain('MAESTRO_DRIVER_STARTUP_TIMEOUT=300000 maestro --device "$simulator_id" test .maestro/ios/auth-entry.yaml');
    expect(script).toContain('for family in iphone ipad; do');
    expect(script).toContain('node scripts/ios-qa-devices.mjs');
    expect(script.match(/xcodebuild -workspace/g)).toHaveLength(1);
  });

  it('parses the runner shell and embedded evidence scripts before using macOS', () => {
    execFileSync('bash', ['-n', fileURLToPath(scriptUrl)]);
    const blocks = [...script.matchAll(/<<'NODE'\n([\s\S]*?)\nNODE/g)];
    expect(blocks).toHaveLength(1);
    for (const [, source] of blocks) expect(() => new Script(source)).not.toThrow();
  });
});

it('uploads only named anonymous captures from Maestro timestamp/flow nesting', () => {
  const root = mkdtempSync(join(tmpdir(), 'qa-anonymous-glob-'));
  const upload = workflow.jobs.simulator.steps.find(step => step.uses?.startsWith('actions/upload-artifact')).with.path;
  const patterns = upload.trim().split('\n').filter(pattern => pattern.includes('/screenshots/'));
  const expected = [];
  try {
    for (const family of ['iphone', 'ipad']) {
      const nested = join(root, 'billmanager-ios-qa', family, 'screenshots', '2026-10-30_120000', 'auth-entry', 'screenshots');
      mkdirSync(nested, { recursive: true });
      for (const name of ['auth-login.png', 'auth-password-recovery.png', 'screenshot-failure.png', 'commands.json', 'maestro.log']) {
        const file = join(nested, name); writeFileSync(file, 'fixture');
        if (name.startsWith('auth-')) expected.push(file);
      }
    }
    const matched = patterns.flatMap(pattern => globSync(pattern.replace('${{ runner.temp }}', root)));
    expect(matched.sort()).toEqual(expected.sort());
  } finally { rmSync(root, { recursive: true }); }
});

it('prepares devices without credentials before private capture and always cleans only task devices', () => {
  const steps = workflow.jobs.simulator.steps;
  const prepare = steps.findIndex(step => step.name === 'Prepare both Simulator devices without reviewer credentials');
  const capture = steps.findIndex(step => step.env?.QA_REVIEWER_PASSWORD);
  expect(prepare).toBeGreaterThan(0);
  expect(prepare).toBeLessThan(capture);
  expect(JSON.stringify(steps[prepare])).not.toMatch(/secrets\.|QA_REVIEWER_PASSWORD/);
  const cleanup = steps.find(step => step.name === 'Shut down only task Simulator devices');
  const purchase = steps.findIndex(step => step.env?.QA_EXPIRED_REVIEWER_PASSWORD);
  expect(prepare).toBeLessThan(purchase);
  expect(cleanup.if).toBe('always() && (inputs.authenticated || inputs.purchase_screen)');
  expect(cleanup.run).toContain('--cleanup');
});
