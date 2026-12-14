import { TestBed } from '@angular/core/testing';

import type { components } from '../../../../types/api-schema';
import { ServicesSection } from './services-section';

type CustomerServiceSnapshot = components['schemas']['CustomerServiceSnapshot'];

/**
 * The dd/mm/yyyy the HOST timezone renders for an ISO instant (A9 review
 * finding): the formatters run in the host TZ, so a hardcoded calendar
 * date only holds for UTC hosts. The Date's own local fields are the
 * ground truth the rendered string must match, whatever the host offset.
 */
function ptDateOf(iso: string): string {
  const date = new Date(iso);
  const day = String(date.getDate()).padStart(2, '0');
  const month = String(date.getMonth() + 1).padStart(2, '0');
  return `${day}/${month}/${date.getFullYear()}`;
}

function snapshot(overrides: Partial<CustomerServiceSnapshot> = {}): CustomerServiceSnapshot {
  return {
    data_origin: 'demo_import',
    valid_from: '2026-12-08T15:43:55.320049Z',
    attributes: {
      gender: 'Female',
      tenure: 9,
      MonthlyCharges: 59.9,
      Contract: 'Month-to-month',
    },
    ...overrides,
  };
}

function setup(services: CustomerServiceSnapshot[]): {
  el: HTMLElement;
  fixture: ReturnType<TestBed['createComponent']>;
} {
  TestBed.configureTestingModule({ imports: [ServicesSection] });
  const fixture = TestBed.createComponent(ServicesSection);
  fixture.componentRef.setInput('services', services);
  fixture.detectChanges();
  return { el: fixture.nativeElement as HTMLElement, fixture };
}

function search(el: HTMLElement, term: string): void {
  const input = el.querySelector<HTMLInputElement>('#svc-search');
  if (!input) {
    throw new Error('search input missing');
  }
  input.value = term;
  input.dispatchEvent(new Event('input'));
}

describe('ServicesSection (issue #25)', () => {
  it('renders one card per snapshot with provenance, validity and counter', () => {
    const { el } = setup([snapshot()]);
    expect(el.querySelectorAll('.cd-svc-card')).toHaveLength(1);
    expect(el.querySelector('.cd-svc-card .app-sec-title')?.textContent).toContain('demo (importação)');
    expect(el.textContent).toContain('4 de 4 atributos');
    expect(el.textContent).toContain(
      `vigência: ${ptDateOf(snapshot().valid_from)} → atual (snapshot vigente)`,
    );
    const attrs = el.querySelectorAll('.cd-attr');
    expect(attrs).toHaveLength(4);
    expect(attrs[0].textContent).toContain('Gênero');
    expect(attrs[0].textContent).toContain('gender');
    expect(attrs[1].textContent).toContain('Tempo de casa');
    expect(attrs[2].textContent).toContain('59,9');
  });

  it('filters numeric attributes by chip and updates the counter', () => {
    const { el, fixture } = setup([snapshot()]);
    const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-svc-toolbar .app-chip'));
    // Mutant M-svc-chip-pressed: dropping aria-pressed fails this assert
    // (the filter state is programmatic, not just a visual class).
    expect(chips.map((chip) => chip.getAttribute('aria-pressed'))).toEqual(['true', 'false', 'false']);
    chips.find((chip) => chip.textContent?.trim() === 'numéricos')?.click();
    fixture.detectChanges();
    expect(chips.map((chip) => chip.getAttribute('aria-pressed'))).toEqual(['false', 'true', 'false']);
    const attrs = el.querySelectorAll('.cd-attr');
    expect(attrs).toHaveLength(2);
    expect(attrs[0].textContent).toContain('tenure');
    expect(attrs[1].textContent).toContain('MonthlyCharges');
    expect(el.querySelector('.cd-svc-card .app-sec-title')?.textContent).toContain('2 de 4 atributos');
    chips.find((chip) => chip.textContent?.trim() === 'categóricos')?.click();
    fixture.detectChanges();
    expect(el.querySelectorAll('.cd-attr')).toHaveLength(2);
    expect(el.textContent).toContain('gender');
    // Back to everything: the toolbar chip resets the kind filter.
    chips.find((chip) => chip.textContent?.trim() === 'todos')?.click();
    fixture.detectChanges();
    expect(el.querySelectorAll('.cd-attr')).toHaveLength(4);
  });

  it('searches by label, key or value and highlights the hits', () => {
    const { el, fixture } = setup([snapshot()]);
    search(el, 'fem');
    fixture.detectChanges();
    const attrs = el.querySelectorAll('.cd-attr');
    expect(attrs).toHaveLength(1);
    expect(attrs[0].textContent).toContain('Gênero');
    const mark = attrs[0].querySelector('mark');
    expect(mark?.textContent).toBe('Fem');
    expect(el.querySelector('.cd-svc-card .app-sec-title')?.textContent).toContain('1 de 4 atributos');
    // Searching the raw key works too.
    search(el, 'tenure');
    fixture.detectChanges();
    expect(el.querySelectorAll('.cd-attr')).toHaveLength(1);
    expect(el.querySelector('.cd-attr')?.textContent).toContain('Tempo de casa');
  });

  it('combines the kind filter with the search term', () => {
    const { el, fixture } = setup([snapshot()]);
    const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-svc-toolbar .app-chip'));
    chips.find((chip) => chip.textContent?.trim() === 'categóricos')?.click();
    fixture.detectChanges();
    search(el, 'month');
    fixture.detectChanges();
    // 'month' hits both the Contract value and its label? No: only the value.
    const attrs = el.querySelectorAll('.cd-attr');
    expect(attrs).toHaveLength(1);
    expect(attrs[0].textContent).toContain('Contrato');
    expect(attrs[0].querySelectorAll('mark')).toHaveLength(2);
  });

  it('announces an empty grid honestly when nothing matches', () => {
    const { el, fixture } = setup([snapshot()]);
    search(el, 'zzz');
    fixture.detectChanges();
    expect(el.querySelector('.cd-svc-card .app-sec-title')?.textContent).toContain('0 de 4 atributos');
    expect(el.textContent).toContain('Nenhum atributo corresponde à busca e ao filtro ativos.');
  });

  it('renders the empty state without a toolbar when there is no snapshot', () => {
    const { el } = setup([]);
    expect(el.querySelector('.cd-svc-toolbar')).toBeNull();
    expect(el.textContent).toContain('Nenhum snapshot de serviços');
    expect(el.textContent).toContain('sem importação de dados');
  });

  it('renders several snapshots with their own counters', () => {
    const { el } = setup([snapshot(), snapshot({ data_origin: 'historical_test' })]);
    expect(el.querySelectorAll('.cd-svc-card')).toHaveLength(2);
    const titles = el.querySelectorAll('.cd-svc-card .app-sec-title');
    expect(titles[1]?.textContent).toContain('histórico (demo/backfill)');
    expect(titles[1]?.textContent).toContain('4 de 4 atributos');
  });
});
