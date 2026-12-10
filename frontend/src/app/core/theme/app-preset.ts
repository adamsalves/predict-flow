import { definePreset } from '@primeuix/themes';
import Aura from '@primeuix/themes/aura';

/**
 * Demo preset (ADR-0008 token layer, ADR-0010 demo identity): starts from
 * Aura and re-anchors the semantic light/dark scheme to the app's own CSS
 * custom properties (src/styles.css), so PrimeNG components and the
 * plain-CSS shell share one token source. The custom properties flip under
 * `prefers-color-scheme`, matching `darkModeSelector: 'system'` in
 * app.config.ts — both schemes map to the same var() bridge.
 */
export const appPreset = definePreset(Aura, {
  semantic: {
    colorScheme: {
      light: {
        text: {
          color: 'var(--app-text-primary)',
          hoverColor: 'var(--app-text-primary)',
          mutedColor: 'var(--app-text-muted)',
          hoverMutedColor: 'var(--app-text-primary)',
        },
        highlight: {
          background: 'var(--app-focus-bg)',
          focusBackground: 'var(--app-focus-bg-strong)',
          color: 'var(--app-focus-text)',
          focusColor: 'var(--app-focus-text-strong)',
        },
      },
      dark: {
        text: {
          color: 'var(--app-text-primary)',
          hoverColor: 'var(--app-text-primary)',
          mutedColor: 'var(--app-text-muted)',
          hoverMutedColor: 'var(--app-text-primary)',
        },
        highlight: {
          background: 'var(--app-focus-bg)',
          focusBackground: 'var(--app-focus-bg-strong)',
          color: 'var(--app-focus-text)',
          focusColor: 'var(--app-focus-text-strong)',
        },
      },
    },
  },
});
