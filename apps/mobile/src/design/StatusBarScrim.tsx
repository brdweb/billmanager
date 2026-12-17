import React, { useContext } from 'react';
import { StyleSheet, View } from 'react-native';
import { HeaderShownContext } from '@react-navigation/elements';
import { SafeAreaInsetsContext } from 'react-native-safe-area-context';
import type { AdaptivePlatform } from './tokens';
import { statusBarScrimHeight } from './statusBarScrimHeight';

/**
 * On iOS a screen without a native header scrolls its content under the transparent status
 * bar, so text collides with the clock and battery. This paints the status-bar area in the
 * screen's background colour. Android routes take the inset as padding (useAndroidTopInset).
 * Render it after the scroll view, inside the screen's root view.
 */
export default function StatusBarScrim({ platform, color }: { platform: AdaptivePlatform; color: string }) {
  const insets = useContext(SafeAreaInsetsContext);
  const headerShown = useContext(HeaderShownContext);
  const height = statusBarScrimHeight(platform, headerShown, insets?.top);
  if (height === 0) return null;
  return (
    <View
      testID="status-bar-scrim"
      pointerEvents="none"
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      style={[styles.scrim, { height, backgroundColor: color }]}
    />
  );
}

const styles = StyleSheet.create({
  scrim: { position: 'absolute', top: 0, left: 0, right: 0 },
});
