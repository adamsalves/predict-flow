import { describe, expect, it } from 'vitest';

import type { components } from '../../../types/api-schema';
import { filterByOrigin, mergePages, originCounts, comparableEntries } from './timeline.helpers';
import { entryFromDetail, entryFromListing, TimelineEntryView } from './timeline.types';

type CustomerTimelineEntry = components['schemas']['CustomerTimelineEntry'];
type PredictionSummary = components['schemas']['PredictionSummary'];

const OUTCOME = {
  actual_churn: null,
  outcome_origin: null,
  outcome_recorded_by: null,
  outcome_observed_at: null,
  outcome_recorded_at: null,
  outcome_updated_at: null,
  censored_at: null,
  outcome_version: 1,
};

function detailEntry(overrides: Partial<CustomerTimelineEntry> = {}): CustomerTimelineEntry {
  return {
    prediction_id: '00000000-0000-0000-0000-000000000001',
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'prospective',
    score_at: '2026-12-01T09:30:00.000000Z',
    churn_probability: 0.712,
    decision_threshold: 0.34,
    risk_band: 'high',
    is_current: true,
    outcome: OUTCOME,
    factors: {
      schema_version: '1',
      method: 'linear',
      unit: 'log_odds',
      model_version: 'v1',
      base_value: -1,
      output_value: 0.5,
      top_k: 1,
      factors: [{ feature: 'tenure', value: 12, contribution: 1 }],
      interpretation_note: 'note',
    },
    outcome_window_start: '2026-12-01T09:30:00.000000Z',
    outcome_window_end: '2027-03-01T09:30:00.000000Z',
    ...overrides,
  };
}

function listingItem(overrides: Partial<PredictionSummary> = {}): PredictionSummary {
  return {
    prediction_id: '00000000-0000-0000-0000-000000000002',
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'prospective',
    score_at: '2026-11-01T09:30:00.000000Z',
    churn_probability: 0.286,
    decision_threshold: 0.34,
    risk_band: 'low',
    is_current: false,
    outcome: OUTCOME,
    ...overrides,
  };
}

describe('entryFromDetail / entryFromListing (issue #25 C2)', () => {
  it('keeps the epoch factors and window from the detail payload', () => {
    const view = entryFromDetail(detailEntry());
    expect(view.source).toBe('detail');
    expect(view.factors?.method).toBe('linear');
    expect(view.outcome_window_start).not.toBeNull();
    expect(view.decision_threshold).toBe(0.34);
  });

  it('normalizes a missing threshold to null', () => {
    const view = entryFromDetail(detailEntry({ decision_threshold: null }));
    expect(view.decision_threshold).toBeNull();
  });

  it('renders listing epochs without factors or window (honest gap)', () => {
    const view = entryFromListing(listingItem());
    expect(view.source).toBe('listing');
    expect(view.factors).toBeNull();
    expect(view.outcome_window_start).toBeNull();
    expect(view.outcome_window_end).toBeNull();
    expect(view.decision_threshold).toBe(0.34);
    expect(view.churn_probability).toBe(0.286);
  });
});

describe('mergeTimeline (via mergePages)', () => {
  const older = detailEntry({ prediction_id: 'aaaaaaaa-0000-0000-0000-000000000003', score_at: '2026-09-02T09:30:00Z' });
  const newest = detailEntry({ prediction_id: 'bbbbbbbb-0000-0000-0000-000000000001' });
  const listing = listingItem({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-11-01T09:30:00Z' });

  it('orders the merged epochs score_at desc and dedupes by id', () => {
    const merged = mergePages([newest, older], [listing, listing]);
    expect(merged.map((entry) => entry.prediction_id.slice(0, 8))).toEqual([
      'bbbbbbbb',
      '00000000',
      'aaaaaaaa',
    ]);
    expect(merged).toHaveLength(3);
  });

  it('dedupes across the sets too: an epoch the detail already carries does not come back twice', () => {
    // The cross-set variant of M-tl-merge-dedupe (a seen-set seeded only
    // from `added`) duplicates the shared id here: one detail entry plus
    // one listing item of the SAME epoch must merge into ONE.
    const shared = 'aaaaaaaa-0000-0000-0000-000000000003';
    const merged = mergePages([older], [listingItem({ prediction_id: shared, score_at: older.score_at })]);
    expect(merged).toHaveLength(1);
    expect(merged[0].prediction_id).toBe(shared);
  });

  it('keeps the id tie-break asc for identical timestamps', () => {
    const a = detailEntry({ prediction_id: '11111111-1111-1111-1111-111111111111', score_at: '2026-10-01T00:00:00Z' });
    const b = detailEntry({ prediction_id: '22222222-2222-2222-2222-222222222222', score_at: '2026-10-01T00:00:00Z' });
    const merged = mergePages([b], [listingItem({ prediction_id: a.prediction_id, score_at: a.score_at })]);
    expect(merged.map((entry) => entry.prediction_id.slice(0, 2))).toEqual(['11', '22']);
    // The other argument order of the same tie: the smaller id sorts first.
    const swapped = mergePages([a], [listingItem({ prediction_id: b.prediction_id, score_at: b.score_at })]);
    expect(swapped.map((entry) => entry.prediction_id.slice(0, 2))).toEqual(['11', '22']);
  });

  it('normalizes a missing listing threshold to null', () => {
    const view = entryFromListing(listingItem({ decision_threshold: null }));
    expect(view.decision_threshold).toBeNull();
  });
});

describe('originCounts + filterByOrigin', () => {
  const views: TimelineEntryView[] = [
    entryFromDetail(detailEntry({ data_origin: 'prospective' })),
    entryFromDetail(detailEntry({ data_origin: 'historical_test' })),
    entryFromListing(listingItem({ data_origin: 'historical_test' })),
  ];

  it('counts every contract origin, including the zero ones', () => {
    const counts = originCounts(views);
    expect(counts).toEqual({
      demo_backfill: 0,
      demo_import: 0,
      historical_test: 2,
      prospective: 1,
    });
  });

  it('filters one origin and keeps all with the "all" filter', () => {
    expect(filterByOrigin(views, 'historical_test')).toHaveLength(2);
    expect(filterByOrigin(views, 'prospective')).toHaveLength(1);
    expect(filterByOrigin(views, 'all')).toHaveLength(3);
    expect(filterByOrigin(views, 'demo_import')).toHaveLength(0);
  });
});

describe('comparableEntries', () => {
  it('keeps only the epochs whose factors the contract serves', () => {
    const views: TimelineEntryView[] = [
      entryFromDetail(detailEntry()),
      entryFromListing(listingItem()),
    ];
    expect(comparableEntries(views)).toHaveLength(1);
    expect(comparableEntries(views)[0].source).toBe('detail');
  });
});
