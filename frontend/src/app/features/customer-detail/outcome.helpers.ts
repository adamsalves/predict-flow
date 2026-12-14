import type { components } from '../../../types/api-schema';

import { formatDate } from './format';
import { BadgeTone } from './labels';

type OutcomeState = components['schemas']['OutcomeState'];

/** The rendered outcome chip of one prediction. */
export interface OutcomeChip {
  label: string;
  tone: BadgeTone;
}

/**
 * Outcome chip of one prediction (issue #25 honesty): the text mirrors the
 * payload — an observed churn/not-churn with version + recorder, an open
 * window when nothing was observed yet, or the censored window (window
 * closed without an observed outcome — backend semantics, services/actions).
 * Nothing is inferred beyond the payload's own fields.
 */
export function outcomeChip(outcome: OutcomeState, windowEnd: string | null): OutcomeChip {
  if (outcome.actual_churn === true) {
    return {
      label: `outcome: churn (v${outcome.outcome_version} · ${outcome.outcome_recorded_by ?? '—'})`,
      tone: 'danger',
    };
  }
  if (outcome.actual_churn === false) {
    return {
      label: `outcome: não-churn (v${outcome.outcome_version} · ${outcome.outcome_recorded_by ?? '—'})`,
      tone: 'success',
    };
  }
  if (outcome.censored_at !== null) {
    return {
      label: `sem outcome · janela fechada em ${formatDate(outcome.censored_at)} (censurada)`,
      tone: 'slate',
    };
  }
  if (windowEnd !== null) {
    return { label: `sem outcome · janela aberta até ${formatDate(windowEnd)}`, tone: 'warning' };
  }
  return { label: 'sem outcome', tone: 'slate' };
}
