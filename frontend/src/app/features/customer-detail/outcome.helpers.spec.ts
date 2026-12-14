import { describe, expect, it } from 'vitest';

import type { components } from '../../../types/api-schema';
import { outcomeChip } from './outcome.helpers';

type OutcomeState = components['schemas']['OutcomeState'];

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
    const chip = outcomeChip(outcome(null), '2027-02-28T12:44:10.095025Z');
    expect(chip).toEqual({
      label: 'sem outcome · janela aberta até 28/02/2027',
      tone: 'warning',
    });
  });

  it('renders the censored window when it closed without an outcome', () => {
    const chip = outcomeChip(
      outcome(null, { censored_at: '2027-02-28T12:44:10.095025Z' }),
      '2027-02-28T12:44:10.095025Z',
    );
    expect(chip).toEqual({
      label: 'sem outcome · janela fechada em 28/02/2027 (censurada)',
      tone: 'slate',
    });
  });

  it('renders the plain state when there is no window at all', () => {
    const chip = outcomeChip(outcome(null), null);
    expect(chip).toEqual({ label: 'sem outcome', tone: 'slate' });
  });
});
