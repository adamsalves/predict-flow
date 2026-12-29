import { Location } from '@angular/common';
import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { ActivatedRoute, convertToParamMap } from '@angular/router';
import { BehaviorSubject } from 'rxjs';

import type { components } from '../../../types/api-schema';
import { apiErrorInterceptor } from '../../core/api-error-interceptor';
import { REDUCED_MOTION } from './ui/count-up';
import { CustomerDetailPage } from './customer-detail-page';

type CustomerDetail = components['schemas']['CustomerDetail'];
type ParamMap = ReturnType<typeof convertToParamMap>;

const EXT = '0003-MKNFE';
const DETAIL_URL = '/api/v1/customers/0003-MKNFE?timeline_limit=10&actions_limit=10';

/** Minimal typed detail: profile + one prediction epoch + one action. */
function minimalDetail(): CustomerDetail {
  return {
    customer_id_ext: EXT,
    created_at: '2026-11-30T14:23:52.975495Z',
    services: [
      {
        data_origin: 'demo_import',
        valid_from: '2026-12-08T15:43:55.320049Z',
        attributes: { gender: 'Male', tenure: 9 },
      },
    ],
    current_predictions: [
      {
        prediction_id: '3709131b-0dbd-48b8-8a2b-6895a67ae559',
        customer_id_ext: EXT,
        model_version: 'v1',
        data_origin: 'historical_test',
        score_at: '2026-11-30T14:23:52.956662Z',
        churn_probability: 0.37142857142857144,
        decision_threshold: 0.34030478164843336,
        risk_band: 'high',
        is_current: true,
        outcome: {
          actual_churn: false,
          outcome_origin: 'historical_test',
          outcome_recorded_by: 'backfill-cli',
          outcome_observed_at: null,
          outcome_recorded_at: '2026-11-30T14:23:52.986626Z',
          outcome_updated_at: null,
          censored_at: null,
          outcome_version: 1,
        },
      },
    ],
    timeline: [
      {
        prediction_id: '3709131b-0dbd-48b8-8a2b-6895a67ae559',
        customer_id_ext: EXT,
        model_version: 'v1',
        data_origin: 'historical_test',
        score_at: '2026-11-30T14:23:52.956662Z',
        churn_probability: 0.37142857142857144,
        decision_threshold: 0.34030478164843336,
        risk_band: 'high',
        is_current: true,
        outcome: {
          actual_churn: false,
          outcome_origin: 'historical_test',
          outcome_recorded_by: 'backfill-cli',
          outcome_observed_at: null,
          outcome_recorded_at: '2026-11-30T14:23:52.986626Z',
          outcome_updated_at: null,
          censored_at: null,
          outcome_version: 1,
        },
        factors: {
          schema_version: '1',
          method: 'linear',
          unit: 'log_odds',
          model_version: 'v1',
          base_value: -0.32,
          output_value: 0.5,
          top_k: 1,
          interpretation_note: 'note',
          factors: [{ feature: 'tenure', value: 9, contribution: 1.21 }],
        },
        outcome_window_start: null,
        outcome_window_end: null,
      },
    ],
    timeline_total: 1,
    actions: [
      {
        id: 'ff1654c5-9e58-4e3f-9fab-442628c58a3f',
        prediction_id: '3709131b-0dbd-48b8-8a2b-6895a67ae559',
        customer_id: 'c0000000-0000-0000-0000-000000000001',
        action_type: 'email',
        status: 'done',
        decision: 'direct',
        decision_reason: null,
        suggestion_source: null,
        suggested_action_type: null,
        owner: 'live-validation',
        sla_due_at: null,
        eligibility: null,
        estimated_cost: null,
        notes: null,
        executed_at: '2026-12-07T15:07:06.138027Z',
        created_by: 'live-validation',
        updated_by: 'live-validation',
        version: 1,
        created_at: '2026-12-07T15:07:06.063303Z',
        updated_at: '2026-12-07T15:07:06.138198Z',
      },
    ],
  };
}

describe('CustomerDetailPage (issue #25)', () => {
  let paramMap: BehaviorSubject<ParamMap>;
  let fixture: ComponentFixture<CustomerDetailPage>;
  let controller: HttpTestingController;

  function create(extraProviders: object[] = []): void {
    TestBed.configureTestingModule({
      imports: [CustomerDetailPage],
      providers: [
        provideHttpClient(withInterceptors([apiErrorInterceptor])),
        provideHttpClientTesting(),
        { provide: ActivatedRoute, useValue: { paramMap } },
        ...extraProviders,
      ],
    });
    fixture = TestBed.createComponent(CustomerDetailPage);
    controller = TestBed.inject(HttpTestingController);
  }

  beforeEach(() => {
    paramMap = new BehaviorSubject(convertToParamMap({ customer_id_ext: EXT }));
  });

  it('shows the skeleton while the detail loads and then the 360 view', async () => {
    create();
    fixture.detectChanges();
    expect(fixture.nativeElement.querySelector('.cd-skeleton-card')).not.toBeNull();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    // Profile section (deep-linked identity in the h1).
    expect(el.querySelector('#sec-perfil h1')?.textContent).toBe(EXT);
    expect(el.querySelector('#sec-perfil')?.textContent).toContain('cliente desde');
    // The five sections render in the ratified order.
    const sectionIds = Array.from(el.querySelectorAll('[data-spy-section]')).map(
      (section) => section.id,
    );
    expect(sectionIds).toEqual(['sec-perfil', 'sec-servicos', 'sec-preds', 'sec-timeline', 'sec-acoes']);
    expect(el.querySelector('app-services-section')?.textContent).toContain('Gênero');
    expect(el.querySelector('app-current-predictions-section')).not.toBeNull();
    expect(el.querySelector('app-timeline-section')).not.toBeNull();
    expect(el.querySelector('app-actions-section')?.textContent).toContain('E-mail');
  });

  it('renders the honest error state with code, message and request_id', async () => {
    create();
    fixture.detectChanges();
    controller
      .expectOne(DETAIL_URL)
      .flush(
        {
          error: {
            code: 'customer_not_found',
            message: 'Cliente não encontrado.',
            request_id: 'req-77',
          },
        },
        { status: 404, statusText: 'Not Found' },
      );
    await fixture.whenStable();
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const alert = el.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain('customer_not_found');
    expect(alert?.textContent).toContain('Cliente não encontrado.');
    expect(alert?.textContent).toContain('req-77');
    // Retry re-issues the request and recovers to the ready state.
    alert?.querySelector('button')?.click();
    fixture.detectChanges();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    expect((fixture.nativeElement as HTMLElement).querySelector('#sec-perfil h1')?.textContent).toBe(EXT);
  });

  it('normalizes a non-envelope failure to the unknown code', async () => {
    create();
    fixture.detectChanges();
    controller.expectOne(DETAIL_URL).error(new ProgressEvent('error'));
    await fixture.whenStable();
    fixture.detectChanges();
    const alert = (fixture.nativeElement as HTMLElement).querySelector('[role="alert"]');
    expect(alert?.textContent).toContain('unknown');
    controller.verify();
  });

  it('refreshes the store after a successful outcome mutation (PR 2 loop)', async () => {
    create();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    // Abre o form de outcome no card da predição vigente.
    const button = Array.from(el.querySelectorAll<HTMLButtonElement>('button')).find(
      (candidate) => candidate.textContent?.trim() === 'Registrar outcome',
    );
    if (button === undefined) {
      throw new Error('outcome button missing');
    }
    button.click();
    fixture.detectChanges();
    const form = el.querySelector('.cd-outcome-form');
    if (form === null) {
      throw new Error('outcome form missing');
    }
    const polarity = form.querySelector<HTMLSelectElement>('#od-churn');
    const recordedBy = form.querySelector<HTMLInputElement>('#od-recorded-by');
    if (polarity === null || recordedBy === null) {
      throw new Error('outcome fields missing');
    }
    // [ngValue] booleana: escolhe a opção cujo id carrega 'true'.
    const churnOption = Array.from(polarity.options).find((option) => option.value.includes('true'));
    if (churnOption === undefined) {
      throw new Error('churn option missing');
    }
    polarity.value = churnOption.value;
    polarity.dispatchEvent(new Event('change'));
    recordedBy.value = 'analista';
    recordedBy.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    form.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    const patch = controller.expectOne(
      `/api/v1/predictions/3709131b-0dbd-48b8-8a2b-6895a67ae559/outcome`,
    );
    expect(patch.request.method).toBe('PATCH');
    patch.flush(minimalDetail().current_predictions[0]);
    await fixture.whenStable();
    fixture.detectChanges();
    // Mutante M-page-refresh: sem o (changed) → store.refresh() a listagem
    // fica com a versão velha (expected_version stale no próximo passo).
    const refreshReq = controller.expectOne(DETAIL_URL);
    expect(refreshReq.request.method).toBe('GET');
    refreshReq.flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    controller.verify();
  });

  it('refreshes the store after a successful action create through the dialog', async () => {
    create();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const button = Array.from(el.querySelectorAll<HTMLButtonElement>('button')).find(
      (candidate) => candidate.textContent?.trim() === 'Registrar ação',
    );
    if (button === undefined) {
      throw new Error('create button missing');
    }
    button.click();
    fixture.detectChanges();
    const dialog = el.querySelector('app-action-dialog');
    if (dialog === null) {
      throw new Error('dialog missing');
    }
    const predictionSelect = dialog.querySelector<HTMLSelectElement>('#ad-prediction');
    const decisionSelect = dialog.querySelector<HTMLSelectElement>('#ad-decision');
    const reason = dialog.querySelector<HTMLTextAreaElement>('#ad-reason');
    const createdBy = dialog.querySelector<HTMLInputElement>('#ad-created-by');
    if (predictionSelect === null || decisionSelect === null || reason === null || createdBy === null) {
      throw new Error('dialog fields missing');
    }
    predictionSelect.value = '3709131b-0dbd-48b8-8a2b-6895a67ae559';
    predictionSelect.dispatchEvent(new Event('change'));
    decisionSelect.value = 'rejected';
    decisionSelect.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    reason.value = 'sem fita para oferta';
    reason.dispatchEvent(new Event('input'));
    createdBy.value = 'analista';
    createdBy.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    dialog.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    const post = controller.expectOne('/api/v1/actions');
    expect(post.request.headers.get('Idempotency-Key')).not.toBeNull();
    post.flush(minimalDetail().actions[0]);
    await fixture.whenStable();
    fixture.detectChanges();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    controller.verify();
  });

  it('navigates sections with focus and hides the timeline chip without history', async () => {
    create();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const chips = Array.from(el.querySelectorAll<HTMLButtonElement>('.cd-secnav .app-chip'));
    expect(chips.map((chip) => chip.textContent?.trim())).toEqual([
      'Perfil',
      'Serviços',
      'Predições vigentes',
      'Linha do tempo',
      'Ações',
    ]);
    // The scroll is observable through a stub on the target section.
    const scrolls: { block: string; behavior: string }[] = [];
    const target = el.querySelector<HTMLElement>('#sec-servicos');
    if (target) {
      target.scrollIntoView = (options: ScrollIntoViewOptions) => {
        scrolls.push({ block: options.block ?? '', behavior: options.behavior ?? '' });
      };
    }
    fixture.componentInstance.scrollToSection('sec-servicos');
    expect(scrolls).toEqual([{ block: 'start', behavior: 'smooth' }]);
    expect(document.activeElement?.id).toBe('sec-servicos');
    // Without scrollIntoView (plain jsdom targets) the navigation still moves focus.
    chips[0]?.click();
    expect(document.activeElement?.id).toBe('sec-perfil');
    // An unknown id is a silent no-op (defensive guard).
    fixture.componentInstance.scrollToSection('missing');
    // Without history the timeline chip leaves the nav (a fresh load).
    paramMap.next(convertToParamMap({ customer_id_ext: EXT }));
    const req = controller.expectOne(DETAIL_URL);
    const detail = minimalDetail();
    detail.timeline = [];
    detail.timeline_total = 0;
    req.flush(detail);
    await fixture.whenStable();
    fixture.detectChanges();
    const chipsAfter = Array.from(
      (fixture.nativeElement as HTMLElement).querySelectorAll<HTMLButtonElement>('.cd-secnav .app-chip'),
    );
    expect(chipsAfter.map((chip) => chip.textContent?.trim())).not.toContain('Linha do tempo');
  });

  it('returns to the worklist through history and offers the route fallback', async () => {
    create();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    const location = TestBed.inject(Location);
    const back = vi.spyOn(location, 'back');
    (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('.cd-topbar button')?.click();
    expect(back).toHaveBeenCalled();
    const crumb = (fixture.nativeElement as HTMLElement).querySelector<HTMLAnchorElement>('.cd-crumbs a');
    expect(crumb?.getAttribute('href')).toBe('/worklist');
  });

  it('registers the scrollspy only when the sections render (real flow)', async () => {
    const observed: Element[] = [];
    const disconnected: number[] = [];
    // Callbacks land in an array: element access is never narrowed by the
    // compiler, so the test can invoke the constructor argument it received.
    const callbacks: ((entries: { isIntersecting: boolean; target: Element }[]) => void)[] = [];
    class FakeIntersectionObserver {
      constructor(callback: (entries: { isIntersecting: boolean; target: Element }[]) => void) {
        callbacks.push(callback);
      }
      observe(target: Element): void {
        observed.push(target);
      }
      unobserve(): void {
        // No per-target untracking in the fake.
      }
      disconnect(): void {
        disconnected.push(1);
      }
    }
    const original = (window as { IntersectionObserver?: unknown }).IntersectionObserver;
    (window as { IntersectionObserver?: unknown }).IntersectionObserver = FakeIntersectionObserver;
    try {
      create();
      // The REAL flow: the first render is the loading skeleton — no spy
      // section exists, so nothing is observed yet.
      fixture.detectChanges();
      expect(observed).toHaveLength(0);
      controller.expectOne(DETAIL_URL).flush(minimalDetail());
      await fixture.whenStable();
      // The ready state renders the five sections; only now does the
      // observer watch them (registered at view init it would have
      // observed nothing — the chips would never light up on screen).
      fixture.detectChanges();
      expect(observed).toHaveLength(5);
      // An intersecting section becomes the active chip.
      const services = (fixture.nativeElement as HTMLElement).querySelector('#sec-servicos');
      callbacks[0]?.([{ isIntersecting: true, target: services as Element }]);
      await fixture.whenStable();
      fixture.detectChanges();
      const chips = Array.from(
        (fixture.nativeElement as HTMLElement).querySelectorAll<HTMLButtonElement>('.cd-secnav .app-chip'),
      );
      expect(chips[1]?.classList.contains('on')).toBe(true);
      expect(chips[0]?.classList.contains('on')).toBe(false);
      // Mutant M-nav-chip-current: dropping aria-current fails this assert
      // (the scrollspy highlight is programmatic state, WCAG 4.1.2).
      expect(chips[1]?.getAttribute('aria-current')).toBe('true');
      expect(chips[0]?.getAttribute('aria-current')).toBeNull();
      // A non-intersecting entry never steals the active chip.
      const profile = (fixture.nativeElement as HTMLElement).querySelector('#sec-perfil');
      callbacks[0]?.([{ isIntersecting: false, target: profile as Element }]);
      await fixture.whenStable();
      fixture.detectChanges();
      expect(chips[1]?.classList.contains('on')).toBe(true);
      // Destroying the page disconnects the observer.
      fixture.destroy();
      expect(disconnected).toHaveLength(1);
    } finally {
      (window as { IntersectionObserver?: unknown }).IntersectionObserver = original;
    }
  });

  it('navigates without smooth scrolling when reduced motion is on', async () => {
    create([{ provide: REDUCED_MOTION, useValue: true }]);
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    const scrolls: string[] = [];
    const target = (fixture.nativeElement as HTMLElement).querySelector<HTMLElement>('#sec-perfil');
    if (!target) {
      throw new Error('profile section missing');
    }
    target.scrollIntoView = (options: ScrollIntoViewOptions) => {
      scrolls.push(options.behavior ?? '');
    };
    (fixture.nativeElement as HTMLElement)
      .querySelectorAll<HTMLButtonElement>('.cd-secnav .app-chip')[0]
      ?.click();
    expect(scrolls).toEqual(['auto']);
    expect(document.activeElement?.id).toBe('sec-perfil');
  });

  it('skips the scrollspy without an IntersectionObserver (test jsdom)', async () => {
    create();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    // No chip is active without the observer; the page still renders.
    const chips = Array.from(
      (fixture.nativeElement as HTMLElement).querySelectorAll<HTMLButtonElement>('.cd-secnav .app-chip'),
    );
    expect(chips.every((chip) => !chip.classList.contains('on'))).toBe(true);
  });

  it('ignores a route param without the API identity (defensive)', async () => {
    create();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    // A param map without customer_id_ext loads nothing.
    paramMap.next(convertToParamMap({}));
    await fixture.whenStable();
    controller.verify();
  });

  it('reloads the customer when the route param changes (deep links)', async () => {
    create();
    controller.expectOne(DETAIL_URL).flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    // A new route param loads the other customer through the same page.
    paramMap.next(convertToParamMap({ customer_id_ext: 'cust-live-1' }));
    const second = controller.expectOne(
      '/api/v1/customers/cust-live-1?timeline_limit=10&actions_limit=10',
    );
    second.flush(minimalDetail());
    await fixture.whenStable();
    fixture.detectChanges();
    const h1 = (fixture.nativeElement as HTMLElement).querySelector('#sec-perfil h1');
    // The second payload echoes the same fixture id (the store discarded the
    // superseded request and rendered the newest answer).
    expect(h1?.textContent).toBe(EXT);
    controller.verify();
  });
});
