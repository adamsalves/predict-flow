import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Observable, throwError } from 'rxjs';

import type { components } from '../../../../types/api-schema';
import { apiErrorInterceptor } from '../../../core/api-error-interceptor';
import { CustomerDetailService } from '../customer-detail.service';
import { ActionDialog } from './action-dialog';

type PredictionSummary = components['schemas']['PredictionSummary'];
type RetentionActionDetail = components['schemas']['RetentionActionDetail'];

const PREDICTION_ID = '3709131b-0dbd-48b8-8a2b-6895a67ae559';

function prediction(): PredictionSummary {
  return {
    prediction_id: PREDICTION_ID,
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'prospective',
    score_at: '2026-12-20T09:30:00.000000Z',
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
      outcome_version: 0,
    },
  };
}

function detail(): RetentionActionDetail {
  return {
    id: 'ff1654c5-9e58-4e3f-9fab-442628c58a3f',
    prediction_id: PREDICTION_ID,
    customer_id: 'c0000000-0000-0000-0000-000000000001',
    action_type: 'call',
    status: 'planned',
    decision: 'direct',
    decision_reason: null,
    suggestion_source: null,
    suggested_action_type: null,
    owner: 'analista',
    sla_due_at: null,
    eligibility: null,
    estimated_cost: null,
    notes: null,
    executed_at: null,
    created_by: 'analista',
    updated_by: 'analista',
    version: 0,
    created_at: '2026-12-20T10:00:00.000000Z',
    updated_at: '2026-12-20T10:00:00.000000Z',
    events: [
      {
        event_type: 'created',
        payload: { decision: 'direct' },
        actor: 'analista',
        created_at: '2026-12-20T10:00:00.000000Z',
      },
    ],
  };
}

interface Harness {
  el: HTMLElement;
  fixture: ComponentFixture<ActionDialog>;
  controller: HttpTestingController;
  created: RetentionActionDetail[];
}

function setup(
  predictions: PredictionSummary[] = [prediction()],
  providers: object[] = [],
): Harness {
  TestBed.configureTestingModule({
    imports: [ActionDialog],
    providers: [
      provideHttpClient(withInterceptors([apiErrorInterceptor])),
      provideHttpClientTesting(),
      ...providers,
    ],
  });
  const fixture = TestBed.createComponent(ActionDialog);
  fixture.componentRef.setInput('predictions', predictions);
  const created: RetentionActionDetail[] = [];
  fixture.componentInstance.created.subscribe((stored) => created.push(stored));
  fixture.detectChanges();
  return { el: fixture.nativeElement as HTMLElement, fixture, controller: TestBed.inject(HttpTestingController), created };
}

/** Chooses one option of a native select and runs the CD tick. */
function choose(harness: Harness, id: string, value: string): void {
  const select = harness.el.querySelector<HTMLSelectElement>(`#${id}`);
  if (select === null) {
    throw new Error(`select ${id} not rendered`);
  }
  select.value = value;
  select.dispatchEvent(new Event('change'));
  harness.fixture.detectChanges();
}

/** Types into a text-like input and runs the CD tick. */
function type(harness: Harness, id: string, value: string): void {
  const input = harness.el.querySelector<HTMLInputElement | HTMLTextAreaElement>(`#${id}`);
  if (input === null) {
    throw new Error(`input ${id} not rendered`);
  }
  input.value = value;
  input.dispatchEvent(new Event('input'));
  harness.fixture.detectChanges();
}

describe('ActionDialog (issue #25 PR 2, registrar ação)', () => {
  it('opens focused, lists the payload-labelled targets and starts blocked', () => {
    const harness = setup();
    expect(document.activeElement?.getAttribute('role')).toBe('dialog');
    const options = Array.from(harness.el.querySelectorAll<HTMLSelectElement>('#ad-prediction option'));
    expect(options).toHaveLength(2); // placeholder + the one prediction
    expect(options[1].textContent).toContain('prospectivo (ao vivo)');
    expect(options[1].textContent).toContain('71,2%');
    const submit = harness.el.querySelector<HTMLButtonElement>('button[type="submit"]');
    expect(submit?.disabled).toBe(true);
    harness.controller.verify();
  });

  it('submits a direct decision with type+owner and a fresh key per submit', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'direct');
    // Executable fields appear and are required.
    expect(harness.el.querySelector('#ad-action-type')).not.toBeNull();
    expect(harness.el.querySelector('#ad-owner')).not.toBeNull();
    choose(harness, 'ad-action-type', 'call');
    type(harness, 'ad-owner', 'analista');
    type(harness, 'ad-created-by', 'analista');
    const submit = harness.el.querySelector<HTMLButtonElement>('button[type="submit"]');
    if (submit === null || submit.disabled) {
      throw new Error('submit should be enabled for a valid direct form');
    }
    submit.click();
    const req = harness.controller.expectOne('/api/v1/actions');
    expect(req.request.method).toBe('POST');
    // Mutante M-d3-reuse: reusar a chave entre envios quebra ADR-0014.
    const firstKey = req.request.headers.get('Idempotency-Key');
    if (firstKey === null) {
      throw new Error('missing Idempotency-Key header');
    }
    expect(firstKey).toMatch(/^[0-9a-f-]{36}$/);
    // direct NUNCA cita sugestão (D6 mirror of the validator).
    expect(req.request.body).toEqual({
      prediction_id: PREDICTION_ID,
      decision: 'direct',
      action_type: 'call',
      owner: 'analista',
      created_by: 'analista',
    });
    req.flush(detail());
    expect(harness.created).toHaveLength(1);
  });

  it('generates a NEW key after a failed submit (D3, ADR-0014)', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'rejected');
    type(harness, 'ad-reason', 'cliente sem fita para oferta');
    type(harness, 'ad-created-by', 'analista');
    const submit = harness.el.querySelector<HTMLButtonElement>('button[type="submit"]');
    if (submit === null) {
      throw new Error('submit missing');
    }
    submit.click();
    const first = harness.controller.expectOne('/api/v1/actions');
    const firstKey = first.request.headers.get('Idempotency-Key');
    first.flush(
      { error: { code: 'action_payload_too_large', message: 'payload over the audit limit', request_id: 'req-8' } },
      { status: 400, statusText: 'Bad Request' },
    );
    harness.fixture.detectChanges();
    // The named failure is surfaced with its explanation (role=alert).
    const alert = harness.el.querySelector('.cd-dialog-error');
    expect(alert?.getAttribute('role')).toBe('alert');
    expect(alert?.textContent).toContain('código action_payload_too_large');
    expect(alert?.textContent).toContain('req-8');
    expect(harness.created).toHaveLength(0);
    // Retry: the submit button is re-enabled and a NEW key travels.
    submit.click();
    const second = harness.controller.expectOne('/api/v1/actions');
    expect(second.request.headers.get('Idempotency-Key')).not.toBe(firstKey);
    second.flush(detail(), { status: 200, statusText: 'OK' });
    // A 200 is the idempotent replay: success all the same.
    expect(harness.created).toHaveLength(1);
  });

  it('hides action fields and demands the reason for rejected', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'rejected');
    expect(harness.el.querySelector('#ad-action-type')).toBeNull();
    expect(harness.el.querySelector('#ad-owner')).toBeNull();
    expect(harness.el.querySelector('#ad-suggestion-source')).not.toBeNull();
    const label = harness.el.querySelector('label[for="ad-reason"]');
    expect(label?.textContent).toContain('obrigatório');
    type(harness, 'ad-created-by', 'analista');
    const submit = harness.el.querySelector<HTMLButtonElement>('button[type="submit"]');
    expect(submit?.disabled).toBe(true);
    type(harness, 'ad-reason', 'sem elegibilidade atual');
    expect(submit?.disabled).toBe(false);
    submit?.click();
    const req = harness.controller.expectOne('/api/v1/actions');
    expect(req.request.body).toEqual({
      prediction_id: PREDICTION_ID,
      decision: 'rejected',
      created_by: 'analista',
      decision_reason: 'sem elegibilidade atual',
    });
    req.flush(detail(), { status: 200, statusText: 'OK' });
    harness.controller.verify();
  });

  it('demands the cited suggestion pair for accepted and blocks the half pair', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'accepted');
    type(harness, 'ad-created-by', 'analista');
    choose(harness, 'ad-action-type', 'email');
    type(harness, 'ad-owner', 'analista');
    type(harness, 'ad-suggestion-source', 'sandbox');
    const submit = harness.el.querySelector<HTMLButtonElement>('button[type="submit"]');
    // Half pair (source without type) blocks the submission honestly.
    expect(submit?.disabled).toBe(true);
    choose(harness, 'ad-suggestion-type', 'offer_discount');
    expect(submit?.disabled).toBe(false);
    submit?.click();
    const req = harness.controller.expectOne('/api/v1/actions');
    expect(req.request.body).toEqual({
      prediction_id: PREDICTION_ID,
      decision: 'accepted',
      action_type: 'email',
      owner: 'analista',
      suggestion: { source: 'sandbox', suggested_action_type: 'offer_discount' },
      created_by: 'analista',
    });
    req.flush(detail(), { status: 200, statusText: 'OK' });
    harness.controller.verify();
  });

  it('resets the suggestion fields when the decision flips to direct', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'accepted');
    type(harness, 'ad-suggestion-source', 'sandbox');
    choose(harness, 'ad-suggestion-type', 'offer_discount');
    choose(harness, 'ad-decision', 'direct');
    // Suggestion fields left the DOM; nothing stale leaks into the body.
    expect(harness.el.querySelector('#ad-suggestion-source')).toBeNull();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-action-type', 'call');
    type(harness, 'ad-owner', 'analista');
    type(harness, 'ad-created-by', 'analista');
    const submit = harness.el.querySelector<HTMLButtonElement>('button[type="submit"]');
    if (submit === null) {
      throw new Error('submit missing');
    }
    submit.click();
    const req = harness.controller.expectOne('/api/v1/actions');
    expect(req.request.body).toEqual({
      prediction_id: PREDICTION_ID,
      decision: 'direct',
      action_type: 'call',
      owner: 'analista',
      created_by: 'analista',
    });
    req.flush(detail());
    harness.controller.verify();
  });

  it('collects an optional suggestion and no action for manual_review', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'manual_review');
    expect(harness.el.querySelector('#ad-action-type')).toBeNull();
    type(harness, 'ad-created-by', 'analista');
    const submit = harness.el.querySelector<HTMLButtonElement>('button[type="submit"]');
    if (submit === null) {
      throw new Error('submit missing');
    }
    submit.click();
    const req = harness.controller.expectOne('/api/v1/actions');
    expect(req.request.body).toEqual({ prediction_id: PREDICTION_ID, decision: 'manual_review', created_by: 'analista' });
    req.flush(detail(), { status: 200, statusText: 'OK' });
    harness.controller.verify();
  });

  it('surfaces the named immaturity-family conflicts with the explanation', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'direct');
    choose(harness, 'ad-action-type', 'call');
    type(harness, 'ad-owner', 'analista');
    type(harness, 'ad-created-by', 'analista');
    harness.el.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    const req = harness.controller.expectOne('/api/v1/actions');
    req.flush(
      { error: { code: 'concurrency_conflict', message: 'loser of the concurrent first write', request_id: 'req-4' } },
      { status: 409, statusText: 'Conflict' },
    );
    harness.fixture.detectChanges();
    const alert = harness.el.querySelector('.cd-dialog-error');
    expect(alert?.textContent).toContain('versão desatualizada');
    expect(harness.created).toHaveLength(0);
  });

  it('normalizes a non-envelope failure to the fallback message', () => {
    const harness = setup(
      [prediction()],
      [
        {
          provide: CustomerDetailService,
          useValue: {
            createAction: (): Observable<never> => throwError(() => new TypeError('client bug')),
          },
        },
      ],
    );
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'rejected');
    type(harness, 'ad-reason', 'sem fita');
    type(harness, 'ad-created-by', 'analista');
    harness.el.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    harness.fixture.detectChanges();
    const alert = harness.el.querySelector('.cd-dialog-error');
    expect(alert?.textContent).toContain('Falha ao registrar a ação');
    expect(alert?.textContent).toContain('client bug');
    expect(harness.created).toHaveLength(0);
  });

  it('closes through Escape and the cancel button', () => {
    const harness = setup();
    const closes: number[] = [];
    harness.fixture.componentInstance.closed.subscribe(() => closes.push(1));
    harness.el.querySelector<HTMLElement>('.cd-overlay')?.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }),
    );
    expect(closes).toHaveLength(1);
    harness.el.querySelector<HTMLButtonElement>('.cd-dialog-actions button')?.click();
    expect(closes).toHaveLength(2);
  });

  it('blocks an empty submission through the builder (no request leaves)', () => {
    const harness = setup();
    harness.fixture.componentInstance.submit();
    harness.controller.verify();
  });

  it('shows live errors after touch with the right message per decision', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'rejected');
    // Blur sem preencher: o erro ao vivo nomeia a exigência da rejeição.
    harness.el.querySelector<HTMLTextAreaElement>('#ad-reason')?.dispatchEvent(new Event('blur'));
    harness.el.querySelector<HTMLInputElement>('#ad-created-by')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-reason-err')?.textContent).toContain('Rejeitar exige o motivo');
    expect(harness.el.querySelector('#ad-created-by-err')?.textContent).toContain('Informe o autor');
    // Custo com vírgula: o padrão do Decimal (texto com ponto).
    type(harness, 'ad-cost', '89,5');
    harness.el.querySelector<HTMLInputElement>('#ad-cost')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-cost-err')?.textContent).toContain('ponto decimal');
    harness.controller.verify();
  });

  it('shows the blank-reason hint when a non-rejecting decision carries it', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'direct');
    type(harness, 'ad-reason', 'x'.repeat(1001));
    harness.el.querySelector<HTMLTextAreaElement>('#ad-reason')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-reason-err')?.textContent).toContain(
      'Remova o motivo em branco ou escreva o texto',
    );
    harness.controller.verify();
  });

  it('announces the submission in flight with aria-live', () => {
    const harness = setup();
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'rejected');
    type(harness, 'ad-reason', 'sem fita');
    type(harness, 'ad-created-by', 'analista');
    harness.el.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-submitting')?.getAttribute('aria-live')).toBe('polite');
    const req = harness.controller.expectOne('/api/v1/actions');
    req.flush(detail());
    harness.controller.verify();
  });

  it('names the live error of every required field after touch', () => {
    const harness = setup();
    // rejected: alvo, decisão, motivo e autor são exigidos — o toque nomeia
    // cada um (validação ao vivo, D9).
    harness.el.querySelector<HTMLSelectElement>('#ad-prediction')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-prediction-err')?.textContent).toContain('Escolha a predição alvo');
    choose(harness, 'ad-prediction', PREDICTION_ID);
    harness.el.querySelector<HTMLSelectElement>('#ad-decision')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-decision-err')?.textContent).toContain('Escolha a decisão');
    choose(harness, 'ad-decision', 'rejected');
    harness.el.querySelector<HTMLTextAreaElement>('#ad-reason')?.dispatchEvent(new Event('blur'));
    harness.el.querySelector<HTMLInputElement>('#ad-created-by')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-reason-err')?.textContent).toContain('Rejeitar exige o motivo');
    expect(harness.el.querySelector('#ad-created-by-err')?.textContent).toContain('Informe o autor');
    // direct: os campos executáveis nomeiam a própria exigência.
    choose(harness, 'ad-prediction', PREDICTION_ID);
    choose(harness, 'ad-decision', 'direct');
    harness.el.querySelector<HTMLSelectElement>('#ad-action-type')?.dispatchEvent(new Event('blur'));
    harness.el.querySelector<HTMLInputElement>('#ad-owner')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-action-type-err')?.textContent).toContain('Informe o tipo da ação');
    expect(harness.el.querySelector('#ad-owner-err')?.textContent).toContain('Informe o responsável');
    // accepted: o par de sugestão nomeia fonte e tipo (e o par incompleto).
    choose(harness, 'ad-decision', 'accepted');
    harness.el.querySelector<HTMLInputElement>('#ad-suggestion-source')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-suggestion-source-err')?.textContent).toContain('Informe a fonte');
    type(harness, 'ad-suggestion-source', 'sandbox');
    harness.el.querySelector<HTMLSelectElement>('#ad-suggestion-type')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#ad-suggestion-type-err')?.textContent).toContain('Informe o tipo sugerido');
    expect(harness.el.querySelector('#ad-suggestion-pair-err')?.textContent).toContain('vão juntos');
    harness.controller.verify();
  });
});
