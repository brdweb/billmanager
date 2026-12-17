import type { AdaptivePlatform } from './tokens';

/** Status-bar height to paint over on iOS screens that have no native header; 0 elsewhere. */
export function statusBarScrimHeight(platform: AdaptivePlatform, headerShown: boolean, top: number | undefined): number {
  return platform === 'ios' && !headerShown ? Math.max(0, top ?? 0) : 0;
}
