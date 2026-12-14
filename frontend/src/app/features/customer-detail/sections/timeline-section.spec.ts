import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';

import type { components } from '../../../../types/api-schema';
import { REDUCED_MOTION } from '../ui/count-up';
import { TimelineSection } from './timeline-section';

type CustomerTimelineEntry = components['schemas']['CustomerTimelineEntry'];

function factors(): components['schemas']['LocalExplanation'] {
  return {
    schema_version: '1',
    method: 'linear',
    unit: 'log_odds',
    model_version: 'v1',
    base_value: -0.32,
    output_value: 0.5,
    top_k: 1,
    interpretation_note: 'note',
    factors: [{ feature: 'tenure', value: 12, contribution: 1.2 }],
  };
}

function entry(overrides: Partial<CustomerTimelineEntry> = {}): CustomerTimelineEntry {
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
    outcome_window_start: '2026-12-01T09:30:00.000000Z',
    outcome_window_end: '2027-03-01T09:30:00.000000Z',
    ...overrides,
  };
}

function setup(
  entries: CustomerTimelineEntry[],
  total = entries.length,
  providers: object[] = [],
): {
  el: HTMLElement;
  fixture: ComponentFixture<TimelineSection>;
  controller: HttpTestingController;
} {
  TestBed.configureTestingModule({
    imports: [TimelineSection],
    providers: [provideHttpClient(), provideHttpClientTesting(), ...providers],
  });
  const fixture = TestBed.createComponent(TimelineSection);
  fixture.componentRef.setInput('detailEntries', entries);
  fixture.componentRef.setInput('timelineTotal', total);
  fixture.componentRef.setInput('customerIdExt', '0003-MKNFE');
  fixture.detectChanges();
  return {
    el: fixture.nativeElement as HTMLElement,
    fixture,
    controller: TestBed.inject(HttpTestingController),
  };
}

/** A listing page body with N summary items (loader for the specs). */
function listingPage(count: number): {
  items: unknown[];
  total: number;
  limit: number;
  offset: number;
} {
  return {
    items: Array.from({ length: count }, (_, index) => ({
      prediction_id: `00000000-0000-0000-0000-1${String(index).padStart(11, '0')}`,
      customer_id_ext: '0003-MKNFE',
      model_version: 'v1',
      data_origin: 'historical_test',
      score_at: `2026-01-${String(index + 1).padStart(2, '0')}T09:30:00.000000Z`,
      churn_probability: 0.5,
      decision_threshold: 0.34,
      risk_band: 'low',
      is_current: false,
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
    })),
    total: count,
    limit: 10,
    offset: 0,
  };
}

describe('TimelineSection (issue #25)', () => {
  it('renders the entries with epoch state and per-epoch factors', () => {
    const { el } = setup([entry()]);
    expect(el.querySelector('.cd-tl-head')?.textContent).toContain('prospectivo (ao vivo)');
    expect(el.querySelector('.cd-tl-head')?.textContent).toContain('banda alta');
    expect(el.querySelector('.cd-tl-head')?.textContent).toContain('71,2%');
    expect(el.querySelector('.cd-tl-head')?.textContent).toContain('vigente');
    expect(el.querySelector('.cd-tl-head')?.textContent).toContain('sem outcome · janela aberta até');
    expect(el.querySelector('code.app-mono')?.textContent).toBe('00000000-0000-0000-0000-000000000001');
    const facts = el.querySelector('details.cd-tl-facts');
    expect(facts?.querySelector('summary')?.textContent).toContain('Fatores desta época (1)');
    expect(facts?.querySelector('summary')?.textContent).toContain('linear');
    expect(facts?.querySelector('app-factors-view')).not.toBeNull();
    expect(facts?.textContent).toContain('Tempo de casa');
  });

  it('drops the band badge when the epoch carries no band', () => {
    const { el } = setup([entry({ risk_band: null })]);
    expect(el.querySelector('.cd-tl-head')?.textContent).not.toContain('banda');
  });

  it('filters the visible entries by origin with honest counts', () => {
    const historical = entry({
      prediction_id: '00000000-0000-0000-0000-000000000002',
      data_origin: 'historical_test',
      score_at: '2026-09-02T09:30:00.000000Z',
      risk_band: 'low',
      is_current: false,
    });
    const { el, fixture } = setup([entry(), historical], 2);
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(2);
    const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-tl-toolbar .app-chip'));
    expect(chips[0]?.textContent?.trim()).toBe('todas (2)');
    expect(chips[1]?.textContent?.trim()).toBe('histórico (demo/backfill) (0)');
    expect(chips[2]?.textContent?.trim()).toBe('demo (importação) (0)');
    expect(chips[3]?.textContent?.trim()).toBe('histórico (demo/backfill) (1)');
    expect(chips[4]?.textContent?.trim()).toBe('prospectivo (ao vivo) (1)');
    const chip = chips.find((c) => c.textContent?.trim().startsWith('prospectivo'));
    if (!chip) {
      throw new Error('prospectivo chip not found');
    }
    // Mutant M-tl-chip-pressed: dropping aria-pressed fails this assert.
    expect(chips.map((candidate) => candidate.getAttribute('aria-pressed'))).toEqual([
      'true',
      'false',
      'false',
      'false',
      'false',
    ]);
    chip.click();
    fixture.detectChanges();
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(1);
    expect(chips.map((candidate) => candidate.getAttribute('aria-pressed'))).toEqual([
      'false',
      'false',
      'false',
      'false',
      'true',
    ]);
    const counter = el.querySelector('.app-sec-title .app-count')?.textContent ?? '';
    expect(counter).toContain('1 de 2 entradas');
    expect(counter).toContain('· filtro prospectivo (ao vivo)');
  });

  it('announces an empty filter result honestly', () => {
    const { el, fixture } = setup([entry()], 1);
    const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-tl-toolbar .app-chip'));
    chips.find((chip) => chip.textContent?.trim().startsWith('histórico'))?.click();
    fixture.detectChanges();
    expect(el.textContent).toContain('Nenhuma entrada nesta origem entre as carregadas até aqui.');
  });

  it('renders the listing-epoch honesty captions without factors', async () => {
    const { el, fixture, controller } = setup([entry()], 2);
    el.querySelector<HTMLButtonElement>('.cd-tl-more button[data-origin="historical_test"]')?.click();
    controller
      .expectOne(
        '/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=historical_test&limit=10&offset=0',
      )
      .flush(listingPage(1));
    await fixture.whenStable();
    const items = el.querySelectorAll('.cd-tl-item');
    expect(items).toHaveLength(2);
    expect(items[1].textContent).toContain('fatores e janela não incluídos nesta listagem paginada');
    const facts = items[1].querySelector('details.cd-tl-facts');
    expect(facts?.querySelector('summary')?.textContent).toContain('Fatores desta época (0)');
    expect(facts?.textContent).toContain('não entram no contrato da listagem paginada');
    expect(facts?.querySelector('app-factors-view')).toBeNull();
  });

  it('locates the epoch article and throws honestly on unknown ids', () => {
    const { fixture } = setup([entry()]);
    const component = fixture.componentInstance;
    const item = component.elementFor('00000000-0000-0000-0000-000000000001');
    expect(item.dataset['tlId']).toBe('00000000-0000-0000-0000-000000000001');
    expect(() => component.elementFor('missing')).toThrow('timeline epoch not rendered');
  });

  it('has no threshold line without entries', () => {
    TestBed.configureTestingModule({ imports: [TimelineSection] });
    const fixture = TestBed.createComponent(TimelineSection);
    fixture.componentRef.setInput('detailEntries', []);
    fixture.componentRef.setInput('timelineTotal', 0);
    fixture.detectChanges();
    expect(fixture.componentInstance['sparkThreshold']()).toBeNull();
  });

  it('expands the epoch and moves focus on a sparkline jump', async () => {
    const newer = '00000000-0000-0000-0000-000000000002';
    const { el, fixture } = setup([
      entry({ prediction_id: newer, score_at: '2026-12-10T09:30:00.000000Z' }),
      entry(),
    ]);
    // The merged list is score_at DESC: the first article is the newer epoch.
    const newerItem = fixture.componentInstance.elementFor(newer);
    expect(newerItem.dataset['tlId']).toBe(newer);
    const newerDetails = fixture.componentInstance.detailsFor(newer);
    expect(newerDetails.open).toBe(false);
    // The scroll is observable through a stub (jsdom may lack scrollIntoView).
    const scrolls: { block: string; behavior: string }[] = [];
    newerDetails.scrollIntoView = (options: ScrollIntoViewOptions) => {
      scrolls.push({ block: options.block ?? '', behavior: options.behavior ?? '' });
    };
    // The sparkline's second point is the newer epoch.
    const circles = Array.from(el.querySelectorAll<SVGCircleElement>('circle'));
    circles[1].dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await fixture.whenStable();
    expect(newerDetails.open).toBe(true);
    expect(scrolls).toEqual([{ block: 'center', behavior: 'smooth' }]);
    expect(document.activeElement?.tagName).toBe('SUMMARY');
    // A second jump re-opens the epoch the analyst closed manually.
    newerDetails.open = false;
    circles[1].dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await fixture.whenStable();
    expect(newerDetails.open).toBe(true);
  });

  it('skips the smooth scroll when reduced motion is on', async () => {
    const second = '00000000-0000-0000-0000-000000000002';
    const { el, fixture } = setup(
      [entry({ prediction_id: second, score_at: '2026-12-10T09:30:00.000000Z' }), entry()],
      2,
      [{ provide: REDUCED_MOTION, useValue: true }],
    );
    // First sparkline point = the older epoch (the only one this fixture stubs).
    const olderDetails = fixture.componentInstance.detailsFor('00000000-0000-0000-0000-000000000001');
    const scrolls: string[] = [];
    olderDetails.scrollIntoView = (options: ScrollIntoViewOptions) => {
      scrolls.push(options.behavior ?? '');
    };
    el.querySelector<SVGCircleElement>('circle')?.dispatchEvent(new MouseEvent('click'));
    await fixture.whenStable();
    expect(scrolls).toEqual(['auto']);
  });

  it('expands without scrolling when the platform has no scrollIntoView', async () => {
    const { el, fixture } = setup([entry(), entry({ score_at: '2026-11-01T09:30:00.000000Z' })]);
    // jsdom ships no scrollIntoView: the jump still expands and focuses.
    el.querySelector<SVGCircleElement>('circle')?.dispatchEvent(new MouseEvent('click'));
    await fixture.whenStable();
    const details = fixture.componentInstance.detailsFor('00000000-0000-0000-0000-000000000001');
    expect(details.open).toBe(true);
    expect(document.activeElement?.tagName).toBe('SUMMARY');
  });

  it('lifts the origin filter to reveal a sparkline epoch it hides', async () => {
    const hidden = entry(); // prospective — the filter will hide it
    const shown = entry({
      prediction_id: '00000000-0000-0000-0000-000000000002',
      data_origin: 'historical_test',
      score_at: '2026-12-10T09:30:00.000000Z',
      risk_band: 'low',
      is_current: false,
    });
    const { el, fixture } = setup([hidden, shown], 2);
    // The demo/backfill label is shared by two origins: the chip with the
    // count (1) is historical_test.
    const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-tl-toolbar .app-chip'));
    chips[3]?.click();
    fixture.detectChanges();
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(1);
    // The sparkline still plots both epochs (the loaded list is unfiltered):
    // the first circle is the hidden prospective epoch.
    const circles = Array.from(el.querySelectorAll<SVGCircleElement>('circle'));
    expect(circles).toHaveLength(2);
    circles[0].dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await fixture.whenStable();
    fixture.detectChanges();
    // The filter was lifted back to "all" (the toolbar shows it) and the
    // hidden epoch is revealed, expanded and focused.
    expect(chips[0]?.classList.contains('on')).toBe(true);
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(2);
    const hiddenDetails = fixture.componentInstance.detailsFor(hidden.prediction_id);
    expect(hiddenDetails.open).toBe(true);
    expect(document.activeElement?.tagName).toBe('SUMMARY');
    // The sr-only status announces the filter lift honestly.
    expect(el.querySelector('.app-sr-only')?.textContent).toContain('Filtro de origem removido');
  });

  it('selects two factor epochs for comparison and opens the diff dialog', async () => {
    const { el, fixture } = setup([
      entry({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-12-10T09:30:00.000000Z' }),
      entry({ prediction_id: '00000000-0000-0000-0000-000000000003', score_at: '2026-09-02T09:30:00.000000Z' }),
      entry(),
    ]);
    const boxes = Array.from(el.querySelectorAll<HTMLInputElement>('.cd-cmp-check input'));
    expect(boxes).toHaveLength(3);
    boxes[0].click();
    await fixture.whenStable();
    expect(el.querySelector('.cd-tl-compare button')?.textContent).toContain('1/2');
    boxes[1].click();
    await fixture.whenStable();
    // A third selection is ignored while two are already selected: the box
    // snaps back unchecked through the [checked] binding.
    boxes[2].click();
    await fixture.whenStable();
    expect(el.querySelector('.cd-tl-compare button')?.textContent).toContain('2/2');
    expect(boxes[2].checked).toBe(false);
    const compareButton = el.querySelector<HTMLButtonElement>('.cd-tl-compare button');
    expect(compareButton?.disabled).toBe(false);
    compareButton?.click();
    await fixture.whenStable();
    expect(el.querySelector('app-compare-dialog')).not.toBeNull();
    expect(el.querySelector('app-compare-dialog')?.textContent).toContain('MESMO método/unidade');
  });

  it('hides the comparison checkbox for factor-less listing epochs', async () => {
    const { el, fixture, controller } = setup([entry()], 2);
    el.querySelector<HTMLButtonElement>('.cd-tl-more button[data-origin="historical_test"]')?.click();
    controller
      .expectOne(
        '/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=historical_test&limit=10&offset=0',
      )
      .flush(listingPage(1));
    await fixture.whenStable();
    expect(el.querySelectorAll('.cd-cmp-check input')).toHaveLength(1);
  });

  it('closes the dialog keeping the selection and resets on a new detail', async () => {
    const { el, fixture } = setup([
      entry({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-12-10T09:30:00.000000Z' }),
      entry(),
    ]);
    const boxes = Array.from(el.querySelectorAll<HTMLInputElement>('.cd-cmp-check input'));
    boxes[0].click();
    boxes[1].click();
    await fixture.whenStable();
    const compareButton = el.querySelector<HTMLButtonElement>('.cd-tl-compare button');
    if (!compareButton) {
      throw new Error('compare button missing');
    }
    // A real click leaves focus on the opener; the dialog hands it back.
    compareButton.focus();
    compareButton.click();
    await fixture.whenStable();
    expect(el.querySelector('app-compare-dialog')).not.toBeNull();
    // Escape closes without dropping the selection, and focus returns to
    // the opener (the dialog's focus trap restore, A8).
    el.querySelector('.cd-overlay')?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await fixture.whenStable();
    expect(el.querySelector('app-compare-dialog')).toBeNull();
    expect(document.activeElement).toBe(compareButton);
    expect(el.querySelector('.cd-tl-compare button')?.textContent).toContain('2/2');
    // A new detail load resets the selection and closes the dialog.
    fixture.componentRef.setInput('detailEntries', [entry()]);
    await fixture.whenStable();
    expect(el.querySelector('.cd-tl-compare button')?.textContent).toContain('0/2');
  });

  it('drops the open dialog when the pair shrinks below two epochs', async () => {
    const { el, fixture } = setup([
      entry({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-12-10T09:30:00.000000Z' }),
      entry(),
    ]);
    const boxes = Array.from(el.querySelectorAll<HTMLInputElement>('.cd-cmp-check input'));
    boxes[0].click();
    boxes[1].click();
    await fixture.whenStable();
    el.querySelector<HTMLButtonElement>('.cd-tl-compare button')?.click();
    await fixture.whenStable();
    expect(el.querySelector('app-compare-dialog')).not.toBeNull();
    // Unchecking one epoch closes the diff (the pair needs exactly two).
    boxes[1].click();
    await fixture.whenStable();
    expect(el.querySelector('app-compare-dialog')).toBeNull();
    expect(el.querySelector('.cd-tl-compare button')?.textContent).toContain('1/2');
  });

  it('loads the next page of one origin and keeps keyboard focus', async () => {
    const { el, fixture, controller } = setup([entry()], 11);
    const button = el.querySelector<HTMLButtonElement>('.cd-tl-more button[data-origin="historical_test"]');
    if (!button) {
      throw new Error('load-more button for historical_test missing');
    }
    button.focus();
    button.click();
    const req = controller.expectOne(
      '/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=historical_test&limit=10&offset=0',
    );
    req.flush({
      items: Array.from({ length: 10 }, (_, index) => ({
        prediction_id: `00000000-0000-0000-0000-1${String(index).padStart(11, '0')}`,
        customer_id_ext: '0003-MKNFE',
        model_version: 'v1',
        data_origin: 'historical_test',
        score_at: `2026-01-${String(index + 1).padStart(2, '0')}T09:30:00.000000Z`,
        churn_probability: 0.5,
        decision_threshold: 0.34,
        risk_band: 'low',
        is_current: false,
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
      })),
    });
    await fixture.whenStable();
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(11);
    expect(el.querySelector('.app-sr-only')?.textContent).toContain('10 entradas adicionais');
    // Focus stayed on the button (it never disables; re-entrant clicks are
    // ignored by the phase guard).
    expect(document.activeElement).toBe(button);
    controller.verify();
  });

  it('ignores re-entrant clicks while a page is loading', async () => {
    const { el, fixture, controller } = setup([entry()], 21);
    const button = el.querySelector<HTMLButtonElement>('.cd-tl-more button[data-origin="historical_test"]');
    if (!button) {
      throw new Error('load-more button missing');
    }
    button.click();
    button.click();
    controller.expectOne(
      '/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=historical_test&limit=10&offset=0',
    ).flush(listingPage(10));
    controller.verify();
    await fixture.whenStable();
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(11);
  });

  it('exhausts an origin when the served page is short', async () => {
    const { el, fixture, controller } = setup([entry()], 4);
    const button = el.querySelector<HTMLButtonElement>('.cd-tl-more button[data-origin="historical_test"]');
    if (!button) {
      throw new Error('load-more button missing');
    }
    button.click();
    controller
      .expectOne(
        '/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=historical_test&limit=10&offset=0',
      )
      .flush(listingPage(3));
    await fixture.whenStable();
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(4);
    expect(el.querySelector('.app-sr-only')?.textContent).toContain('3 entradas adicionais');
    // A short page exhausts the origin: its button leaves the row.
    const remaining = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-tl-more button'));
    expect(remaining.some((candidate) => candidate.dataset['origin'] === 'historical_test')).toBe(false);
    // The second request of one origin carries the loaded offset; an empty
    // page also exhausts.
    el.querySelector<HTMLButtonElement>('.cd-tl-more button[data-origin="prospective"]')?.click();
    controller
      .expectOne(
        '/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=prospective&limit=10&offset=1',
      )
      .flush(listingPage(0));
    await fixture.whenStable();
    // The remaining origins exhaust the same way: empty pages.
    for (const origin of ['demo_backfill', 'demo_import']) {
      el.querySelector<HTMLButtonElement>(`.cd-tl-more button[data-origin="${origin}"]`)?.click();
      controller
        .expectOne(
          `/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=${origin}&limit=10&offset=0`,
        )
        .flush(listingPage(0));
    }
    await fixture.whenStable();
    // Every origin is done: the row ends with the honest closing note.
    expect(el.querySelector('.cd-tl-more')).toBeNull();
    expect(el.textContent).toContain('Fim do histórico servido pela listagem — 4 entradas no total.');
    controller.verify();
  });

  it('announces the load-more failure and recovers on retry', async () => {
    const { el, fixture, controller } = setup([entry()], 21);
    const button = el.querySelector<HTMLButtonElement>('.cd-tl-more button[data-origin="historical_test"]');
    if (!button) {
      throw new Error('load-more button missing');
    }
    button.click();
    controller
      .expectOne(
        '/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=historical_test&limit=10&offset=0',
      )
      .error(new ProgressEvent('error'));
    await fixture.whenStable();
    expect(el.querySelector('.app-sr-only')?.textContent).toContain('Falha ao carregar mais');
    // The button survives (the origin is not exhausted) and a retry works.
    button.click();
    controller
      .expectOne(
        '/api/v1/predictions?customer_id_ext=0003-MKNFE&origin=historical_test&limit=10&offset=0',
      )
      .flush(listingPage(10));
    await fixture.whenStable();
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(11);
    controller.verify();
  });

  it('throws honestly when an epoch loses its expander or summary', () => {
    const { fixture, el } = setup([entry()]);
    const item = fixture.componentInstance.elementFor('00000000-0000-0000-0000-000000000001');
    const details = fixture.componentInstance.detailsFor('00000000-0000-0000-0000-000000000001');
    details.remove();
    expect(() => fixture.componentInstance.detailsFor('00000000-0000-0000-0000-000000000001')).toThrow(
      'timeline epoch without expander',
    );
    // The summary guard: rebuild a details without a summary.
    item.appendChild(document.createElement('details'));
    const rebuilt = fixture.componentInstance.detailsFor('00000000-0000-0000-0000-000000000001');
    expect(() => fixture.componentInstance['summaryOf'](rebuilt)).toThrow('without summary');
    expect(el.querySelectorAll('.cd-tl-item')).toHaveLength(1);
  });
});
