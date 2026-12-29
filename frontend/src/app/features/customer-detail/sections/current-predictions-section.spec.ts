import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Observable, throwError } from 'rxjs';

import type { components } from '../../../../types/api-schema';
import { apiErrorInterceptor } from '../../../core/api-error-interceptor';
import { CustomerDetailService } from '../customer-detail.service';
import { CurrentPredictionsSection } from './current-predictions-section';

type PredictionSummary = components['schemas']['PredictionSummary'];
type CustomerTimelineEntry = components['schemas']['CustomerTimelineEntry'];

const PREDICTION_ID = '3709131b-0dbd-48b8-8a2b-6895a67ae559';

function prediction(overrides: Partial<PredictionSummary> = {}): PredictionSummary {
  return {
    prediction_id: PREDICTION_ID,
    customer_id_ext: '0003-MKNFE',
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
    ...overrides,
  };
}

function epoch(predictionId: string, overrides: Partial<CustomerTimelineEntry> = {}): CustomerTimelineEntry {
  return {
    prediction_id: predictionId,
    customer_id_ext: '0003-MKNFE',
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
    outcome_window_start: '2026-11-30T12:44:10.095025Z',
    outcome_window_end: '2027-02-28T12:44:10.095025Z',
    ...overrides,
  };
}

function setup(
  predictions: PredictionSummary[],
  epochs: CustomerTimelineEntry[],
  providers: object[] = [],
): { el: HTMLElement; fixture: ComponentFixture<CurrentPredictionsSection>; controller: HttpTestingController } {
  TestBed.resetTestingModule();
  TestBed.configureTestingModule({
    imports: [CurrentPredictionsSection],
    providers: [
      provideHttpClient(withInterceptors([apiErrorInterceptor])),
      provideHttpClientTesting(),
      ...providers,
    ],
  });
  const fixture = TestBed.createComponent(CurrentPredictionsSection);
  fixture.componentRef.setInput('predictions', predictions);
  fixture.componentRef.setInput('epochs', epochs);
  fixture.detectChanges();
  return {
    el: fixture.nativeElement as HTMLElement,
    fixture,
    controller: TestBed.inject(HttpTestingController),
  };
}

/** One open outcome form ready to fill (opens through the card button). */
function openOutcomeForm(harness: {
  el: HTMLElement;
  fixture: ComponentFixture<CurrentPredictionsSection>;
}): HTMLElement {
  const button = Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button')).find(
    (candidate) => candidate.textContent?.trim() === 'Registrar outcome',
  );
  if (button === undefined) {
    throw new Error('outcome button missing');
  }
  button.click();
  harness.fixture.detectChanges();
  const form = harness.el.querySelector('.cd-outcome-form');
  if (form === null) {
    throw new Error('outcome form missing');
  }
  return form as HTMLElement;
}

describe('CurrentPredictionsSection (issue #25)', () => {
  it('renders one card per origin with the epoch heading', () => {
    const { el } = setup([prediction(), prediction({ data_origin: 'prospective' })], [
      epoch(PREDICTION_ID),
      epoch('00000000-0000-0000-0000-000000000002'),
    ]);
    const cards = el.querySelectorAll('app-prediction-card');
    expect(cards).toHaveLength(2);
    expect(cards[0].textContent).toContain('Predição vigente');
    expect(cards[1].textContent).toContain('Predição vigente (outra origem)');
    expect(cards[1].textContent).toContain('prospectivo (ao vivo)');
  });

  it('serves each card the factors and window of ITS epoch', () => {
    const { el } = setup([prediction()], [epoch(PREDICTION_ID)]);
    const card = el.querySelector('app-prediction-card');
    expect(card?.querySelector('app-factors-view')).not.toBeNull();
    expect(card?.textContent).toContain('Tempo de casa');
    expect(card?.textContent).toContain('janela do outcome');
  });

  it('renders the card without factors when the epoch is absent', () => {
    const { el } = setup([prediction()], []);
    const card = el.querySelector('app-prediction-card');
    expect(card?.querySelector('app-factors-view')).toBeNull();
    expect(card?.textContent).not.toContain('janela do outcome');
  });

  it('announces the empty state honestly', () => {
    const { el } = setup([], []);
    expect(el.textContent).toContain('Sem predições ainda');
    expect(el.textContent).toContain('nenhum lote de pontuação');
  });
});

describe('CurrentPredictionsSection (PR 2: registrar outcome)', () => {
  function choosePolarity(
    harness: { el: HTMLElement; fixture: ComponentFixture<CurrentPredictionsSection> },
    churn: 'true' | 'false',
  ): void {
    const select = harness.el.querySelector<HTMLSelectElement>('#od-churn');
    if (select === null) {
      throw new Error('polarity select missing');
    }
    // [ngValue] binds the true boolean: the DOM option value is the
    // synthesized id — pick the option whose id carries the wanted literal.
    const option = Array.from(select.options).find((candidate) => candidate.value.includes(churn));
    if (option === undefined) {
      throw new Error(`polarity option for ${churn} missing`);
    }
    select.value = option.value;
    select.dispatchEvent(new Event('change'));
    harness.fixture.detectChanges();
  }

  function fill(harness: { el: HTMLElement; fixture: ComponentFixture<CurrentPredictionsSection> }, id: string, value: string): void {
    const input = harness.el.querySelector<HTMLInputElement>(`#${id}`);
    if (input === null) {
      throw new Error(`${id} missing`);
    }
    input.value = value;
    input.dispatchEvent(new Event('input'));
    harness.fixture.detectChanges();
  }

  it('opens the form from the card with the honest target label and window', () => {
    const harness = setup([prediction()], [epoch(PREDICTION_ID)]);
    const form = openOutcomeForm(harness);
    expect(form.textContent).toContain('versão carregada v1');
    // D13: o alvo é identificado pelo payload (origem + score + probabilidade).
    expect(form.textContent).toContain('histórico (demo/backfill)');
    expect(form.textContent).toContain('37,1%');
    expect(form.textContent).toContain('janela termina em');
    // Cancelar fecha o form sem mutação (nenhum request sai).
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((candidate) => candidate.textContent?.trim() === 'Cancelar')
      ?.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-outcome-form')).toBeNull();
    harness.controller.verify();
  });

  it('omits the window line when the epoch is absent', () => {
    const harness = setup([prediction()], []);
    const form = openOutcomeForm(harness);
    expect(form.textContent).not.toContain('janela termina em');
    harness.controller.verify();
  });

  it('blocks the submit without polarity or author (no request leaves)', () => {
    const harness = setup([prediction()], [epoch(PREDICTION_ID)]);
    const form = openOutcomeForm(harness);
    const submit = form.querySelector<HTMLButtonElement>('button[type="submit"]');
    if (submit === null) {
      throw new Error('submit missing');
    }
    expect(submit.disabled).toBe(true);
    fill(harness, 'od-recorded-by', 'analista');
    harness.fixture.detectChanges();
    expect(submit.disabled).toBe(true);
    // O guard direto prova o caminho sem request (form vazio).
    harness.fixture.componentInstance.submitOutcome();
    harness.controller.verify();
  });

  it('patches a churn outcome with the loaded version, key and UTC observed_at', () => {
    const harness = setup([prediction()], [epoch(PREDICTION_ID)]);
    const changed: number[] = [];
    harness.fixture.componentInstance.changed.subscribe(() => changed.push(1));
    const form = openOutcomeForm(harness);
    choosePolarity(harness, 'true');
    fill(harness, 'od-observed', '2026-12-20T08:30');
    fill(harness, 'od-recorded-by', 'analista');
    form.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    const req = harness.controller.expectOne(`/api/v1/predictions/${PREDICTION_ID}/outcome`);
    expect(req.request.method).toBe('PATCH');
    const body = req.request.body as {
      actual_churn: boolean;
      expected_version: number;
      recorded_by: string;
      observed_at?: string;
    };
    // Mutante M-outcome-version: enviar versão errada dá 409 no backend.
    expect(body['expected_version']).toBe(1);
    expect(body['actual_churn']).toBe(true);
    expect(body['recorded_by']).toBe('analista');
    const observed = body['observed_at'];
    if (observed === undefined) {
      throw new Error('observed_at missing');
    }
    expect(observed.endsWith('Z')).toBe(true);
    expect(new Date(observed).getTime()).toBe(new Date('2026-12-20T08:30').getTime());
    expect(req.request.headers.get('Idempotency-Key')).not.toBeNull();
    req.flush(prediction());
    harness.fixture.detectChanges();
    expect(changed).toHaveLength(1);
    expect(harness.el.querySelector('.cd-outcome-form')).toBeNull();
    harness.controller.verify();
  });

  it('surfaces the named immaturity 409 with the clear explanation', () => {
    const harness = setup([prediction()], [epoch(PREDICTION_ID)]);
    const form = openOutcomeForm(harness);
    choosePolarity(harness, 'false');
    fill(harness, 'od-recorded-by', 'analista');
    form.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    const req = harness.controller.expectOne(`/api/v1/predictions/${PREDICTION_ID}/outcome`);
    req.flush(
      {
        error: {
          code: 'outcome_window_not_mature',
          message: 'prospective negative outcome requires a mature outcome window',
          request_id: 'req-11',
        },
      },
      { status: 409, statusText: 'Conflict' },
    );
    harness.fixture.detectChanges();
    const alert = harness.el.querySelector('.cd-outcome-form .cd-dialog-error');
    // Mutante M-immature-surface: o 409 sem explicação deixa o analista às
    // escuras — o texto nomeia a janela e o caminho (registrar churn).
    expect(alert?.getAttribute('role')).toBe('alert');
    expect(alert?.textContent).toContain('janela de observação termina');
    expect(alert?.textContent).toContain('req-11');
    expect(harness.el.querySelector('.cd-outcome-form')).not.toBeNull();
    harness.controller.verify();
  });

  it('sends an optional negative without observed_at', () => {
    const harness = setup([prediction()], [epoch(PREDICTION_ID)]);
    const form = openOutcomeForm(harness);
    choosePolarity(harness, 'false');
    fill(harness, 'od-recorded-by', 'analista');
    form.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    const req = harness.controller.expectOne(`/api/v1/predictions/${PREDICTION_ID}/outcome`);
    expect((req.request.body as { observed_at?: string })['observed_at']).toBeUndefined();
    req.flush(prediction());
    harness.controller.verify();
  });

  it('guards the direct submit without a target and shows live touched errors', () => {
    const harness = setup([prediction()], [epoch(PREDICTION_ID)]);
    // Sem alvo: o guard bloqueia antes de qualquer request.
    harness.fixture.componentInstance.submitOutcome();
    harness.controller.verify();
    const form = openOutcomeForm(harness);
    // Touch no select vazio e no autor vazio: erros ao vivo nomeados.
    harness.el.querySelector<HTMLSelectElement>('#od-churn')?.dispatchEvent(new Event('blur'));
    harness.el.querySelector<HTMLInputElement>('#od-recorded-by')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#od-churn-err')?.textContent).toContain('Escolha a polaridade');
    expect(harness.el.querySelector('#od-recorded-by-err')?.textContent).toContain('Informe o autor');
    harness.controller.verify();
  });

  it('announces the outcome submission in flight with aria-live', () => {
    const harness = setup([prediction()], [epoch(PREDICTION_ID)]);
    const form = openOutcomeForm(harness);
    choosePolarity(harness, 'true');
    fill(harness, 'od-recorded-by', 'analista');
    form.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-outcome-form [aria-live="polite"]')?.textContent).toContain(
      'Registrando o outcome',
    );
    const req = harness.controller.expectOne(`/api/v1/predictions/${PREDICTION_ID}/outcome`);
    req.flush(prediction());
    harness.controller.verify();
  });

  it('normalizes a non-envelope failure to the fallback message', () => {
    const harness = setup(
      [prediction()],
      [epoch(PREDICTION_ID)],
      [
        {
          provide: CustomerDetailService,
          useValue: {
            patchOutcome: (): Observable<never> => throwError(() => new TypeError('client bug')),
          },
        },
      ],
    );
    const form = openOutcomeForm(harness);
    choosePolarity(harness, 'true');
    fill(harness, 'od-recorded-by', 'analista');
    form.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-outcome-form .cd-dialog-error')?.textContent).toContain(
      'Falha ao registrar o outcome',
    );
    expect(harness.el.querySelector('.cd-outcome-form .cd-dialog-error')?.textContent).toContain('client bug');
    harness.controller.verify();
  });
});
