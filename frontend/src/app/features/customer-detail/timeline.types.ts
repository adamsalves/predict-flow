import type { components } from '../../../types/api-schema';

type CustomerTimelineEntry = components['schemas']['CustomerTimelineEntry'];
type PredictionSummary = components['schemas']['PredictionSummary'];
type OutcomeState = components['schemas']['OutcomeState'];
type DataOrigin = components['schemas']['DataOrigin'];
type LocalExplanation = components['schemas']['LocalExplanation'];

/**
 * One rendered timeline epoch (issue #25, C2): the detail entries carry the
 * epoch's factors and outcome window; the paginated listing behind the
 * "load more" carries neither — the view models that honesty with
 * `factors: null` and null windows instead of mixing features across epochs.
 */
export interface TimelineEntryView {
  prediction_id: string;
  model_version: string;
  data_origin: DataOrigin;
  score_at: string;
  churn_probability: number;
  decision_threshold: number | null;
  risk_band: string | null;
  is_current: boolean;
  outcome: OutcomeState;
  factors: LocalExplanation | null;
  outcome_window_start: string | null;
  outcome_window_end: string | null;
  /** Where the view came from: the detail payload or the paginated listing. */
  source: 'detail' | 'listing';
}

/** Adapts a detail timeline entry (factors + window included). */
export function entryFromDetail(entry: CustomerTimelineEntry): TimelineEntryView {
  return {
    ...entry,
    decision_threshold: entry.decision_threshold ?? null,
    source: 'detail',
  };
}

/**
 * Adapts one listing item (GET /predictions, issue #10): the contract
 * carries the summary only, so the epoch renders without factors and
 * without the outcome window.
 */
export function entryFromListing(item: PredictionSummary): TimelineEntryView {
  return {
    prediction_id: item.prediction_id,
    model_version: item.model_version,
    data_origin: item.data_origin,
    score_at: item.score_at,
    churn_probability: item.churn_probability,
    decision_threshold: item.decision_threshold ?? null,
    risk_band: item.risk_band,
    is_current: item.is_current,
    outcome: item.outcome,
    factors: null,
    outcome_window_start: null,
    outcome_window_end: null,
    source: 'listing',
  };
}
