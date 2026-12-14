import type { components } from '../../../types/api-schema';

import { entryFromDetail, entryFromListing, TimelineEntryView } from './timeline.types';

type CustomerTimelineEntry = components['schemas']['CustomerTimelineEntry'];
type PredictionSummary = components['schemas']['PredictionSummary'];
type DataOrigin = components['schemas']['DataOrigin'];

/** All four contract origins — the chip and load-more rows are total over it. */
export const CONTRACT_ORIGINS: readonly components['schemas']['DataOrigin'][] = [
  'demo_backfill',
  'demo_import',
  'historical_test',
  'prospective',
];

/** Server pagination order (issue #10/D7): score_at DESC with the id tie-break. */
function byScoreDesc(a: TimelineEntryView, b: TimelineEntryView): number {
  const timeDelta = Date.parse(b.score_at) - Date.parse(a.score_at);
  if (timeDelta !== 0) {
    return timeDelta;
  }
  if (a.prediction_id < b.prediction_id) {
    return -1;
  }
  // Ids are unique after the dedupe, so the comparator never sees equals.
  return 1;
}

/**
 * Merges the loaded epochs: dedupes by prediction id and keeps the server
 * order (score_at DESC, id ASC) — the same order every page arrives in, so
 * "load more" pages append without reshuffling.
 */
export function mergeTimeline(
  current: TimelineEntryView[],
  added: TimelineEntryView[],
): TimelineEntryView[] {
  const seen = new Set(current.map((entry) => entry.prediction_id));
  const merged = [...current];
  for (const entry of added) {
    if (!seen.has(entry.prediction_id)) {
      seen.add(entry.prediction_id);
      merged.push(entry);
    }
  }
  return merged.sort(byScoreDesc);
}

/** Adapts and merges a detail page with one listing page of the same origin. */
export function mergePages(
  detailEntries: CustomerTimelineEntry[],
  listingItems: PredictionSummary[],
): TimelineEntryView[] {
  return mergeTimeline(
    detailEntries.map(entryFromDetail),
    listingItems.map(entryFromListing),
  );
}

/** Loaded count per origin, total over the contract origins. */
export function originCounts(entries: TimelineEntryView[]): Record<DataOrigin, number> {
  const counts = { demo_backfill: 0, demo_import: 0, historical_test: 0, prospective: 0 };
  for (const entry of entries) {
    counts[entry.data_origin] += 1;
  }
  return counts;
}

/** Origin filter of the timeline: one origin or everything loaded. */
export type OriginFilter = DataOrigin | 'all';

/** Applies the origin filter; 'all' keeps every loaded entry. */
export function filterByOrigin(
  entries: TimelineEntryView[],
  filter: OriginFilter,
): TimelineEntryView[] {
  if (filter === 'all') {
    return entries;
  }
  return entries.filter((entry) => entry.data_origin === filter);
}

/** Entries of one origin with their factors — the comparable epochs (C7). */
export function comparableEntries(entries: TimelineEntryView[]): TimelineEntryView[] {
  return entries.filter((entry) => entry.factors !== null);
}
