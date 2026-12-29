import type { components } from '../../../types/api-schema';

import {
  ActionFormValue,
  buildActionCreateRequest,
  buildActionPatchRequest,
  buildOutcomeRequest,
  decisionRules,
  describeMutationFailure,
  mutationErrorExplanation,
  newIdempotencyKey,
  OutcomeFormValue,
  payloadValueText,
  suggestionPairValidator,
  TransitionFormValue,
  utcFromLocal,
} from './actions.helpers';

type ActionDecision = components['schemas']['ActionDecision'];

/** A full valid create-form value (decision-switched specs override it). */
function formValue(decision: ActionDecision | ''): ActionFormValue {
  return {
    prediction_id: '3709131b-0dbd-48b8-8a2b-6895a67ae559',
    decision,
    decision_reason: 'cliente sinalizou cancelamento',
    suggestion_source: 'sandbox',
    suggested_action_type: 'offer_discount',
    action_type: 'call',
    owner: 'analista',
    sla_due_at: '2026-12-20T10:30',
    eligibility: 'contrato elegível',
    estimated_cost: '89.50',
    notes: 'nota interna',
    created_by: 'analista',
  };
}

describe('decisionRules (espelho do model validator do backend)', () => {
  it('demanda ação + sugestão citada para accepted/adjusted e nunca sugestão para direct', () => {
    // Mutante M-rules-executable: remover requiresAction/allowsAction faz
    // accepted aceitar body sem action_type (422 no backend).
    expect(decisionRules('direct')).toEqual({
      executable: true,
      requiresSuggestion: false,
      requiresReason: false,
      allowsSuggestion: false,
      allowsAction: true,
    });
    expect(decisionRules('accepted')).toEqual({
      executable: true,
      requiresSuggestion: true,
      requiresReason: false,
      allowsSuggestion: true,
      allowsAction: true,
    });
    expect(decisionRules('adjusted')).toEqual(decisionRules('accepted'));
  });

  it('exige motivo no rejected, permite fallback no manual_review e bloqueia tudo sem decisão', () => {
    expect(decisionRules('rejected')).toEqual({
      executable: false,
      requiresSuggestion: false,
      requiresReason: true,
      allowsSuggestion: true,
      allowsAction: false,
    });
    expect(decisionRules('manual_review')).toEqual({
      executable: false,
      requiresSuggestion: false,
      requiresReason: false,
      allowsSuggestion: true,
      allowsAction: false,
    });
    // Mutante M-rules-empty: o default liberar campos coleta body inválido.
    expect(decisionRules('')).toEqual({
      executable: false,
      requiresSuggestion: false,
      requiresReason: false,
      allowsSuggestion: false,
      allowsAction: false,
    });
  });
});

describe('utcFromLocal (datetime-local → ISO com offset UTC explícito)', () => {
  it('converte mantendo o instante e afirma o offset UTC', () => {
    const iso = utcFromLocal('2026-12-20T10:30');
    if (iso === null) {
      throw new Error('conversion unexpectedly empty');
    }
    expect(iso.endsWith('Z')).toBe(true);
    // TZ-independent: o instante convertido é o mesmo que o navegador lê.
    expect(new Date(iso).getTime()).toBe(new Date('2026-12-20T10:30').getTime());
  });

  it('mantém campo opcional vazio como ausente (null, nunca meia-noite)', () => {
    expect(utcFromLocal('')).toBeNull();
  });
});

describe('newIdempotencyKey (D3: chave nova por envio)', () => {
  it('gera um uuid e nunca repete entre envios', () => {
    const first = newIdempotencyKey();
    const second = newIdempotencyKey();
    expect(first).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
    expect(second).not.toBe(first);
  });
});

describe('suggestionPairValidator (o par via junto ou não vai)', () => {
  it('aceita o par completo e a ausência dos dois', () => {
    expect(suggestionPairValidator({ suggestion_source: 'sandbox', suggested_action_type: 'call' })).toBeNull();
    expect(suggestionPairValidator({ suggestion_source: null, suggested_action_type: '' })).toBeNull();
  });

  it('bloqueia a sugestão de uma perna (só fonte ou só tipo)', () => {
    // Mutante M-pair-half: aceitar meia sugestão envia body que o backend
    // 422 no validator do par.
    expect(suggestionPairValidator({ suggestion_source: 'sandbox', suggested_action_type: '' })).toEqual({
      suggestion_incomplete: true,
    });
    expect(suggestionPairValidator({ suggestion_source: null, suggested_action_type: 'call' })).toEqual({
      suggestion_incomplete: true,
    });
  });
});

describe('buildActionCreateRequest', () => {
  it('monta o body executável completo (direct) com custo/notas/SLA', () => {
    const request = buildActionCreateRequest(formValue('direct'));
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['prediction_id']).toBe('3709131b-0dbd-48b8-8a2b-6895a67ae559');
    expect(request['decision']).toBe('direct');
    expect(request['created_by']).toBe('analista');
    expect(request['action_type']).toBe('call');
    expect(request['owner']).toBe('analista');
    // direct NUNCA cita sugestão mesmo com os campos preenchidos.
    expect(request['suggestion']).toBeUndefined();
    expect(request['decision_reason']).toBe('cliente sinalizou cancelamento');
    expect(request['eligibility']).toBe('contrato elegível');
    // D6: o custo vai como o TEXTO digitado.
    expect(request['estimated_cost']).toBe('89.50');
    expect(request['notes']).toBe('nota interna');
    const sla = request['sla_due_at'];
    if (sla === undefined || sla === null) {
      throw new Error('sla_due_at missing');
    }
    expect(sla.endsWith('Z')).toBe(true);
  });

  it('exige a sugestão citada em accepted e omite o par incompleto', () => {
    const request = buildActionCreateRequest(formValue('accepted'));
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['suggestion']).toEqual({ source: 'sandbox', suggested_action_type: 'offer_discount' });
    expect(request['action_type']).toBe('call');
  });

  it('monta rejected com motivo e sem action/owner, mesmo com os campos preenchidos', () => {
    const request = buildActionCreateRequest(formValue('rejected'));
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['decision_reason']).toBe('cliente sinalizou cancelamento');
    expect(request['action_type']).toBeUndefined();
    expect(request['owner']).toBeUndefined();
    expect(request['suggestion']).toEqual({ source: 'sandbox', suggested_action_type: 'offer_discount' });
  });

  it('monta manual_review sem motivo nem action', () => {
    const value = formValue('manual_review');
    value['decision_reason'] = '';
    const request = buildActionCreateRequest(value);
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['decision_reason']).toBeUndefined();
    expect(request['action_type']).toBeUndefined();
    expect(request['suggestion']).toEqual({ source: 'sandbox', suggested_action_type: 'offer_discount' });
  });

  it('omite cada campo opcional vazio (omitido ≠ null) e trima espaços', () => {
    const value = formValue('direct');
    value['decision_reason'] = '  ';
    value['eligibility'] = '';
    value['notes'] = '';
    value['estimated_cost'] = '';
    value['suggestion_source'] = '';
    value['suggested_action_type'] = '';
    value['sla_due_at'] = '';
    const request = buildActionCreateRequest(value);
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['decision_reason']).toBeUndefined();
    expect(request['eligibility']).toBeUndefined();
    expect(request['notes']).toBeUndefined();
    expect(request['estimated_cost']).toBeUndefined();
    expect(request['suggestion']).toBeUndefined();
    expect(request['sla_due_at']).toBeUndefined();
  });

  it('devolve null quando falta membro obrigatório (decisão, alvo ou autor)', () => {
    // Mutante M-build-null: devolver body parcial sem os obrigatórios envia
    // 422 — o guard é a linha que bloqueia o envio.
    expect(buildActionCreateRequest({})).toBeNull();
    expect(buildActionCreateRequest({ ...formValue('direct'), prediction_id: '' })).toBeNull();
    expect(buildActionCreateRequest({ ...formValue('direct'), created_by: ' ' })).toBeNull();
  });

  it('trata chaves ausentes do Partial como ausentes (disabled omite o campo)', () => {
    // O form desabilitado OMITE a chave: o ?? "" cobre o valor ausente.
    const request = buildActionCreateRequest({
      prediction_id: '3709131b-0dbd-48b8-8a2b-6895a67ae559',
      decision: 'direct',
      created_by: 'analista',
    });
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['sla_due_at']).toBeUndefined();
    const outcome = buildOutcomeRequest({ actual_churn: false, recorded_by: 'analista' }, 1);
    if (outcome === null) {
      throw new Error('valid value built null');
    }
    expect(outcome['observed_at']).toBeUndefined();
  });
});

describe('buildActionPatchRequest (transição de ciclo de vida)', () => {
  it('monta o patch com expected_version do estado carregado e motivo quando existe', () => {
    const value: TransitionFormValue = { status: 'done', status_reason: '  ', updated_by: 'analista' };
    const request = buildActionPatchRequest(value, 3);
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['expected_version']).toBe(3);
    expect(request['updated_by']).toBe('analista');
    expect(request['status']).toBe('done');
    // Motivo em branco fica omitido (nunca string vazia).
    expect(request['status_reason']).toBeUndefined();
  });

  it('envia o status_reason preenchido junto do status', () => {
    const request = buildActionPatchRequest({ status: 'cancelled', status_reason: 'cliente desistiu', updated_by: 'a' }, 1);
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['status_reason']).toBe('cliente desistiu');
  });

  it('devolve null sem status ou sem autor (patch vazio é rejeitado pelo backend)', () => {
    expect(buildActionPatchRequest({}, 0)).toBeNull();
    expect(buildActionPatchRequest({ status: 'done' }, 0)).toBeNull();
  });
});

describe('buildOutcomeRequest', () => {
  it('monta o patch de outcome com o expected_version da predição carregada', () => {
    const value: OutcomeFormValue = { actual_churn: true, observed_at: '2026-12-20T08:00', recorded_by: 'analista' };
    const request = buildOutcomeRequest(value, 2);
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['actual_churn']).toBe(true);
    expect(request['expected_version']).toBe(2);
    expect(request['recorded_by']).toBe('analista');
    const observed = request['observed_at'];
    if (observed === undefined || observed === null) {
      throw new Error('observed_at missing');
    }
    expect(observed.endsWith('Z')).toBe(true);
  });

  it('omite observed_at ausente e devolve null sem polaridade ou autor', () => {
    const withoutObservation: OutcomeFormValue = { actual_churn: false, observed_at: '', recorded_by: 'analista' };
    const request = buildOutcomeRequest(withoutObservation, 0);
    if (request === null) {
      throw new Error('valid value built null');
    }
    expect(request['actual_churn']).toBe(false);
    expect(request['observed_at']).toBeUndefined();
    // A polaridade é uma escolha explícita: sem ela o envio não existe.
    expect(buildOutcomeRequest({ actual_churn: '', observed_at: '', recorded_by: 'a' }, 0)).toBeNull();
    expect(buildOutcomeRequest({ actual_churn: true, observed_at: '', recorded_by: ' ' }, 0)).toBeNull();
  });
});

describe('mutationErrorExplanation (surfacing honesto dos erros nomeados)', () => {
  it('explica a imaturidade da janela e os conflitos nomeados', () => {
    // Mutante M-explain: apagar a explicação da imaturidade deixa o 409
    // surfaciar sem o porquê na UI.
    expect(mutationErrorExplanation('outcome_window_not_mature')).toContain('janela de observação');
    expect(mutationErrorExplanation('concurrency_conflict')).toContain('versão desatualizada');
    expect(mutationErrorExplanation('idempotency_conflict')).toContain('chave nova');
    expect(mutationErrorExplanation('action_not_editable')).toContain('não aceita mais transições');
    expect(mutationErrorExplanation('prediction_not_actionable')).toContain('não aceita ações');
  });

  it('deixa o envelope falar sozinho nos códigos desconhecidos', () => {
    expect(mutationErrorExplanation('action_payload_too_large')).toBeNull();
  });
});

describe('payloadValueText + describeMutationFailure (payload auditado e falha)', () => {
  it('renderiza cada tipo de valor do payload honestamente (D13)', () => {
    expect(payloadValueText(null)).toBe('—');
    expect(payloadValueText('texto')).toBe('texto');
    expect(payloadValueText(true)).toBe('sim');
    expect(payloadValueText(false)).toBe('não');
    expect(payloadValueText(12)).toBe('12');
    // Mutante M-payload-json: estruturas (pares from/to) viram JSON — nunca
    // prosa inventada sobre dados auditados.
    expect(payloadValueText({ from: 'planned', to: 'done' })).toBe('{"from":"planned","to":"done"}');
    expect(payloadValueText(['a', 1])).toBe('["a",1]');
  });

  it('formata a falha mutável: explicação + envelope + request_id', () => {
    const named = describeMutationFailure({
      code: 'outcome_window_not_mature',
      message: 'prospective negative outcome requires a mature outcome window',
      requestId: 'req-1',
    });
    expect(named).toContain('janela de observação termina');
    expect(named).toContain('requires a mature outcome window (código outcome_window_not_mature)');
    expect(named).toContain('request_id req-1');
    // Código desconhecido: só o envelope + código; sem request_id some a fila.
    expect(describeMutationFailure({ code: 'weird', message: 'boom', requestId: null })).toBe('boom (código weird)');
  });
});
