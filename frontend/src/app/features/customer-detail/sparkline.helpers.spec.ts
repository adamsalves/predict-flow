import { describe, expect, it } from 'vitest';

import type { components } from '../../../types/api-schema';
import { sparklineLayout } from './sparkline.helpers';
import { entryFromListing, TimelineEntryView } from './timeline.types';

type PredictionSummary = components['schemas']['PredictionSummary'];

/**
 * The dd/mm/yyyy the HOST timezone renders for an ISO instant (A9 review
 * finding): the formatters run in the host TZ, so a hardcoded calendar
 * date only holds for UTC hosts — a UTC-11 host renders the 09:30Z
 * instant of 01/12 on 30/11. The Date's own local fields are the ground
 * truth the rendered string must match, whatever the host offset.
 */
function ptDateOf(iso: string): string {
  const date = new Date(iso);
  const day = String(date.getDate()).padStart(2, '0');
  const month = String(date.getMonth() + 1).padStart(2, '0');
  return `${day}/${month}/${date.getFullYear()}`;
}

function item(overrides: Partial<PredictionSummary> = {}): TimelineEntryView {
  return entryFromListing({
    prediction_id: '00000000-0000-0000-0000-000000000001',
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'prospective',
    score_at: '2026-12-01T09:30:00.000000Z',
    churn_probability: 0.5,
    decision_threshold: 0.34,
    risk_band: 'high',
    is_current: true,
    outcome: {
      actual_churn: null,
      outcome_origin: null,
      outcome_recorded_by: null,
      outcome_observed_at: null,
      outcome_recorded_at: null,
      outcome_updated_at: null,
      censored_at: null,
      outcome_version: 1,
    },
    ...overrides,
  });
}

describe('sparklineLayout (issue #25)', () => {
  it('needs at least two epochs', () => {
    expect(sparklineLayout([item()], 0.34)).toEqual({
      path: '',
      points: [],
      thresholdY: null,
      startLabel: '',
      endLabel: '',
    });
  });

  it('orders time ascending and positions every epoch on the scale', () => {
    const layout = sparklineLayout(
      [item({ churn_probability: 0.2 }), item({ churn_probability: 0.8, score_at: '2026-12-10T09:30:00Z' })],
      0.34,
    );
    // Path starts on the older epoch and ends on the newer one.
    expect(layout.path.startsWith('M')).toBe(true);
    expect(layout.path.split(' ')).toHaveLength(2);
    const [first, second] = layout.points;
    expect(first.prediction_id).toBe('00000000-0000-0000-0000-000000000001');
    expect(second.cx).toBeGreaterThan(first.cx);
    // Probability 0.2 sits BELOW 0.8 on screen (y grows downwards).
    expect(first.cy).toBeGreaterThan(second.cy);
    expect(second.cy).toBeGreaterThan(0);
    expect(first.title).toContain(ptDateOf('2026-12-01T09:30:00.000000Z'));
    expect(first.title).toContain('20,0%');
    expect(second.title).toContain('80,0%');
    expect(layout.startLabel).toBe(ptDateOf('2026-12-01T09:30:00.000000Z'));
    expect(layout.endLabel).toBe(ptDateOf('2026-12-10T09:30:00Z'));
  });

  it('maps the threshold line and tolerates a null threshold', () => {
    const withThreshold = sparklineLayout(
      [
        item({ churn_probability: 0 }),
        item({ churn_probability: 1, score_at: '2026-12-10T09:30:00Z' }),
      ],
      0.34,
    );
    expect(withThreshold.thresholdY).not.toBeNull();
    // Threshold at 34% of the [padY, height-padY] band.
    expect(withThreshold.thresholdY).toBeCloseTo(64 - 14 - 0.34 * (64 - 28));
    const withoutThreshold = sparklineLayout(
      [
        item({ churn_probability: 0, decision_threshold: null }),
        item({ churn_probability: 1, score_at: '2026-12-10T09:30:00Z', decision_threshold: null }),
      ],
      null,
    );
    expect(withoutThreshold.thresholdY).toBeNull();
  });

  it('keeps a degenerate single-instant span finite', () => {
    const layout = sparklineLayout(
      [
        item({ churn_probability: 0.2 }),
        item({ churn_probability: 0.8, score_at: '2026-12-01T09:30:00.000000Z' }),
      ],
      0.34,
    );
    for (const point of layout.points) {
      expect(Number.isFinite(point.cx)).toBe(true);
      expect(Number.isFinite(point.cy)).toBe(true);
    }
  });
});
