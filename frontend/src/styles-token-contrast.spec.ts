import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

/**
 * Contrast guard of the semantic token layer (A3 review finding): the muted
 * text token is asserted against EVERY surface it renders on, in both
 * color schemes. Unit tests cannot read computed styles (the global
 * stylesheet is not applied in the TestBed), so the token value is parsed
 * straight from styles.css and the WCAG 2.x ratio is computed here —
 * reverting the token fails this spec on the subtle pair.
 */

type Rgb = [number, number, number];

function channels(hex: string): Rgb {
  const digits = hex.replace('#', '');
  return [0, 1, 2].map((index) => parseInt(digits.slice(index * 2, index * 2 + 2), 16) / 255) as Rgb;
}

function luminance(hex: string): number {
  const [r, g, b] = channels(hex).map((channel) =>
    channel <= 0.03928 ? channel / 12.92 : Math.pow((channel + 0.055) / 1.055, 2.4),
  );
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG 2.x contrast ratio, rounded the way the gate reads it. */
function contrast(foreground: string, background: string): number {
  const lighter = Math.max(luminance(foreground), luminance(background));
  const darker = Math.min(luminance(foreground), luminance(background));
  return (lighter + 0.05) / (darker + 0.05);
}

/** The value of one custom property inside one scheme block of styles.css. */
function tokenValue(css: string, block: ':root' | 'prefers-color-scheme', name: string): string {
  const blocks = block === ':root' ? /:root\s*\{([\s\S]*?)\}/g : /prefers-color-scheme: dark\)\s*\{\s*:root\s*\{([\s\S]*?)\}/g;
  for (const match of css.matchAll(blocks)) {
    const line = match[1]
      .split('\n')
      .find((candidate) => candidate.trim().startsWith(`--${name}:`));
    if (line !== undefined) {
      return line.replace(`--${name}:`, '').trim().replace(/;$/, '');
    }
  }
  throw new Error(`token --${name} not found in the ${block} block`);
}

describe('styles.css semantic tokens (WCAG 2.2 AA contrast, A3)', () => {
  // The unit-test builder runs from frontend/ (the workspace root); the
  // virtual spec URL it serves is not a file URL, so the stylesheet is
  // resolved from the process working directory.
  const css = readFileSync(join(process.cwd(), 'src', 'styles.css'), 'utf8');

  it('keeps the light muted text readable on every surface it renders on', () => {
    const muted = tokenValue(css, ':root', 'app-text-muted');
    // Muted text renders on card (badges, meta), ground (page frame) and
    // subtle (slate badge background, section-count pill). The subtle pair
    // is the binding one: #64748b scored 4.34:1 there (AA needs 4.5).
    expect(contrast(muted, tokenValue(css, ':root', 'app-surface-card'))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(muted, tokenValue(css, ':root', 'app-surface-ground'))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(muted, tokenValue(css, ':root', 'app-surface-subtle'))).toBeGreaterThanOrEqual(4.5);
  });

  it('keeps the dark muted text readable on every dark surface', () => {
    const muted = tokenValue(css, 'prefers-color-scheme', 'app-text-muted');
    expect(contrast(muted, tokenValue(css, 'prefers-color-scheme', 'app-surface-card'))).toBeGreaterThanOrEqual(4.5);
    expect(contrast(muted, tokenValue(css, 'prefers-color-scheme', 'app-surface-subtle'))).toBeGreaterThanOrEqual(4.5);
  });
});
