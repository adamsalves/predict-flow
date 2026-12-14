import { TestBed } from '@angular/core/testing';

import type { components } from '../../../../types/api-schema';
import { FactorsView } from './factors-view';

type LocalExplanation = components['schemas']['LocalExplanation'];

/** Coherent payload: base(-0.32) + 1.21 - 0.39 ≈ output(0.50). */
function explanation(): LocalExplanation {
  return {
    schema_version: '1',
    method: 'linear',
    unit: 'log_odds',
    model_version: 'v1',
    base_value: -0.3216,
    output_value: 0.5,
    top_k: 2,
    interpretation_note: 'Contributions explain this model predictive output.',
    factors: [
      { feature: 'tenure', value: 12, contribution: 1.21 },
      { feature: 'PaperlessBilling', value: 'No', contribution: -0.39 },
    ],
  };
}

function setup(compact = false): { fixture: ReturnType<TestBed['createComponent']>; el: HTMLElement } {
  TestBed.configureTestingModule({ imports: [FactorsView] });
  const fixture = TestBed.createComponent(FactorsView);
  fixture.componentRef.setInput('explanation', explanation());
  fixture.componentRef.setInput('probability', 0.3714);
  fixture.componentRef.setInput('compact', compact);
  fixture.detectChanges();
  return { fixture, el: fixture.nativeElement as HTMLElement };
}

describe('FactorsView (divergent bars default view)', () => {
  it('renders the header with the explicit method and unit (ADR-0018)', () => {
    const { el } = setup();
    expect(el.querySelector('.cd-facts-head')?.textContent).toContain('método linear');
    expect(el.querySelector('.cd-facts-head')?.textContent).toContain('contribuições em log_odds');
    expect(el.querySelector('.cd-facts-head')?.textContent).toContain('top 2');
  });

  it('renders the bar rows with labels, raw values and signed contributions', () => {
    const { el } = setup();
    const rows = el.querySelectorAll('.cd-fac-row');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain('Tempo de casa');
    expect(rows[0].textContent).toContain('tenure');
    expect(rows[0].textContent).toContain('valor: 12');
    expect(rows[0].querySelector('.cd-fac-val')?.classList.contains('up')).toBe(true);
    expect(rows[0].querySelector('.cd-fac-val')?.textContent?.trim()).toBe('+1,21');
    expect(rows[1].querySelector('.cd-fac-val')?.classList.contains('down')).toBe(true);
    expect(rows[1].querySelector('i.down')).not.toBeNull();
    expect(rows[0].querySelector('i.up')).not.toBeNull();
  });

  it('annotates every row title with the exact contribution in the unit', () => {
    const { el } = setup();
    const row = el.querySelector('.cd-fac-row');
    expect(row?.getAttribute('title')).toContain('contribuição +1,21 em log_odds');
  });
});

describe('FactorsView (view + sort chips)', () => {
  it('switches to the waterfall and back to the bars', () => {
    const { fixture, el } = setup();
    const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-viewbar .app-chip'));
    // Mutant M-fac-chip-pressed: dropping aria-pressed fails this assert
    // (both chip groups expose their state programmatically).
    expect(chips[0]?.getAttribute('aria-pressed')).toBe('true');
    expect(chips[1]?.getAttribute('aria-pressed')).toBe('false');
    const cascadeChip = chips.find((chip) => chip.textContent?.includes('cascata'));
    cascadeChip?.click();
    fixture.detectChanges();
    expect(cascadeChip?.classList.contains('on')).toBe(true);
    expect(cascadeChip?.getAttribute('aria-pressed')).toBe('true');
    expect(chips[0]?.getAttribute('aria-pressed')).toBe('false');
    expect(el.querySelector('.cd-wf-track')).not.toBeNull();
    const texts = Array.from(el.querySelectorAll('.cd-fac-row')).map((row) => row.textContent ?? '');
    expect(texts[0]).toContain('Base do modelo');
    expect(texts.at(-1)).toContain('Saída');
    expect(el.querySelector('.cd-wf-foot')?.textContent).toContain('prob. final 37,1% (calibração)');
    const barsChip = chips.find((chip) => chip.textContent?.trim() === 'barras');
    barsChip?.click();
    fixture.detectChanges();
    expect(el.querySelector('.cd-fac-bar')).not.toBeNull();
    expect(el.querySelector('.cd-wf-track')).toBeNull();
  });

  it('orders the bars by contribution magnitude and back by payload', () => {
    const { fixture, el } = setup();
    const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-viewbar .app-chip'));
    const magnitudeChip = chips.find((chip) => chip.textContent?.includes('por contribuição'));
    magnitudeChip?.click();
    fixture.detectChanges();
    expect(magnitudeChip?.classList.contains('on')).toBe(true);
    let firstRow = el.querySelector('.cd-fac-row');
    expect(firstRow?.textContent).toContain('Tempo de casa');
    const payloadChip = chips.find((chip) => chip.textContent?.trim() === 'payload');
    payloadChip?.click();
    fixture.detectChanges();
    firstRow = el.querySelector('.cd-fac-row');
    expect(firstRow?.textContent).toContain('Tempo de casa');
    // The payload order keeps PaperlessBilling second (its |contribution| is smaller).
    const rows = el.querySelectorAll('.cd-fac-row');
    expect(rows[1].textContent).toContain('Fatura sem papel');
  });

  it('shows the non-causal note with the original payload note in details', () => {
    const { el } = setup();
    const note = el.querySelector('.app-note-box');
    expect(note?.textContent).toContain('Preditivo ≠ causal');
    const details = note?.querySelector('details');
    expect(details?.textContent).toContain('Contributions explain this model predictive output.');
  });
});

describe('FactorsView (compact timeline variant)', () => {
  it('renders rows only: no chips, no waterfall, honest caption', () => {
    const { el } = setup(true);
    expect(el.querySelector('.cd-viewbar')).toBeNull();
    expect(el.querySelector('.cd-fac-caption')?.textContent).toContain('preditivo ≠ causal');
    expect(el.querySelector('.cd-fac-caption')?.textContent).toContain('log_odds');
    const rows = el.querySelectorAll('.cd-fac-row');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).not.toContain('valor:');
  });

  it('keeps the payload interpretation note reachable in the compact variant', () => {
    // Mutant M-fac-compact-note: moving the note-box back inside the
    // non-compact branch hides the payload note inside every timeline
    // expander — the A10 review finding.
    const { el } = setup(true);
    const note = el.querySelector('.app-note-box');
    expect(note).not.toBeNull();
    expect(note?.textContent).toContain('Preditivo ≠ causal');
    expect(note?.querySelector('details')?.textContent).toContain(
      'Contributions explain this model predictive output.',
    );
  });
});
