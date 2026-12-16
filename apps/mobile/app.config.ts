import type { ExpoConfig, ConfigContext } from 'expo/config';

// package.json is the single source for the semantic mobile release version.
// Native store versions must stay numeric, so pre-release metadata is exposed
// separately to JavaScript while the generated native version uses its core.
const packageJson = require('./package.json') as { version: string };
const MOBILE_RELEASE_VERSION = packageJson.version;
const NATIVE_APP_VERSION = MOBILE_RELEASE_VERSION.split('-', 1)[0] || MOBILE_RELEASE_VERSION;

function releaseLabel(version: string): string | undefined {
  const prerelease = version.split('-', 2)[1];
  if (!prerelease) return undefined;
  const alpha = prerelease.match(/^alpha[.-]?(\d+)$/i);
  return alpha ? `Alpha-${alpha[1]}` : prerelease;
}

const MOBILE_RELEASE_LABEL = releaseLabel(MOBILE_RELEASE_VERSION);
const SENTRY_DSN = process.env.SENTRY_DSN?.trim() || undefined;
const SENTRY_ORGANIZATION = 'jason-mitchell';
const SENTRY_PROJECT = 'billmanager-mobile';

const EAS_PROJECT_ID = '061766ea-b874-4027-bcbb-a24b395cb8b6';
const IOS_BUNDLE_ID = 'com.brdweb.billmanager';
const ANDROID_PACKAGE = 'com.brdweb.billmanagermobile';
const IOS_PASSKEY_DOMAINS = Array.from(new Set([
  'app.billmanager.app',
  ...(process.env.BILLMANAGER_IOS_PASSKEY_DOMAINS ?? '')
    .split(',')
    .map((domain: string) => domain.trim().toLowerCase())
    .filter((domain: string) => /^[a-z0-9.-]+$/.test(domain)),
]));

export default ({ config }: ConfigContext): ExpoConfig => {
  const developmentBuild =
    process.env.EAS_BUILD_PROFILE === 'development' ||
    process.env.EAS_BUILD_PROFILE === 'development:device' ||
    process.env.BILLMANAGER_DEVELOPMENT_BUILD === 'true';
  // Internal preview APKs are installed on phones, which are arm64. The other
  // three ABIs are what push the native compile over the EAS medium worker's
  // memory limit. Production keeps the default ABI list.
  const previewAndroidApk = process.env.EAS_BUILD_PROFILE === 'preview';
  const buildEnvironment = developmentBuild ? 'development'
    : process.env.EAS_BUILD_PROFILE?.startsWith('preview') ? 'preview' : 'production';

  return {
    ...config,
    name: 'BillManager',
    slug: 'billmanager-mobile',
    owner: 'brdweb',
    version: NATIVE_APP_VERSION,
    orientation: 'default',
    icon: './assets/icon.png',
    scheme: 'billmanager',
    userInterfaceStyle: 'automatic',
    runtimeVersion: { policy: 'appVersion' },
    updates: {
      // Store-delivered releases run only their embedded bundle. Expo Update
      // requests have a diagnostic path outside our Sentry payload scrubber.
      enabled: developmentBuild,
      ...(developmentBuild ? { url: `https://u.expo.dev/${EAS_PROJECT_ID}` } : {}),
      checkAutomatically: developmentBuild ? 'ON_LOAD' : 'NEVER',
      useEmbeddedUpdate: true,
      fallbackToCacheTimeout: 0,
    },
    ios: {
      supportsTablet: true,
      bundleIdentifier: IOS_BUNDLE_ID,
      buildNumber: '1',
      associatedDomains: [
        'applinks:app.billmanager.app',
        ...IOS_PASSKEY_DOMAINS.map((domain) => `webcredentials:${domain}`),
      ],
      entitlements: {
        'com.apple.security.application-groups': [`group.${IOS_BUNDLE_ID}`],
      },
      infoPlist: {
        ITSAppUsesNonExemptEncryption: false,
        BillManagerPasskeyRPDomains: IOS_PASSKEY_DOMAINS,
        NSAppTransportSecurity: developmentBuild
          ? {
              NSAllowsArbitraryLoads: true,
              NSAllowsLocalNetworking: true,
            }
          : {
              NSAllowsArbitraryLoads: false,
              NSAllowsLocalNetworking: false,
            },
      },
    },
    android: {
      package: ANDROID_PACKAGE,
      // Keep this above the highest previously distributed Android build so
      // preview APKs can be installed as updates on test devices.
      versionCode: 9,
      adaptiveIcon: {
        foregroundImage: './assets/adaptive-icon.png',
        backgroundColor: '#005a45',
      },
      predictiveBackGestureEnabled: true,
      intentFilters: [
        {
          action: 'VIEW',
          autoVerify: true,
          category: ['BROWSABLE', 'DEFAULT'],
          data: [
            {
              scheme: 'https',
              host: 'app.billmanager.app',
              pathPrefix: '/',
            },
          ],
        },
      ],
    },
    web: {
      bundler: 'metro',
      favicon: './assets/favicon.png',
    },
    plugins: [
      './plugins/withLocalNotificationsOnly',
      './plugins/withReleaseLintDisabled',
      './plugins/withAndroidBuildMemory',
      [
        '@sentry/react-native/expo',
        {
          organization: SENTRY_ORGANIZATION,
          project: SENTRY_PROJECT,
          url: 'https://sentry.io/',
          experimental_android: {
            enableAndroidGradlePlugin: true,
            uploadNativeSymbols: true,
            autoUploadNativeSymbols: true,
            includeProguardMapping: true,
            autoUploadProguardMapping: true,
            includeNativeSources: false,
            includeSourceContext: false,
          },
        },
      ],
      [
        'expo-secure-store',
        {
          configureAndroidBackup: false,
          faceIDPermission: 'Allow BillManager to protect your financial information with Face ID.',
        },
      ],
      [
        'expo-local-authentication',
        {
          faceIDPermission: 'Allow BillManager to unlock with Face ID.',
        },
      ],
      [
        'expo-notifications',
        {
          color: '#00875a',
          defaultChannel: 'bill-reminders',
        },
      ],
      [
        'expo-splash-screen',
        {
          backgroundColor: '#005a45',
          image: './assets/splash-icon.png',
          imageWidth: 180,
          resizeMode: 'contain',
        },
      ],
      [
        'expo-sqlite',
        {
          enableFTS: true,
          useSQLCipher: true,
        },
      ],
      [
        'expo-widgets',
        {
          bundleIdentifier: `${IOS_BUNDLE_ID}.widgets`,
          groupIdentifier: `group.${IOS_BUNDLE_ID}`,
          widgets: [
            {
              name: 'BillManagerUpcoming',
              displayName: 'BillManager Upcoming',
              description: 'See what is due next without opening BillManager.',
              supportedFamilies: ['systemSmall', 'systemMedium', 'systemLarge'],
            },
          ],
        },
      ],
      [
        'expo-build-properties',
        {
          android: {
            // Google Play requires target API 36. SDK 58's Android libraries
            // require compiling against API 37; that does not change the
            // runtime target. Keep these explicit so a tooling change cannot
            // silently lower them.
            compileSdkVersion: 37,
            targetSdkVersion: 36,
            buildToolsVersion: '37.0.0',
            usesCleartextTraffic: developmentBuild,
            ...(previewAndroidApk ? { buildArchs: ['arm64-v8a'] } : {}),
          },
        },
      ],
      // App Store / Google Play subscriptions (docs/in-app-billing.md). Pin
      // Google Play so release builds never select another Android store.
      ['expo-iap', { android: { store: 'play' } }],
      'expo-localization',
      'expo-sharing',
      'expo-background-task',
      'expo-web-browser',
      'expo-updates',
      'expo-font',
    ],
    extra: {
      ...config.extra,
      allowCleartextDevelopmentServers: developmentBuild,
      releaseVersion: MOBILE_RELEASE_VERSION,
      buildEnvironment,
      releaseLabel: MOBILE_RELEASE_LABEL,
      // Sentry DSNs are public client routing keys. The upload token is never
      // included in app config; EAS supplies SENTRY_AUTH_TOKEN at build time.
      sentryDsn: SENTRY_DSN,
      eas: {
        projectId: EAS_PROJECT_ID,
      },
    },
  };
};
