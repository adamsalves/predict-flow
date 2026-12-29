import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Observable, throwError } from 'rxjs';

import type { components } from '../../../../types/api-schema';
import { apiErrorInterceptor } from '../../../core/api-error-interceptor';
import { CustomerDetailService } from '../customer-detail.service';
import { CustomerDetailStore } from '../customer-detail.store';
import { ActionsSection } from './actions-section';

type PredictionSummary = components['schemas']['PredictionSummary'];
type RetentionActionSummary = components['schemas']['RetentionActionSummary'];
type RetentionActionDetail = components['schemas']['RetentionActionDetail'];
type CustomerDetail = components['schemas']['CustomerDetail'];

const PREDICTION_ID = '3709131b-0dbd-48b8-8a2b-6895a67ae559';
const ACTION_ID = 'ff1654c5-9e58-4e3f-9fab-442628c58a3f';
const SECOND_ACTION_ID = 'b2a1f6d0-1a2b-4c3d-8e4f-000000000002';
const DETAIL_URL = '/api/v1/customers/0003-MKNFE?timeline_limit=10&actions_limit=10';

/** Minimal typed detail fixture (the store's silent refresh target). */
function minimalDetail(customerIdExt: string): CustomerDetail {
  return {
    customer_id_ext: customerIdExt,
    created_at: '2026-11-30T14:23:52.975495Z',
    services: [],
    current_predictions: [],
    timeline: [],
    timeline_total: 0,
    actions: [],
  };
}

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

function action(overrides: Partial<RetentionActionSummary> = {}): RetentionActionSummary {
  return {
    id: ACTION_ID,
    prediction_id: PREDICTION_ID,
    customer_id: 'c0000000-0000-0000-0000-000000000001',
    action_type: 'email',
    status: 'done',
    decision: 'direct',
    decision_reason: null,
    suggestion_source: null,
    suggested_action_type: null,
    owner: 'live-validation',
    sla_due_at: '2026-12-20T12:00:00.000000Z',
    eligibility: null,
    estimated_cost: '120.00',
    notes: 'cliente de alta renda — oferta anual',
    executed_at: '2026-12-07T15:07:06.138027Z',
    created_by: 'live-validation',
    updated_by: 'live-validation',
    version: 1,
    created_at: '2026-12-07T15:07:06.063303Z',
    updated_at: '2026-12-07T15:07:06.138198Z',
    ...overrides,
  };
}

/** The customer's single current prediction (the create-dialog target). */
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

/** The stored detail the history expander fetches (created first). */
function storedDetail(): RetentionActionDetail {
  return {
    id: ACTION_ID,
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
    version: 2,
    created_at: '2026-12-20T10:00:00.000000Z',
    updated_at: '2026-12-21T10:00:00.000000Z',
    events: [
      {
        event_type: 'created',
        payload: { decision: 'direct', action_type: 'call', owner: 'analista' },
        actor: 'analista',
        created_at: '2026-12-20T10:00:00.000000Z',
      },
      {
        event_type: 'status_changed',
        payload: { status: 'done', status_reason: null },
        actor: 'analista',
        created_at: '2026-12-21T10:00:00.000000Z',
      },
    ],
  };
}

/** The detail right after creation: only the created event (no transition yet). */
function createdOnlyDetail(): RetentionActionDetail {
  const detail = storedDetail();
  return { ...detail, events: detail.events.slice(0, 1) };
}

function setup(
  actions: RetentionActionSummary[],
  predictions: PredictionSummary[] = [],
  providers: object[] = [],
): { el: HTMLElement; fixture: ComponentFixture<ActionsSection>; controller: HttpTestingController } {
  // Specs may arrange several sections per case (e.g. with/without
  // predictions): reset before each configuration.
  TestBed.resetTestingModule();
  TestBed.configureTestingModule({
    imports: [ActionsSection],
    providers: [
      provideHttpClient(withInterceptors([apiErrorInterceptor])),
      provideHttpClientTesting(),
      ...providers,
    ],
  });
  const fixture = TestBed.createComponent(ActionsSection);
  fixture.componentRef.setInput('actions', actions);
  fixture.componentRef.setInput('predictions', predictions);
  fixture.detectChanges();
  return {
    el: fixture.nativeElement as HTMLElement,
    fixture,
    controller: TestBed.inject(HttpTestingController),
  };
}

describe('ActionsSection (issue #25 PR 1, read-only)', () => {
  it('renders the decision, status, version and every lifecycle field', () => {
    const { el } = setup([action()]);
    expect(el.querySelector('.cd-action-what')?.textContent).toBe('E-mail');
    expect(el.querySelector('.cd-action-head')?.textContent).toContain('Direta');
    expect(el.querySelector('.cd-action-head')?.textContent).toContain('Concluída');
    expect(el.querySelector('.cd-action-head')?.textContent).toContain('v1');
    const text = el.querySelector('.cd-action-kv')?.textContent ?? '';
    expect(text).toContain('responsável');
    expect(text).toContain('live-validation');
    expect(text).toContain('SLA');
    const slaDue = action().sla_due_at;
    if (slaDue === null) {
      throw new Error('sla_due_at missing from the fixture');
    }
    expect(text).toContain(ptDateOf(slaDue));
    expect(text).toContain('execução');
    expect(text).toContain('custo estimado');
    // D6: the estimated cost is pure text from the payload.
    expect(text).toContain('120.00');
    expect(text).toContain('notas');
    expect(text).toContain('cliente de alta renda — oferta anual');
    // D6: the internal customer_id uuid is never rendered.
    expect(text).not.toContain('c0000000');
    // PR 1 deviation: the read-only summary carries no events.
    expect(el.textContent).not.toContain('criada ·');
  });

  it('renders an accepted action with the suggestion and its source', () => {
    const { el } = setup([
      action({
        decision: 'accepted',
        action_type: 'call',
        suggestion_source: 'sandbox',
        suggested_action_type: 'offer_discount',
        estimated_cost: null,
        notes: null,
        sla_due_at: null,
        executed_at: null,
        status: 'planned',
      }),
    ]);
    const text = el.querySelector('.cd-action-kv')?.textContent ?? '';
    expect(text).toContain('Desconto no plano (fonte: sandbox)');
    expect(el.querySelector('.cd-action-head')?.textContent).toContain('Aceita (sugestão)');
    expect(el.querySelector('.cd-action-head')?.textContent).toContain('Planejada');
    expect(el.querySelector('.cd-action-what')?.textContent).toBe('Ligação');
  });

  it('renders the em dash for absent fields and no status badge without status', () => {
    const { el } = setup([
      action({
        action_type: null,
        status: null,
        owner: null,
        sla_due_at: null,
        decision_reason: null,
        estimated_cost: null,
        notes: null,
        suggestion_source: null,
        suggested_action_type: null,
        executed_at: null,
      }),
    ]);
    expect(el.querySelector('.cd-action-what')?.textContent).toBe('Ação');
    expect(el.querySelector('.cd-action-head')?.querySelectorAll('app-ui-badge')).toHaveLength(1);
    const text = el.querySelector('.cd-action-kv')?.textContent ?? '';
    expect((text.match(/—/g) ?? []).length).toBeGreaterThanOrEqual(5);
  });

  it('renders a suggestion without a bundled source as the type only', () => {
    const { el } = setup([
      action({ suggested_action_type: 'plan_change', suggestion_source: null }),
    ]);
    expect(el.querySelector('.cd-action-kv')?.textContent).toContain('Troca de plano');
    expect(el.querySelector('.cd-action-kv')?.textContent).not.toContain('fonte:');
  });

  it('announces the empty list honestly', () => {
    const { el } = setup([]);
    expect(el.textContent).toContain('Nenhuma ação registrada.');
    expect(el.querySelector('.app-count')?.textContent?.trim()).toBe('0');
  });
});

describe('ActionsSection (PR 2: registrar, transicionar, histórico)', () => {
  /** The per-card "Transicionar" buttons in listing order (never the form submit). */
  function transitionButtons(harness: { el: HTMLElement }): HTMLButtonElement[] {
    return Array.from(harness.el.querySelectorAll<HTMLButtonElement>('.cd-action-foot button')).filter(
      (button) => button.textContent === 'Transicionar',
    );
  }

  function fillTransition(
    harness: { el: HTMLElement; fixture: ComponentFixture<ActionsSection> },
    values: { status?: string; reason?: string; updatedBy?: string },
  ): void {
    if (values['status'] !== undefined) {
      const select = harness.el.querySelector<HTMLSelectElement>('#td-status');
      if (select === null) {
        throw new Error('transition status select missing');
      }
      select.value = values['status'];
      select.dispatchEvent(new Event('change'));
    }
    if (values['reason'] !== undefined) {
      const reason = harness.el.querySelector<HTMLTextAreaElement>('#td-reason');
      if (reason === null) {
        throw new Error('transition reason missing');
      }
      reason.value = values['reason'];
      reason.dispatchEvent(new Event('input'));
    }
    if (values['updatedBy'] !== undefined) {
      const updatedBy = harness.el.querySelector<HTMLInputElement>('#td-updated-by');
      if (updatedBy === null) {
        throw new Error('transition updated_by missing');
      }
      updatedBy.value = values['updatedBy'];
      updatedBy.dispatchEvent(new Event('input'));
    }
    harness.fixture.detectChanges();
  }

  it('shows the create button only with predictions and opens the dialog', () => {
    // Sem predições vigentes não há decisão a registrar: botão honesto some.
    const withoutPredictions = setup([action()]);
    expect(withoutPredictions.el.textContent).not.toContain('Registrar ação');
    withoutPredictions.controller.verify();

    const harness = setup([action()], [prediction()]);
    expect(harness.el.textContent).toContain('Registrar ação');
    harness.el.querySelector<HTMLButtonElement>('.app-btn-primary')?.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('app-action-dialog .cd-dialog')).not.toBeNull();
    // Escape devolve o fechamento ao section (o diálogo sai do DOM).
    harness.el.querySelector<HTMLElement>('.cd-overlay')?.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }),
    );
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('app-action-dialog')).toBeNull();
    harness.controller.verify();
  });

  it('closes the dialog and refreshes after a successful create', () => {
    const harness = setup([action()], [prediction()]);
    const changed: number[] = [];
    harness.fixture.componentInstance.changed.subscribe(() => changed.push(1));
    harness.el.querySelector<HTMLButtonElement>('.app-btn-primary')?.click();
    harness.fixture.detectChanges();
    const dialog = harness.el.querySelector('app-action-dialog');
    if (dialog === null) {
      throw new Error('dialog missing');
    }
    // Preenche o formulário do diálogo embutido.
    const predictionSelect = dialog.querySelector<HTMLSelectElement>('#ad-prediction');
    if (predictionSelect === null) {
      throw new Error('target select missing');
    }
    predictionSelect.value = PREDICTION_ID;
    predictionSelect.dispatchEvent(new Event('change'));
    const decisionSelect = dialog.querySelector<HTMLSelectElement>('#ad-decision');
    if (decisionSelect === null) {
      throw new Error('decision select missing');
    }
    decisionSelect.value = 'rejected';
    decisionSelect.dispatchEvent(new Event('change'));
    harness.fixture.detectChanges();
    const reason = dialog.querySelector<HTMLTextAreaElement>('#ad-reason');
    const createdBy = dialog.querySelector<HTMLInputElement>('#ad-created-by');
    if (reason === null || createdBy === null) {
      throw new Error('reason/created_by missing');
    }
    reason.value = 'sem fita para oferta';
    reason.dispatchEvent(new Event('input'));
    createdBy.value = 'analista';
    createdBy.dispatchEvent(new Event('input'));
    harness.fixture.detectChanges();
    dialog.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    const req = harness.controller.expectOne('/api/v1/actions');
    expect(req.request.headers.get('Idempotency-Key')).not.toBeNull();
    req.flush(storedDetail());
    harness.fixture.detectChanges();
    expect(changed).toHaveLength(1);
    // O diálogo fecha (a seção remove) e a listagem segue no estado atual.
    expect(harness.el.querySelector('app-action-dialog')).toBeNull();
    harness.controller.verify();
  });

  it('offers the transition only on planned actions and blocks empty submits', () => {
    const harness = setup([action({ status: 'planned' })]);
    const transitionButton = Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button')).find(
      (button) => button.textContent === 'Transicionar',
    );
    if (transitionButton === undefined) {
      throw new Error('transition button missing on a planned action');
    }
    transitionButton.click();
    harness.fixture.detectChanges();
    // Formulário visível com a versão carregada para o expected_version.
    expect(harness.el.querySelector('.cd-transition-form')?.textContent).toContain('v1');
    const submit = harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]');
    if (submit === undefined || submit === null) {
      throw new Error('transition submit missing');
    }
    // Mutante M-empty-patch: sem status o envio é vazio — o backend rejeita;
    // o form nunca chega a enviar.
    expect(submit.disabled).toBe(true);
    fillTransition(harness, { updatedBy: 'analista' });
    expect(submit.disabled).toBe(true);
    fillTransition(harness, { status: 'done' });
    expect(submit.disabled).toBe(false);
    // done NÃO exige motivo; cancelled/failed exigem.
    fillTransition(harness, { status: 'cancelled' });
    expect(submit.disabled).toBe(true);
    // O rótulo denuncia a exigência e o toque no motivo vazio nomeia o erro.
    harness.el.querySelector<HTMLTextAreaElement>('#td-reason')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#td-reason-err')?.textContent).toContain('exige o motivo');
    expect(harness.el.querySelector('label[for="td-reason"]')?.textContent).toContain('obrigatório');
    // Voltar para done: o motivo vira opcional e o texto digitado é limpo.
    fillTransition(harness, { reason: 'meia frase' });
    fillTransition(harness, { status: 'done' });
    const reasonValue = harness.el.querySelector<HTMLTextAreaElement>('#td-reason');
    expect(reasonValue?.value).toBe('');
    expect(submit.disabled).toBe(false);
    // Cancelar fecha o form sem mutação (nenhum request sai).
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form .cd-dialog-actions .app-btn')?.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-transition-form')).toBeNull();
    harness.controller.verify();
  });

  it('patches the transition with the loaded version and refreshes', () => {
    const harness = setup([action({ status: 'planned' })]);
    const changed: number[] = [];
    harness.fixture.componentInstance.changed.subscribe(() => changed.push(1));
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent === 'Transicionar')
      ?.click();
    harness.fixture.detectChanges();
    fillTransition(harness, { status: 'cancelled', reason: 'cliente pediu pausa', updatedBy: 'analista' });
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]')?.click();
    const req = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.body).toEqual({
      expected_version: 1,
      updated_by: 'analista',
      status: 'cancelled',
      status_reason: 'cliente pediu pausa',
    });
    expect(req.request.headers.get('Idempotency-Key')).not.toBeNull();
    req.flush(storedDetail());
    harness.fixture.detectChanges();
    expect(changed).toHaveLength(1);
    expect(harness.el.querySelector('.cd-transition-form')).toBeNull();
    harness.controller.verify();
  });

  it('releases the submitting gate when the transition form reopens', () => {
    const harness = setup([
      action({ status: 'planned' }),
      action({ id: SECOND_ACTION_ID, status: 'planned', version: 2 }),
    ]);
    // 1ª mutação na ação A: o PATCH sai e o sucesso fecha o form.
    transitionButtons(harness)[0].click();
    harness.fixture.detectChanges();
    fillTransition(harness, { status: 'done', updatedBy: 'analista' });
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]')?.click();
    const first = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    first.flush(storedDetail());
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-transition-form')).toBeNull();
    // Reabre o form para a ação B: o submitting do envio anterior PRECISA
    // estar liberado. Mutante M-submit-stuck: o handler de sucesso não
    // reseta o signal (só o de erro o faz) — reabrir com o sinal preso
    // bloquearia a 2ª mutação da sessão para sempre.
    transitionButtons(harness)[1].click();
    harness.fixture.detectChanges();
    const form = harness.el.querySelector('.cd-transition-form');
    if (form === null) {
      throw new Error('transition form missing for the second action');
    }
    expect(form.textContent).toContain('v2');
    const submit = form.querySelector<HTMLButtonElement>('button[type="submit"]');
    // Preenche válido ANTES de assertar o gate: sem o submitting preso o
    // botão habilita; Mutante M-submit-stuck: o handler de sucesso não
    // reseta o signal (só o de erro o faz) — reabrir com o sinal preso
    // bloquearia a 2ª mutação da sessão para sempre.
    fillTransition(harness, { status: 'done', updatedBy: 'analista' });
    expect(submit?.disabled).toBe(false);
    submit?.click();
    const second = harness.controller.expectOne(`/api/v1/actions/${SECOND_ACTION_ID}`);
    expect(second.request.method).toBe('PATCH');
    expect((second.request.body as { expected_version: number })['expected_version']).toBe(2);
    second.flush(storedDetail());
    harness.fixture.detectChanges();
    harness.controller.verify();
  });

  it('re-fetches the open expander detail after a transition succeeds', () => {
    const harness = setup([action({ status: 'planned' })]);
    // Abre o expander da ação X: o detail inicial só tem a CRIAÇÃO.
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent?.trim() === 'Histórico')
      ?.click();
    harness.fixture.detectChanges();
    const load = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    load.flush(createdOnlyDetail());
    harness.fixture.detectChanges();
    const initial = harness.el.querySelectorAll('.cd-history-grid tbody tr');
    expect(initial).toHaveLength(1);
    expect(initial[0].textContent).not.toContain('Mudança de status');
    // Transiciona a MESMA ação do expander aberto: PATCH com sucesso.
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent === 'Transicionar')
      ?.click();
    harness.fixture.detectChanges();
    fillTransition(harness, { status: 'done', updatedBy: 'analista' });
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]')?.click();
    const patch = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    patch.flush(storedDetail());
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-transition-form')).toBeNull();
    // Mutante M-history-after-transition: um sucesso de transição que deixa
    // o expander aberto com eventos velhos esconde a mudança no append-only
    // — o detail é RE-BUSCADO (expectOne da rota do detail) e o estado novo
    // (status_changed) renderiza.
    const refetch = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    expect(refetch.request.method).toBe('GET');
    refetch.flush(storedDetail());
    harness.fixture.detectChanges();
    const refreshed = harness.el.querySelectorAll('.cd-history-grid tbody tr');
    expect(refreshed).toHaveLength(2);
    expect(refreshed[1].textContent).toContain('Mudança de status');
    expect(refreshed[1].textContent).toContain('status: done');
    harness.controller.verify();
  });

  it('silently refreshes the store on the concurrency 409 so the reopen starts fresh', () => {
    const harness = setup([action({ status: 'planned' })]);
    // O store da feature precisa estar apontando para o cliente: o refresh
    // silencioso re-emite o DETAIL do cliente carregado.
    TestBed.inject(CustomerDetailStore).load('0003-MKNFE');
    harness.controller.expectOne(DETAIL_URL).flush(minimalDetail('0003-MKNFE'));
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent === 'Transicionar')
      ?.click();
    harness.fixture.detectChanges();
    fillTransition(harness, { status: 'done', updatedBy: 'analista' });
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]')?.click();
    const patch = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    patch.flush(
      { error: { code: 'concurrency_conflict', message: 'stale expected_version', request_id: 'req-9' } },
      { status: 409, statusText: 'Conflict' },
    );
    harness.fixture.detectChanges();
    // Mutante M-conflict-refresh: um 409 de concorrência que não recarrega
    // o estado condena o usuário ao loop de 409 — a mensagem da UI promete
    // "feche e reabra para partir da versão atual". O refresh silencioso
    // bate no DETAIL (sem skeleton: o store mantém o render) e entrega a
    // versão nova; o 409 de imaturidade NÃO dispara (twin no outcome spec).
    const refresh = harness.controller.expectOne(DETAIL_URL);
    refresh.flush(minimalDetail('0003-MKNFE'));
    harness.fixture.detectChanges();
    // A página re-renderiza com a versão nova: reabrir e resubmeter parte
    // da versão atual → 200 (o loop de 409 quebra).
    harness.fixture.componentRef.setInput(
      'actions',
      [action({ status: 'planned', version: 2, updated_by: 'outro-analista' })],
    );
    harness.fixture.detectChanges();
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent === 'Transicionar')
      ?.click();
    harness.fixture.detectChanges();
    fillTransition(harness, { status: 'done', updatedBy: 'analista' });
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]')?.click();
    const retry = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    expect((retry.request.body as { expected_version: number })['expected_version']).toBe(2);
    retry.flush(storedDetail());
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-transition-form')).toBeNull();
    harness.controller.verify();
  });

  it('surfaces the concurrency conflict of a stale version in the form', () => {
    const harness = setup([action({ status: 'planned' })]);
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent === 'Transicionar')
      ?.click();
    harness.fixture.detectChanges();
    fillTransition(harness, { status: 'done', updatedBy: 'analista' });
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]')?.click();
    const req = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    req.flush(
      { error: { code: 'concurrency_conflict', message: 'stale expected_version', request_id: 'req-9' } },
      { status: 409, statusText: 'Conflict' },
    );
    harness.fixture.detectChanges();
    const alert = harness.el.querySelector('.cd-transition-form .cd-dialog-error');
    expect(alert?.getAttribute('role')).toBe('alert');
    expect(alert?.textContent).toContain('versão desatualizada');
    expect(alert?.textContent).toContain('req-9');
    // O form segue aberto para reabrir com a versão fresca.
    expect(harness.el.querySelector('.cd-transition-form')).not.toBeNull();
    harness.controller.verify();
  });

  it('guards the submission builders directly (target and body null)', () => {
    const harness = setup([action({ status: 'planned' })]);
    // Sem alvo: o guard do target bloqueia antes de qualquer request.
    harness.fixture.componentInstance.submitTransition();
    harness.controller.verify();
    // Com alvo e form vazio: o builder recusa o patch sem campo mutável.
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent === 'Transicionar')
      ?.click();
    harness.fixture.detectChanges();
    harness.fixture.componentInstance.submitTransition();
    harness.controller.verify();
    // Só autor preenchido, status vazio: mesmo assim nenhum patch sai —
    // Mutante M-empty-patch: um builder que inventa status ('done') para o
    // campo ausente envia um patch que o analista não escolheu.
    fillTransition(harness, { updatedBy: 'analista' });
    harness.fixture.componentInstance.submitTransition();
    harness.controller.verify();
  });

  it('shows live transition errors after touch and the in-flight status', () => {
    const harness = setup([action({ status: 'planned' })]);
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent === 'Transicionar')
      ?.click();
    harness.fixture.detectChanges();
    // Touch no status vazio e no autor vazio: erros ao vivo nomeados.
    harness.el.querySelector<HTMLSelectElement>('#td-status')?.dispatchEvent(new Event('blur'));
    harness.el.querySelector<HTMLInputElement>('#td-updated-by')?.dispatchEvent(new Event('blur'));
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('#td-status-err')?.textContent).toContain('Escolha o novo status');
    expect(harness.el.querySelector('#td-updated-by-err')?.textContent).toContain('Informe o autor');
    fillTransition(harness, { status: 'done', updatedBy: 'analista' });
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]')?.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-transition-form [aria-live="polite"]')?.textContent).toContain(
      'Transicionando a ação',
    );
    const req = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    req.flush(storedDetail());
    harness.controller.verify();
  });

  it('normalizes a non-envelope patch failure to the fallback message', () => {
    const harness = setup(
      [action({ status: 'planned' })],
      [],
      [
        {
          provide: CustomerDetailService,
          useValue: {
            patchAction: (): Observable<never> => throwError(() => new TypeError('client bug')),
            getAction: (): Observable<never> => throwError(() => new TypeError('stop')),
          },
        },
      ],
    );
    Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button'))
      .find((button) => button.textContent === 'Transicionar')
      ?.click();
    harness.fixture.detectChanges();
    fillTransition(harness, { status: 'done', updatedBy: 'analista' });
    harness.el.querySelector<HTMLButtonElement>('.cd-transition-form button[type="submit"]')?.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-transition-form .cd-dialog-error')?.textContent).toContain(
      'Falha ao transicionar a ação',
    );
    expect(harness.el.querySelector('.cd-transition-form .cd-dialog-error')?.textContent).toContain('client bug');
    harness.controller.verify();
  });

  it('loads and renders the append-only history oldest first', () => {
    const harness = setup([action()]);
    const toggle = Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button')).find(
      (button) => button.textContent?.trim() === 'Histórico',
    );
    if (toggle === undefined) {
      throw new Error('history toggle missing');
    }
    toggle.click();
    harness.fixture.detectChanges();
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(harness.el.querySelector('.cd-action-history')?.textContent).toContain('Carregando histórico');
    const req = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    req.flush(storedDetail());
    harness.fixture.detectChanges();
    const rows = harness.el.querySelectorAll('.cd-history-grid tbody tr');
    expect(rows).toHaveLength(2);
    // Oldest first: o created vem antes do status_changed (contrato GET).
    expect(rows[0].textContent).toContain('Criação');
    expect(rows[1].textContent).toContain('Mudança de status');
    expect(rows[0].textContent).toContain('decision: direct');
    expect(rows[1].textContent).toContain('status: done');
    // D6: o uuid interno do cliente nunca aparece.
    expect(harness.el.querySelector('.cd-action-history')?.textContent).not.toContain('c0000000');
    // Toggling closed esconde e cancela nada (estado limpo).
    toggle.click();
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-action-history')).toBeNull();
    harness.controller.verify();
  });

  it('discards a late history answer for an already-closed expander', () => {
    const harness = setup([action()]);
    const toggle = Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button')).find(
      (button) => button.textContent?.trim() === 'Histórico',
    );
    if (toggle === undefined) {
      throw new Error('history toggle missing');
    }
    toggle.click();
    harness.fixture.detectChanges();
    toggle.click();
    harness.fixture.detectChanges();
    const req = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    req.flush(storedDetail());
    harness.fixture.detectChanges();
    // Mutante M-history-stale: renderizar a resposta atrasada reabre o
    // expander fechado (a guarda descarta).
    expect(harness.el.querySelector('.cd-action-history')).toBeNull();
    harness.controller.verify();
  });

  it('answers a history failure honestly and stays open', () => {
    const harness = setup([action()]);
    const toggle = Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button')).find(
      (button) => button.textContent?.trim() === 'Histórico',
    );
    if (toggle === undefined) {
      throw new Error('history toggle missing');
    }
    toggle.click();
    harness.fixture.detectChanges();
    const req = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    req.flush(
      { error: { code: 'action_not_found', message: 'gone', request_id: 'req-3' } },
      { status: 404, statusText: 'Not Found' },
    );
    harness.fixture.detectChanges();
    expect(harness.el.querySelector('.cd-action-history')?.textContent).toContain(
      'Não foi possível carregar o histórico',
    );
    // O toggle segue aberto (o erro substitui a carga, não o expander).
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    harness.controller.verify();
  });

  it('discards a late history ERROR for an already-closed expander', () => {
    const harness = setup([action()]);
    const toggle = Array.from(harness.el.querySelectorAll<HTMLButtonElement>('button')).find(
      (button) => button.textContent?.trim() === 'Histórico',
    );
    if (toggle === undefined) {
      throw new Error('history toggle missing');
    }
    toggle.click();
    harness.fixture.detectChanges();
    toggle.click();
    harness.fixture.detectChanges();
    const req = harness.controller.expectOne(`/api/v1/actions/${ACTION_ID}`);
    req.error(new ProgressEvent('error'));
    harness.fixture.detectChanges();
    // Mutante M-history-stale-error: aplicar o erro atrasado abriria um
    // expander fechado — a guarda descarta.
    expect(harness.el.querySelector('.cd-action-history')).toBeNull();
    harness.controller.verify();
  });
});
