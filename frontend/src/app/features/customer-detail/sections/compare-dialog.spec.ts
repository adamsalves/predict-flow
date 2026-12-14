import { ComponentFixture, TestBed } from '@angular/core/testing';

import type { components } from '../../../../types/api-schema';
import { entryFromDetail, TimelineEntryView } from '../timeline.types';
import { CompareDialog } from './compare-dialog';

type CustomerTimelineEntry = components['schemas']['CustomerTimelineEntry'];

function factors(
  overrides: Partial<components['schemas']['LocalExplanation']> = {},
): components['schemas']['LocalExplanation'] {
  return {
    schema_version: '1',
    method: 'linear',
    unit: 'log_odds',
    model_version: 'v1',
    base_value: -0.32,
    output_value: 0.5,
    top_k: 2,
    interpretation_note: 'note',
    factors: [
      { feature: 'tenure', value: 12, contribution: 1.2 },
      { feature: 'Contract', value: 'Month-to-month', contribution: -0.4 },
    ],
    ...overrides,
  };
}

function entry(overrides: Partial<CustomerTimelineEntry> = {}): TimelineEntryView {
  return entryFromDetail({
    prediction_id: '00000000-0000-0000-0000-000000000001',
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'prospective',
    score_at: '2026-12-01T09:30:00.000000Z',
    churn_probability: 0.712,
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
    factors: factors(),
    outcome_window_start: null,
    outcome_window_end: null,
    ...overrides,
  });
}

function setup(epochA: TimelineEntryView, epochB: TimelineEntryView): {
  el: HTMLElement;
  fixture: ComponentFixture<CompareDialog>;
  /** LIVE counter object: a number return value would be a stale copy. */
  closes: { count: number };
} {
  TestBed.configureTestingModule({ imports: [CompareDialog] });
  const fixture = TestBed.createComponent(CompareDialog);
  fixture.componentRef.setInput('epochA', epochA);
  fixture.componentRef.setInput('epochB', epochB);
  const closes = { count: 0 };
  fixture.componentInstance.closed.subscribe(() => (closes.count += 1));
  fixture.detectChanges();
  return { el: fixture.nativeElement as HTMLElement, fixture, closes };
}

describe('CompareDialog (issue #25, ADR-0018)', () => {
  it('renders the diff table for comparable epochs', () => {
    const { el } = setup(
      entry(),
      entry({
        prediction_id: '00000000-0000-0000-0000-000000000002',
        score_at: '2026-09-02T09:30:00Z',
        factors: factors({ factors: [{ feature: 'tenure', value: 3, contribution: 0.9 }] }),
      }),
    );
    expect(el.querySelector('table')).not.toBeNull();
    const rows = el.querySelectorAll('tbody tr');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain('Tempo de casa');
    expect(rows[0].textContent).toContain('12');
    expect(rows[0].textContent).toContain('+1,20');
    // The Δ cell carries the tone class.
    expect(rows[0].querySelector('td.delta-down')).not.toBeNull();
    expect(el.textContent).toContain('MESMO método/unidade (ADR-0018)');
    expect(el.textContent).toContain('Preditivo ≠ causal');
  });

  it('answers mismatched method/unit with the honest message (no table)', () => {
    const { el } = setup(entry(), entry({ factors: factors({ method: 'tree_shap' }) }));
    expect(el.querySelector('table')).toBeNull();
    expect(el.querySelector('.cd-cmp-error')?.textContent).toContain('tree_shap·log_odds');
    expect(el.querySelector('.cd-cmp-error')?.textContent).toContain('ADR-0018');
  });

  it('answers a factor-less epoch with the honest message', () => {
    const base = entry();
    const factorless: TimelineEntryView = { ...base, factors: null };
    const { el } = setup(base, factorless);
    expect(el.querySelector('table')).toBeNull();
    expect(el.querySelector('.cd-cmp-error')?.textContent).toContain('não carrega fatores');
  });

  it('guards the null-first-epoch argument order the same way', () => {
    const base = entry();
    const factorless: TimelineEntryView = { ...base, factors: null };
    const { el } = setup(factorless, base);
    expect(el.querySelector('table')).toBeNull();
    expect(el.querySelector('.cd-cmp-error')?.textContent).toContain('não carrega fatores');
  });

  it('closes through the button and through Escape, focusing on open', () => {
    const { el, closes } = setup(
      entry(),
      entry({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-09-02T09:30:00Z' }),
    );
    const dialog = el.querySelector<HTMLElement>('.cd-dialog');
    expect(dialog?.getAttribute('role')).toBe('dialog');
    expect(dialog?.getAttribute('aria-modal')).toBe('true');
    expect(dialog?.getAttribute('tabindex')).not.toBeNull();
    const button = el.querySelector('button');
    if (!button) {
      throw new Error('no button');
    }
    button.click();
    expect(closes.count).toBe(1);
    // Focus moved into the dialog on open (keyboard entry point).
    expect(document.activeElement?.className).toContain('cd-dialog');
    const overlay = el.querySelector<HTMLElement>('.cd-overlay');
    overlay?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(closes.count).toBe(2);
  });
});
