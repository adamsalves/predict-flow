import { TestBed } from '@angular/core/testing';

import type { components } from '../../../../types/api-schema';
import { ActionsSection } from './actions-section';

type RetentionActionSummary = components['schemas']['RetentionActionSummary'];

const PREDICTION_ID = '3709131b-0dbd-48b8-8a2b-6895a67ae559';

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
    id: 'ff1654c5-9e58-4e3f-9fab-442628c58a3f',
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

function setup(actions: RetentionActionSummary[]): { el: HTMLElement } {
  TestBed.configureTestingModule({ imports: [ActionsSection] });
  const fixture = TestBed.createComponent(ActionsSection);
  fixture.componentRef.setInput('actions', actions);
  fixture.detectChanges();
  return { el: fixture.nativeElement as HTMLElement };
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
