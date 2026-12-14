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

  it('wraps Tab and Shift+Tab inside the dialog (focus trap)', () => {
    const { el } = setup(
      entry(),
      entry({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-09-02T09:30:00Z' }),
    );
    const overlay = el.querySelector<HTMLElement>('.cd-overlay');
    const dialog = el.querySelector<HTMLElement>('.cd-dialog');
    const button = el.querySelector<HTMLButtonElement>('button');
    if (!overlay || !dialog || !button) {
      throw new Error('dialog structure missing');
    }
    // Open state: focus is on the dialog container. Plain Tab falls through
    // to the browser (it would move INSIDE the dialog): no intervention.
    const plainFromDialog = new KeyboardEvent('keydown', { key: 'Tab', cancelable: true, bubbles: true });
    overlay.dispatchEvent(plainFromDialog);
    expect(plainFromDialog.defaultPrevented).toBe(false);
    // Shift+Tab from the container wraps to the LAST focusable (the close
    // button) — mutant M-cmp-tab-trap: removing the trapTab binding fails
    // on defaultPrevented and on the focus target.
    const shiftFromDialog = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, cancelable: true, bubbles: true });
    overlay.dispatchEvent(shiftFromDialog);
    expect(shiftFromDialog.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(button);
    // Tab from the close button wraps back to the FIRST focusable (itself:
    // the single focusable traps on both directions).
    const plainFromButton = new KeyboardEvent('keydown', { key: 'Tab', cancelable: true, bubbles: true });
    overlay.dispatchEvent(plainFromButton);
    expect(plainFromButton.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(button);
    const shiftFromButton = new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, cancelable: true, bubbles: true });
    overlay.dispatchEvent(shiftFromButton);
    expect(shiftFromButton.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(button);
  });

  it('restores focus to the opener when the dialog closes', () => {
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    try {
      opener.focus();
      const { fixture } = setup(
        entry(),
        entry({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-09-02T09:30:00Z' }),
      );
      // The trap took over from the opener.
      expect(document.activeElement?.className).toContain('cd-dialog');
      fixture.destroy();
      expect(document.activeElement).toBe(opener);
    } finally {
      opener.remove();
    }
  });

  it('opens with focus on the dialog even when nothing holds focus', () => {
    const original = Object.getOwnPropertyDescriptor(Document.prototype, 'activeElement');
    if (!original) {
      throw new Error('activeElement descriptor missing');
    }
    // A document with no focused element: the opener capture stays null
    // (nothing to restore on close) and the dialog still takes focus.
    Object.defineProperty(document, 'activeElement', { configurable: true, get: () => null });
    let el: HTMLElement | undefined;
    let fixture: ComponentFixture<CompareDialog> | undefined;
    try {
      const instance = setup(
        entry(),
        entry({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-09-02T09:30:00Z' }),
      );
      el = instance.el;
      fixture = instance.fixture;
    } finally {
      Object.defineProperty(Document.prototype, 'activeElement', original);
      delete (document as { activeElement?: unknown }).activeElement;
    }
    // The dialog took focus even though no opener existed.
    expect(document.activeElement?.className).toContain('cd-dialog');
    // Closing restores nothing (there is no opener) and does not throw.
    fixture?.destroy();
    expect(el).not.toBeNull();
  });
});
