import { describe, expect, it } from 'vitest';

import type { components } from '../../../types/api-schema';
import { divergentBars, sortedBars, waterfallSegments } from './factors.helpers';

type LocalExplanation = components['schemas']['LocalExplanation'];

/** Coherent payload math: base(-1) + 2 + (-0.5) = output(0.5). */
function explanation(
  factors: LocalExplanation['factors'],
  overrides: Partial<Pick<LocalExplanation, 'base_value' | 'output_value'>> = {},
): LocalExplanation {
  return {
    schema_version: '1',
    method: 'linear',
    unit: 'log_odds',
    model_version: 'v1',
    base_value: -1,
    output_value: 0.5,
    top_k: 2,
    factors,
    interpretation_note: 'Contributions explain…',
    ...overrides,
  };
}

describe('divergentBars', () => {
  it('scales each bar against the largest absolute contribution', () => {
    const bars = divergentBars(
      explanation([
        { feature: 'tenure', value: 12, contribution: 2 },
        { feature: 'Contract', value: 'Month-to-month', contribution: -0.5 },
      ]),
    );
    expect(bars).toHaveLength(2);
    expect(bars[0].up).toBe(true);
    expect(bars[0].widthPct).toBeCloseTo(50);
    expect(bars[0].label).toBe('Tempo de casa');
    expect(bars[0].rawValue).toBe('12');
    expect(bars[1].up).toBe(false);
    expect(bars[1].widthPct).toBeCloseTo(12.5);
    expect(bars[1].label).toBe('Contrato');
    expect(bars[1].rawValue).toBe('Month-to-month');
  });

  it('keeps the payload order and renders unknown features raw', () => {
    const bars = divergentBars(explanation([{ feature: 'future_feature', value: null, contribution: 1 }]));
    expect(bars[0].label).toBe('future_feature');
    expect(bars[0].rawValue).toBe('—');
  });

  it('renders an empty factor list without NaN', () => {
    const bars = divergentBars(explanation([]));
    expect(bars).toEqual([]);
  });

  it('keeps an all-zero contribution scale finite (the max floor is load-bearing)', () => {
    // Mutant M-fac-max-floor: dropping the 0.001 floor turns max into 0 and
    // every width into NaN — the empty-list spec alone does NOT kill it.
    const bars = divergentBars(explanation([{ feature: 'tenure', value: 1, contribution: 0 }]));
    expect(bars[0].widthPct).toBe(0);
    expect(Number.isFinite(bars[0].widthPct)).toBe(true);
  });
});

describe('sortedBars', () => {
  const bars = divergentBars(
    explanation([
      { feature: 'a', value: 1, contribution: 0.5 },
      { feature: 'b', value: 1, contribution: -2 },
      { feature: 'c', value: 1, contribution: 1.5 },
    ]),
  );

  it('payload order returns the rows as received', () => {
    expect(sortedBars(bars, 'payload')).toEqual(bars);
  });

  it('magnitude order ranks by absolute contribution desc', () => {
    const sorted = sortedBars(bars, 'magnitude');
    expect(sorted.map((bar) => bar.feature)).toEqual(['b', 'c', 'a']);
  });

  it('magnitude keeps ties in payload order (stable sort)', () => {
    const tied = divergentBars(
      explanation([
        { feature: 'first', value: 1, contribution: 1 },
        { feature: 'second', value: 1, contribution: -1 },
      ]),
    );
    const sorted = sortedBars(tied, 'magnitude');
    expect(sorted.map((bar) => bar.feature)).toEqual(['first', 'second']);
  });
});

describe('waterfallSegments', () => {
  it('accumulates the payload math from base to output on one scale', () => {
    const layout = waterfallSegments(
      explanation([
        { feature: 'a', value: 1, contribution: 2 },
        { feature: 'b', value: 1, contribution: -0.5 },
      ]),
    );
    expect(layout.zeroPct).toBeCloseTo(50);
    const [base, first, second, final] = layout.segments;
    expect(base.kind).toBe('base');
    expect(base.up).toBeNull();
    expect(base.contribution).toBe(-1);
    expect(base.startPct).toBeCloseTo(0);
    expect(base.widthPct).toBeCloseTo(50);
    expect(first.kind).toBe('factor');
    expect(first.up).toBe(true);
    expect(first.startPct).toBeCloseTo(0);
    expect(first.widthPct).toBeCloseTo(100);
    expect(second.up).toBe(false);
    expect(second.startPct).toBeCloseTo(75);
    expect(second.widthPct).toBeCloseTo(25);
    expect(final.kind).toBe('final');
    expect(final.contribution).toBe(0.5);
    expect(final.startPct).toBeCloseTo(50);
    expect(final.widthPct).toBeCloseTo(25);
  });

  it('keeps the degenerate all-zero scale finite', () => {
    const layout = waterfallSegments(
      explanation([{ feature: 'a', value: 0, contribution: 0 }], { base_value: 0, output_value: 0 }),
    );
    expect(layout.segments).toHaveLength(3);
    expect(layout.zeroPct).toBe(0);
    for (const segment of layout.segments) {
      expect(Number.isFinite(segment.startPct)).toBe(true);
      expect(Number.isFinite(segment.widthPct)).toBe(true);
    }
  });

  it('labels unknown features raw and keeps the base row keyless', () => {
    const layout = waterfallSegments(explanation([{ feature: 'zz', value: 1, contribution: 1 }]));
    expect(layout.segments[1].label).toBe('zz');
    expect(layout.segments[0].feature).toBeNull();
    expect(layout.segments[1].feature).toBe('zz');
  });
});
