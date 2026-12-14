import { describe, expect, it } from 'vitest';

import type { components } from '../../../types/api-schema';
import { outcomeChip } from './outcome.helpers';

type OutcomeState = components['schemas']['OutcomeState'];

const WINDOW_END = '2027-02-28T12:44:10.095025Z';

/**
 * The dd/mm/yyyy the HOST timezone renders for an ISO instant (A9 review
 * finding): the formatters run in the host TZ, so a hardcoded calendar
 * date only holds for UTC hosts — a UTC-14 host renders this 12:44Z
 * instant on 27/02. The Date's own local fields are the ground truth the
 * rendered string must match, whatever the host offset.
 */
function ptDateOf(iso: string): string {
  const date = new Date(iso);
  const day = String(date.getDate()).padStart(2, '0');
  const month = String(date.getMonth() + 1).padStart(2, '0');
  return `${day}/${month}/${date.getFullYear()}`;
}

function outcome(actualChurn: boolean | null, overrides: Partial<OutcomeState> = {}): OutcomeState {
  return {
    actual_churn: actualChurn,
    outcome_origin: 'prospective',
    outcome_recorded_by: 'analyst-live',
    outcome_observed_at: null,
    outcome_recorded_at: '2026-11-30T12:44:40.446319Z',
    outcome_updated_at: null,
    censored_at: null,
    outcome_version: 1,
    ...overrides,
  };
}

describe('outcomeChip (issue #25 honesty)', () => {
  it('renders an observed churn with version and recorder', () => {
    const chip = outcomeChip(outcome(true), null);
    expect(chip).toEqual({
      label: 'outcome: churn (v1 · analyst-live)',
      tone: 'danger',
    });
  });

  it('renders an observed non-churn in green', () => {
    const chip = outcomeChip(outcome(false), '2027-02-28T12:44:10.095025Z');
    expect(chip).toEqual({
      label: 'outcome: não-churn (v1 · analyst-live)',
      tone: 'success',
    });
  });

  it('renders a missing recorder as the em dash', () => {
    const chip = outcomeChip(outcome(false, { outcome_recorded_by: null }), null);
    expect(chip.label).toBe('outcome: não-churn (v1 · —)');
    const churnChip = outcomeChip(outcome(true, { outcome_recorded_by: null }), null);
    expect(churnChip.label).toBe('outcome: churn (v1 · —)');
  });

  it('renders the open window when nothing was observed', () => {
    const chip = outcomeChip(outcome(null), WINDOW_END);
    expect(chip).toEqual({
      label: `sem outcome · janela aberta até ${ptDateOf(WINDOW_END)}`,
      tone: 'warning',
    });
  });

  it('renders the censored window when it closed without an outcome', () => {
    const chip = outcomeChip(outcome(null, { censored_at: WINDOW_END }), WINDOW_END);
    expect(chip).toEqual({
      label: `sem outcome · janela fechada em ${ptDateOf(WINDOW_END)} (censurada)`,
      tone: 'slate',
    });
  });

  it('renders the plain state when there is no window at all', () => {
    const chip = outcomeChip(outcome(null), null);
    expect(chip).toEqual({ label: 'sem outcome', tone: 'slate' });
  });
});
