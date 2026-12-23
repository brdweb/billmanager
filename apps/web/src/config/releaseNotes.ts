/**
 * Release Notes Configuration
 *
 * HOW TO ADD RELEASE NOTES FOR A NEW VERSION:
 *
 * 1. Add a new entry at the TOP of the `releaseNotes` array (newest first)
 * 2. Update the version number in these files:
 *    - apps/server/config.py (SERVER_VERSION)
 *    - apps/server/.env.example (APP_VERSION example)
 *    - apps/server/openapi.yaml
 *    - apps/web/package.json
 *    - apps/web/package-lock.json
 *    - apps/web/src/config/releaseNotes.de.ts (matching localized entry)
 *    - README.md (What's New section)
 * 3. The `currentVersion` export automatically uses the first entry's version
 *
 * RELEASE NOTE STRUCTURE:
 * {
 *   version: '3.8.0',           // Semver version string
 *   date: '2026-02-01',         // ISO date (YYYY-MM-DD)
 *   title: 'Feature Name',      // Short title for the release
 *   sections: [                 // Array of sections (New Features, Bug Fixes, etc.)
 *     {
 *       heading: 'New Features',
 *       items: ['Feature 1 description', 'Feature 2 description'],
 *     },
 *   ],
 * }
 *
 * COMMON SECTION HEADINGS:
 * - 'New Features' - Major new functionality
 * - 'Improvements' - Enhancements to existing features
 * - 'Bug Fixes' - Fixed issues
 * - 'Security' - Security-related changes
 * - 'Breaking Changes' - Changes requiring user action
 *
 * The release notes modal automatically shows to users when they log in
 * after a new version is released (tracked via localStorage).
 */

export interface ReleaseNote {
  version: string;
  date: string;
  title: string;
  sections: {
    heading: string;
    items: string[];
  }[];
}

export const releaseNotes: ReleaseNote[] = [
  {
    version: '4.15.0',
    date: '2026-12-23',
    title: 'Inactive account policy for BillManager Cloud',
    sections: [
      { heading: 'Improvements', items: [
        'BillManager Cloud will remove accounts that nobody uses for 180 days. The account owner gets an email at least 30 days before, and signing in keeps the account. Accounts with Pro and self-hosted servers are not affected.',
      ] },
    ],
  },
  {
    version: '4.14.0',
    date: '2026-12-17',
    title: 'Pro through the App Store and Google Play',
    sections: [
      { heading: 'New Features', items: [
        'Pro bought in the iOS app, the Android app or on the website now unlocks Pro everywhere.',
        'The billing page shows when your subscription is managed in the App Store or Google Play, with a link to manage it there.',
      ] },
      { heading: 'Bug Fixes', items: [
        'The server recovers its database connections after a database restart instead of returning errors.',
      ] },
    ],
  },
  {
    version: '4.13.9',
    date: '2026-12-08',
    title: 'Passkey fix and security updates',
    sections: [
      { heading: 'Bug Fixes', items: [
        'Adding a passkey no longer fails with a server error when your account already has one.',
      ] },
      { heading: 'Security', items: [
        'Updated server and web dependencies, including a patched file-locking library and the latest Authlib.',
      ] },
    ],
  },
  {
    version: '4.13.8',
    date: '2026-12-04',
    title: 'Web and server updates',
    sections: [{ heading: 'Updates', items: [
      'Updated web dependencies, Stripe payment processing libraries, and optional server crash reporting.',
    ] }],
  },
  {
    version: '4.13.7',
    date: '2026-11-15',
    title: 'iOS App Sign-In and Updates',
    sections: [
      { heading: 'Bug Fixes', items: [
        'Signing in with Apple from the iOS app now returns to the app instead of stopping on a web page. This takes effect with the next iOS app version',
      ] },
      { heading: 'Security', items: [
        'Updated server dependencies, including Gunicorn, the Stripe SDK, psycopg, Sentry and Resend, plus web dependency updates',
      ] },
    ],
  },
  {
    version: '4.13.6',
    date: '2026-11-09',
    title: 'Resubscribing and Billing Dates',
    sections: [
      { heading: 'Bug Fixes', items: [
        'If your Pro subscription has ended, the Billing page offers Get Pro again so you can resubscribe on the web',
        'A subscription that needs attention, such as an overdue payment, now gets a clear message that points to the billing portal when you can open it',
        'Ended subscriptions no longer show a past renewal date, and a subscription set to cancel shows "Cancels on" instead of "Renews on"',
      ] },
      { heading: 'Security', items: [
        'Updated server dependencies, including Authlib, psycopg, Sentry and Resend, plus web dependency updates',
      ] },
    ],
  },
  {
    version: '4.13.5',
    date: '2026-11-03',
    title: 'Accurate Plan Usage',
    sections: [
      { heading: 'Bug Fixes', items: [
        'Plan usage now counts your active bills on Pro, where bills are unlimited, instead of showing 0 in the mobile app',
      ] },
    ],
  },
  {
    version: '4.13.4',
    date: '2026-11-02',
    title: 'Clear Pro Checkout and Billing Fixes',
    sections: [
      { heading: 'Improvements', items: [
        'The Billing page shows the Pro price and automatic renewal terms before checkout, with links to the Terms of Service and Privacy Policy',
        'Returning from checkout confirms the result: a completed payment waits for Pro to activate, and a canceled checkout confirms you were not charged',
        'The trial note explains that subscribing during the free trial ends the trial and starts paid billing right away',
        'Only the account owner sees Get Pro on the Billing page; other users in the account see a note that the account owner manages billing',
        'Refreshed web and server dependencies, including the Stripe SDK 16.1 and Mantine 9.7.4',
      ] },
      { heading: 'Bug Fixes', items: [
        'Subscription renewals reported by Stripe now update your plan status and billing period, and failed payments mark the subscription as past due',
        'Customers whose earlier subscription ended can subscribe to Pro again',
        'Accounts with a subscription that needs attention, such as an overdue payment, are directed to the billing portal instead of starting a second subscription',
        'A late invoice can no longer reopen a canceled subscription',
        'Canceling a first checkout no longer shows a pending plan, and the account owner can still choose Get Pro',
      ] },
      { heading: 'Security', items: [
        'Patched the joserfc, pyasn1, and follow-redirects dependencies',
      ] },
    ],
  },
  {
    version: '4.13.3',
    date: '2026-10-29',
    title: 'Account Boundaries and Session Recovery',
    sections: [
      { heading: 'Bug Fixes', items: [
        'Sign-in methods consistently identify account owners, and managed users no longer see owner-only controls',
        'Switching accounts or bill groups clears old bills and ignores late responses from the previous view',
        'Sessions recover when a previously selected bill group has been removed or access has changed',
        'Subscription plan changes report their existing immediate behavior and update the local plan after provider confirmation',
        'Release-note dates display the correct calendar day across time zones',
        'Guarded settlement payments reject stale versions or changed bill occurrences instead of undoing an existing payment',
        'Shared payment requests carry an explicit paid or unpaid intent, so retrying after a lost response cannot reverse a recorded change',
        'Shared payment actions on the web keep their original request when retried and ignore clicks or responses from a previous account, group, or view',
        'Manage subscription is hidden when billing management is unavailable, such as for locally granted Pro accounts',
      ] },
      { heading: 'Security', items: [
        'Patched the server msgpack dependency',
      ] },
    ],
  },
  {
    version: '4.13.2',
    date: '2026-10-22',
    title: 'Insights Ranges and Shared-Bill Totals',
    sections: [
      { heading: 'Bug Fixes', items: [
        'Mobile Insights 6-month, 12-month, and Yearly ranges now drive real totals and forecasts, with every recurrence projected',
        'Mobile Analytics ranges are the next 6 or 12 months, Yearly is the calendar year, and cash flow keeps payments already recorded this month',
        'Yearly, monthly-comparison, and by-account stats count shared-bill payments in the correct direction',
      ] },
      { heading: 'Improvements', items: [
        'Mobile crash reporting is documented for developers',
        'Refreshed web, server, and mobile dependencies, including sentry-sdk 2.72, authlib 1.9.1, and security patch releases',
      ] },
    ],
  },
  {
    version: '4.13.1',
    date: '2026-10-13',
    title: 'Billing Webhook Fix and Dependency Refresh',
    sections: [
      { heading: 'Bug Fixes', items: [
        'Stripe webhooks are processed again: checkout completion, renewals, cancellations, and plan changes now apply to your account',
        'Subscription billing periods are read correctly from current Stripe subscription data',
      ] },
      { heading: 'Improvements', items: [
        'Checkout uses the current Stripe API and keeps card-only payment',
        'Refreshed web and server dependencies, including Mantine 9.7, Stripe 16, and security patch releases',
      ] },
    ],
  },
  {
    version: '4.13.0',
    date: '2026-09-30',
    title: 'Pro Plan and Reliable Billing',
    sections: [
      { heading: 'New Features', items: [
        'Basic and Plus are now one Pro plan: $2.99/month or $24/year with unlimited bills, 6 users, and 3 bill groups',
        'New accounts start with a 30-day Pro trial, no card required; existing Basic and Plus subscriptions keep Pro access',
      ] },
      { heading: 'Improvements', items: [
        'Stripe webhooks are recorded and processed reliably, and billing fails closed when payment configuration is incomplete',
        'Canceled or changed checkouts now reconcile plan access correctly',
        'Self-hosted servers can opt in to privacy-filtered crash reporting; it stays off unless configured',
      ] },
      { heading: 'Security', items: [
        'Refreshed web, server, and mobile dependencies, including fixes for newly published advisories',
      ] },
    ],
  },
  {
    version: '4.12.2',
    date: '2026-09-06',
    title: 'Account and Tenant Security',
    sections: [{ heading: 'Security', items: [
      'Strengthened invitation ownership and bill-share recipient checks',
      'Sensitive credential changes and passwordless account deletion now require fresh identity confirmation',
      'Protected login email addresses from administrative replacement and corrected paid-plan reconciliation',
      'Bound mobile OAuth callbacks to the initiating app and bundled API documentation scripts locally',
      'Separated telemetry ingestion from operator statistics and trusted deployment alerts',
    ] }],
  },
  {
    version: '4.12.1',
    date: '2026-08-27',
    title: 'Reliable Mobile Passkeys',
    sections: [
      {
        heading: 'Bug Fixes',
        items: [
          'Android Digital Asset Links are now served from the production frontend build used by the container image',
          'Apple app-site association files use the same production-safe path resolution',
          'Passkey verification failures now identify common configuration and credential problems more clearly',
        ],
      },
    ],
  },
  {
    version: '4.12.0',
    date: '2026-08-26',
    title: 'Complete Upcoming Schedules',
    sections: [
      {
        heading: 'Upcoming Bills',
        items: [
          'Upcoming date filters now show every recurring bill and deposit occurrence inside the selected window',
          'Weekly, biweekly, monthly, quarterly, yearly, and custom schedules are projected from their next due date',
          'Sidebar counts include projected occurrences while edit and payment actions remain tied to the underlying recurring entry',
        ],
      },
    ],
  },
  {
    version: '4.11.0',
    date: '2026-08-24',
    title: 'Deterministic Dependencies',
    sections: [
      {
        heading: 'Build Reliability',
        items: [
          'Added an exact Python dependency lock shared by local setup, CI security audits, and production container builds',
          'Added a CI consistency check that prevents declared requirements and the committed lockfile from drifting',
          'Enabled grouped Dependabot maintenance for npm, Python, Docker, and GitHub Actions dependencies',
        ],
      },
    ],
  },
  {
    version: '4.10.0',
    date: '2026-08-24',
    title: 'Ecosystem Migrations',
    sections: [
      {
        heading: 'Major Library Upgrades',
        items: [
          'Validated Mantine 9, Vite 8, Vitest 4, and TypeScript 6 across the supported frontend surfaces',
          'Validated Stripe 15 and Gunicorn 26 for the administration service',
          'Updated compatibility tests and completed audit, production build, and container verification for the migrations',
        ],
      },
    ],
  },
  {
    version: '4.9.0',
    date: '2026-08-24',
    title: 'Runtime Modernization',
    sections: [
      {
        heading: 'Build and Runtime Support',
        items: [
          'Standardized production and development builds on Node 24 LTS and Python 3.14',
          'Added explicit Node engine constraints to prevent unsupported build environments',
          'Validated the complete application and multi-architecture container build on the modern runtime baseline',
        ],
      },
    ],
  },
  {
    version: '4.8.0',
    date: '2026-08-24',
    title: 'Dependency Security Baseline',
    sections: [
      {
        heading: 'Security and Maintenance',
        items: [
          'Validated the supported web and Python dependency trees without known audit findings',
          'Kept Node 24 LTS, Expo SDK 57, React Native 0.86, Mantine 9, and Vite 8 as the supported build baseline',
          'Required backend, web, mobile, security, and container validation before publishing the release image',
        ],
      },
    ],
  },
  {
    version: '4.7.6',
    date: '2026-08-15',
    title: 'Security Hardening',
    sections: [
      {
        heading: 'Security',
        items: [
          'Kept OAuth PKCE secrets server-side, bound account linking to the authenticated user, and required verified provider email claims',
          'Made refresh tokens, OAuth state, and two-factor challenges atomic one-time credentials and revoked old sessions after password changes',
          'Strengthened tenant, share, telemetry, push-device, request-size, deployment, HTML, and CSV security boundaries',
        ],
      },
    ],
  },
  {
    version: '4.7.5',
    date: '2026-08-12',
    title: 'Android Sign-In Completion',
    sections: [
      {
        heading: 'Fixes',
        items: [
          'Added native Google sign-in on Android through Credential Manager instead of a browser OAuth redirect',
          'Stopped successful Microsoft and passkey sign-ins from returning to the authentication flow',
        ],
      },
    ],
  },
  {
    version: '4.7.4',
    date: '2026-08-11',
    title: 'Mobile Sign-In Reliability',
    sections: [
      {
        heading: 'Fixes',
        items: [
          'Made Google, Apple, Microsoft, and configured SSO providers visible before the fresh-install login screen appears',
          'Published the Android app association required for passkeys and shared credentials in Credential Manager and password managers',
        ],
      },
    ],
  },
  {
    version: '4.7.3',
    date: '2026-08-06',
    title: 'Zero-Value Payments',
    sections: [
      {
        heading: 'Fixes',
        items: [
          'Allowed zero-value payments to advance recurring bills when no balance is due',
          'Included zero-value payment occurrences in variable-bill averages while continuing to reject negative and invalid amounts',
          'Aligned the mobile app with the latest published Expo SDK 57 patch dependencies',
        ],
      },
    ],
  },
  {
    version: '4.7.2',
    date: '2026-07-30',
    title: 'Aligned Dashboard Actions',
    sections: [
      {
        heading: 'Improvements',
        items: [
          'Matched the Quick Actions panel width to the Monthly Total card on wide desktop layouts',
          'Gave the Upcoming Bills table the remaining horizontal space while preserving tablet and mobile stacking behavior',
        ],
      },
    ],
  },
  {
    version: '4.7.1',
    date: '2026-07-30',
    title: 'Compact Responsive Layout',
    sections: [
      {
        heading: 'Improvements',
        items: [
          'Reduced duplicate sidebar and dashboard spacing on scaled displays and narrower desktop viewports',
          'Kept summary icons and bill actions aligned while containing wide upcoming-bill tables on mobile screens',
        ],
      },
    ],
  },
  {
    version: '4.7.0',
    date: '2026-07-30',
    title: 'Modernized Application Platform',
    sections: [
      {
        heading: 'Web Experience',
        items: [
          'Upgraded the navigation and interface foundations to React Router 8 and Mantine 9 while preserving routes, settings, dialogs, charts, and browser navigation',
          'Improved the compact web header so bill group, theme, administration, and sign-out controls remain usable on phone-sized screens',
        ],
      },
      {
        heading: 'Compatibility and Reliability',
        items: [
          'Refreshed React, Vite, Playwright, the DOM test environment, Expo SDK 57 patches, React Native, Stripe, Resend, and compatible supporting libraries',
          'Validated clean installs, web and mobile tests, Chromium workflows, the production image, and PostgreSQL 17 with no database migration required',
        ],
      },
    ],
  },
  {
    version: '4.6.1',
    date: '2026-07-24',
    title: 'Currency Preference Reliability',
    sections: [
      {
        heading: 'Bug Fixes',
        items: [
          'Changing the mobile interface language now preserves the signed-in user\'s selected currency and money-input precision',
          'The published login API contract now includes the user currency used by generated clients immediately after authentication',
        ],
      },
    ],
  },
  {
    version: '4.6.0',
    date: '2026-07-24',
    title: 'Unified Settings and Personal Currency',
    sections: [
      {
        heading: 'Settings Experience',
        items: [
          'Restored the full Settings page with accessible account, user administration, and bill group tabs',
          'The application menu now navigates directly to Settings for both administrators and regular users',
        ],
      },
      {
        heading: 'Personal Currency',
        items: [
          'Each user can select their own currency from Settings on web or mobile, with the preference synchronized across devices',
          'Existing installations inherit the former deployment currency during migration; DEFAULT_CURRENCY is no longer required at runtime',
        ],
      },
    ],
  },
  {
    version: '4.5.2',
    date: '2026-07-24',
    title: 'Mobile SDK Compatibility',
    sections: [
      {
        heading: 'Improvements',
        items: [
          'Aligned Expo SDK 57 runtime and native module patch versions with the current compatibility matrix',
          'Restored reproducible mobile compatibility validation in GitHub Actions for Android and iOS preview builds',
        ],
      },
    ],
  },
  {
    version: '4.5.1',
    date: '2026-07-24',
    title: 'Localization and Currency Foundation',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Language catalogs are now discovered automatically on the web and synchronized to mobile, making future language additions a focused translation task',
          'Deployments can select from USD, EUR, JPY, GBP, CNY, CHF, AUD, CAD, HKD, SGD, INR, KRW, SEK, NZD, and MXN for consistent currency formatting and validation',
        ],
      },
      {
        heading: 'Reliability and Experience',
        items: [
          'Shared-bill settlements and cash-flow forecasts now respect the configured currency precision, including whole-unit JPY and KRW amounts',
          'Restored the compact Settings page and separate Admin modal to retain the familiar web layout',
          'Android preview builds use version code 6 so they can install as updates on existing test devices',
        ],
      },
    ],
  },
  {
    version: '4.4.1',
    date: '2026-07-19',
    title: 'Dependency and Toolchain Maintenance',
    sections: [
      {
        heading: 'Improvements',
        items: [
          'Updated the Expo SDK 57 runtime, navigation, form, icon, localization, and build packages to the versions validated for internal iOS and Android builds',
          'Refreshed the web compiler, lint, icon, and localization dependencies and moved GitHub Actions to the current Node setup action',
        ],
      },
      {
        heading: 'Backend Reliability',
        items: [
          'Updated the Resend and Stripe SDKs for additive API improvements, corrected response and error handling, and reduced Stripe client cold-start latency',
          'Dependency audits found no known vulnerabilities, and this maintenance release requires no database or API migration',
        ],
      },
    ],
  },
  {
    version: '4.4.0',
    date: '2026-07-16',
    title: 'Deletion Safety and Self-Hosted Reliability',
    sections: [
      {
        heading: 'Administrator Notice',
        items: [
          'On first startup after upgrading, PostgreSQL migration 20260716_01 replaces three foreign-key constraints and may briefly block writes while existing rows are validated; use a normal maintenance window and start one application replica first',
          'No manual SQL or data conversion is required; the migration aligns bill-share, category-budget, and registered-device cleanup with the schema already intended by BillManager',
        ],
      },
      {
        heading: 'Security and Data Integrity',
        items: [
          'Full account erasure now includes nested managed users and their bill groups, cancels live Stripe subscriptions first, and preserves local data when Stripe cannot confirm cancellation',
          'User, bill, and bill-group deletion now cleans up dependent authentication, sharing, ownership, and audit records without leaving billable subscriptions or triggering foreign-key server errors',
        ],
      },
      {
        heading: 'Self-Hosted Improvements',
        items: [
          'Archived bills are reachable again, shared-bill access works outside SaaS mode, and the reminder drawer is fully translated',
          'The complete backend suite now runs independently in both self-hosted and SaaS modes to catch deployment-specific regressions',
        ],
      },
    ],
  },
  {
    version: '4.3.3',
    date: '2026-07-15',
    title: 'BillManager Mobile Alpha-1',
    sections: [
      {
        heading: 'New Features',
        items: [
          'BillManager Mobile is now marked 1.0.0-alpha.1 (Alpha-1) for internal iOS and Android testing with native-adaptive navigation, encrypted offline data, local reminders, biometrics, passkeys, and widgets',
        ],
      },
      {
        heading: 'Improvements',
        items: [
          'Mobile Settings and release details display the Alpha-1 milestone while generated native builds retain the store-compatible 1.0.0 version',
        ],
      },
      {
        heading: 'Bug Fixes',
        items: [
          'One-time bills now stop after their scheduled occurrence in mobile reminders, calendar, analytics, and optimistic payment handling',
          'Shared-bill invitations now display the canonical owner and recipient details while preserving compatibility with older servers',
        ],
      },
    ],
  },
  {
    version: '4.3.2',
    date: '2026-07-15',
    title: 'Security and Data Integrity Coverage',
    sections: [
      {
        heading: 'Security',
        items: [
          'Added regression coverage that verifies bill moves, budget writes, and payment changes cannot cross bill-group boundaries',
        ],
      },
      {
        heading: 'Data Integrity',
        items: [
          'Offline sync now has regression coverage for rejecting cross-group mutations and preserving newer server data when a client is stale',
        ],
      },
      {
        heading: 'Bug Fixes',
        items: [
          'Restored parity in v2 bill-group administration, including access-listing before deletion and account-level access controls',
        ],
      },
    ],
  },
  {
    version: '4.3.1',
    date: '2026-07-15',
    title: 'Unified Settings and Localization Fixes',
    sections: [
      {
        heading: 'Improvements',
        items: [
          'Account settings and administration now share a full-page workspace; regular users see Settings, while admins also receive Users and Bill Groups tabs',
        ],
      },
      {
        heading: 'Bug Fixes',
        items: [
          'Choosing English now uses USD and choosing German uses EUR, including when a saved language preference is restored after a reload',
          'Bill-group deletion can once again list affected users through the v2 database-access endpoint before confirmation',
        ],
      },
    ],
  },
  {
    version: '4.3.0',
    date: '2026-07-10',
    title: 'Internationalization and Self-Hosted Flexibility',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Choose English or German in Settings; interface text, dates, exports, and print output follow your selected language',
          'Self-hosted deployments can set DEFAULT_CURRENCY and DEFAULT_LOCALE to format amounts for their region',
        ],
      },
      {
        heading: 'Improvements',
        items: [
          'Reminder alerts now sit at the lower-right and hide while their slide-out drawer is open',
          'Web and mobile libraries, Python tooling, and supported Node.js and PostgreSQL runtimes were refreshed',
        ],
      },
    ],
  },
  {
    version: '4.2.2',
    date: '2026-07-08',
    title: 'Analytics Workspace and Performance Update',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Analytics sections can now be collapsed and reordered with a per-user saved layout',
          'Cash Flow Forecast moved into Analytics alongside the other planning views',
          'Reminder alerts now appear as a floating bell indicator and open in a side drawer',
        ],
      },
      {
        heading: 'Improvements',
        items: [
          'Category spending is now visualized as stacked bar and area charts instead of category budget cards',
          'The web bundle is split by route, modal, and vendor area to remove the large bundle warning and reduce the initial app chunk',
          'Mantine, Recharts, Python dependencies, PostgreSQL defaults, and the production Python runtime were updated',
        ],
      },
    ],
  },
  {
    version: '4.2.1',
    date: '2026-07-08',
    title: 'Dark Mode Reminder Alert Readability',
    sections: [
      {
        heading: 'Bug Fixes',
        items: [
          'Reminder alert cards now use theme-aware surfaces so bill names stay readable in dark mode',
          'Overdue alert cards use the same dark-mode-safe card treatment',
        ],
      },
    ],
  },
  {
    version: '4.2.0',
    date: '2026-07-08',
    title: 'Provider-Neutral Outbound Email',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Self-hosted installs can send password reset, verification, invitation, shared bill, and email OTP messages through SMTP',
          'Outbound email can now be selected with EMAIL_PROVIDER=smtp, resend, or none',
          'SMTP configuration supports host, port, STARTTLS, SSL, optional authentication, timeout, sender, and app URL settings',
        ],
      },
      {
        heading: 'Improvements',
        items: [
          'Existing Resend configurations continue to work for hosted and current deployments',
          'Admin UI, Docker Compose, environment examples, and README documentation now describe outbound email instead of Resend-only setup',
          'Self-hosted documentation clarifies that BillManager does not bundle a production SMTP server and should use a mail provider or existing relay',
        ],
      },
    ],
  },
  {
    version: '4.1.1',
    date: '2026-07-08',
    title: 'Self-Hosted OIDC Providers',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Generic OIDC sign-in for self-hosted providers such as Authelia, Authentik, Keycloak, and other OpenID Connect IdPs',
          'Configurable token endpoint client authentication with client_secret_post, client_secret_basic, none, or auto modes',
          'Configurable OIDC claim mapping for email, username, and display-name claims',
        ],
      },
      {
        heading: 'Security',
        items: [
          'OIDC authorization code flow uses PKCE, nonce validation, signed state, JWKS ID token verification, and state replay protection',
          'Linked-account sign-in safely matches existing users by provider subject or verified email',
          'Optional email verification bypass is available for trusted self-hosted providers that do not emit email_verified',
        ],
      },
    ],
  },
  {
    version: '4.1.0',
    date: '2026-06-08',
    title: 'Planning, Budgets, and Shared Bill Settlements',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Category budgets with monthly limits, budget progress, and over-budget indicators in Analytics',
          'Cash Flow Forecast on the Dashboard with starting balance, 30/60/90 day horizons, projected balances, and upcoming cash events',
          'Settlements page for shared bills showing what is owed to you, what you owe, person-level net balances, and recent settled shares',
          'Per-bill reminder preferences with upcoming, due today, deposit, and overdue alert support',
        ],
      },
      {
        heading: 'Improvements',
        items: [
          'Bills now support categories and notes throughout create, edit, filters, exports, and sync payloads',
          'Shared bill payables are included in cash-flow projections so split expenses are visible before they are paid',
          'Dashboard reminder alerts now honor each bill\'s configured reminder windows',
        ],
      },
    ],
  },
  {
    version: '4.0.2',
    date: '2026-03-30',
    title: 'Security Hardening and Release Stability',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Social Login (OIDC) - Sign in with Google, Apple, Microsoft, or any OIDC provider',
          'Microsoft login with Azure AD multi-tenant support',
          'Generic OIDC/SSO integration for self-hosted deployments (Keycloak, Authentik, Okta, etc.)',
          'Configurable claim mapping for custom OIDC providers',
          'Two-Factor Authentication - Email OTP and passkey (WebAuthn) support',
          'Recovery codes for 2FA backup access',
          'Linked Accounts management - connect and disconnect OAuth providers',
          'Security Settings page for managing 2FA and passkeys',
        ],
      },
      {
        heading: 'Security',
        items: [
          'ID token signature verification for supported social login providers',
          'Cryptographically secure OTP generation',
          'OAuth state token replay protection',
          'Brute-force protection on 2FA verification',
          'Email normalization for consistent account linking',
        ],
      },
    ],
  },
  {
    version: '3.8.1',
    date: '2026-02-09',
    title: 'Dashboard & Analytics Overhaul',
    sections: [
      {
        heading: 'New Features',
        items: [
          'New Dashboard page with stat cards, upcoming bills, and recent payments',
          'New Calendar page with multi-month view and bill due date indicators',
          'New Analytics page with spending trends, account breakdown, year-over-year comparison, and yearly summary',
          'Clickable stat cards on Dashboard navigate to filtered Bills view',
          'Filter indicator banner on Bills page shows active filters with clear button',
          'Payment History is now a dedicated sidebar navigation link',
        ],
      },
      {
        heading: 'Improvements',
        items: [
          'Sidebar calendar click navigates to Bills page filtered by selected date',
          'Upcoming Bills sidebar filters navigate to Bills page',
          'All Payments page defaults to past 30 days date range',
          'Monthly Total stat card shows paid and remaining breakdown',
          'Yearly summary cards show labeled Expenses, Deposits, and Net totals',
          'Version and license footer pinned to bottom of sidebar',
          'Need Help link visible in sidebar footer on every page',
        ],
      },
      {
        heading: 'Bug Fixes',
        items: [
          'Fixed editing payments from All Payments page not saving changes',
          'Fixed deleting payments from All Payments page not refreshing the list',
          'Fixed yearly summary background too bright in dark mode',
          'Fixed "Today" button text clipped on Calendar page',
        ],
      },
    ],
  },
  {
    version: '3.7.0',
    date: '2026-01-19',
    title: 'All Buckets View',
    sections: [
      {
        heading: 'New Features',
        items: [
          'All Buckets view - See and manage bills from all your bill groups in one place',
          'Create bills with explicit bucket selection when viewing All Buckets',
          'Move existing bills between buckets when editing',
          'Monthly stats aggregate across all accessible databases in All Buckets mode',
          'Mobile app fully supports All Buckets view with bucket selector',
        ],
      },
      {
        heading: 'Bug Fixes',
        items: [
          'Edit user modal now correctly pre-selects bill group checkboxes',
          'Database dropdown updates immediately after changing user permissions',
        ],
      },
    ],
  },
  {
    version: '3.6.1',
    date: '2026-01-15',
    title: 'Security Hardening',
    sections: [
      {
        heading: 'Security',
        items: [
          'Prevented exception information exposure in API responses',
          'Updated dependencies to address security vulnerabilities',
          'Improved input validation across API endpoints',
        ],
      },
      {
        heading: 'Bug Fixes',
        items: [
          'Fixed CI test database configuration issues',
          'Resolved TypeScript errors in API client',
        ],
      },
    ],
  },
  {
    version: '3.6.0',
    date: '2026-01-10',
    title: 'Shared Bills',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Share bills with other users for split expenses',
          'Configure split amounts: percentage, fixed amount, or equal split',
          'Track when sharees mark their portion as paid',
          'Payments from sharees appear as income in your trends',
          'Pending share invitations with accept/decline workflow',
        ],
      },
      {
        heading: 'Improvements',
        items: [
          'Enhanced payment history with share payment indicators',
          'New Shared Bills section in mobile app',
        ],
      },
    ],
  },
  {
    version: '3.5.0',
    date: '2025-12-20',
    title: 'Mobile App & Push Notifications',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Native mobile app for Android (iOS coming soon)',
          'Push notifications for bill reminders',
          'Offline-first sync with conflict resolution',
          'Device management in account settings',
        ],
      },
      {
        heading: 'API',
        items: [
          'New JWT-based API v2 for mobile apps',
          'Delta sync endpoint for efficient data transfer',
          'Device registration for push notifications',
        ],
      },
    ],
  },
  {
    version: '3.4.0',
    date: '2025-12-01',
    title: 'User Invitations',
    sections: [
      {
        heading: 'New Features',
        items: [
          'Email-based user invitations',
          'Invite users with pre-configured bill group access',
          'Invited users set their own password on first login',
          'Manage pending invitations in admin panel',
        ],
      },
    ],
  },
];

export const currentVersion = releaseNotes[0].version;

// localStorage key for tracking seen version
const SEEN_VERSION_KEY = 'billmanager_seen_version';

// Helper function to check if there are new release notes to show
export function hasUnseenReleaseNotes(): boolean {
  const seenVersion = localStorage.getItem(SEEN_VERSION_KEY);
  if (!seenVersion) return true;
  return seenVersion !== currentVersion;
}

// Helper function to mark current version as seen
export function markVersionAsSeen(): void {
  localStorage.setItem(SEEN_VERSION_KEY, currentVersion);
}

// Helper function to get initial index for a version
export function getVersionIndex(version?: string): number {
  if (!version) return 0;
  const index = releaseNotes.findIndex((r) => r.version === version);
  return index >= 0 ? index : 0;
}
