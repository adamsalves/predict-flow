import type { components } from '../../../types/api-schema';

type ActionDecision = components['schemas']['ActionDecision'];
type ActionStatus = components['schemas']['ActionStatus'];
type ActionType = components['schemas']['ActionType'];
type JsonValue = components['schemas']['JsonValue'];
type RetentionActionCreateRequest = components['schemas']['RetentionActionCreateRequest'];
type RetentionActionPatchRequest = components['schemas']['RetentionActionPatchRequest'];
type OutcomePatchRequest = components['schemas']['OutcomePatchRequest'];

/**
 * Pure helpers of the mutation loop (issue #25 PR 2): they mirror the
 * backend model validator (backend/app/schemas/retention_action.py,
 * RetentionActionCreateRequest) so a form shaped by these rules can never
 * reach the 422s the validator produces. Nothing here invents data — the
 * builders only forward non-empty values (D13) and the conditional rules
 * are the single client-side mirror of the decision CHECKs.
 */

/** The conditional field rules a decision drives (backend validator mirror). */
export interface DecisionRules {
  /** direct/accepted/adjusted carry a live action (action_type + owner). */
  executable: boolean;
  /** The decision must cite the suggestion pair (accepted/adjusted). */
  requiresSuggestion: boolean;
  /** The decision must carry a reason (rejected). */
  requiresReason: boolean;
  /** The decision may pair a suggestion (everything except direct). */
  allowsSuggestion: boolean;
  /** The decision may carry action_type + owner (executable only). */
  allowsAction: boolean;
}

/** The rules of one decision — the client-side mirror of the model validator. */
export function decisionRules(decision: ActionDecision | ''): DecisionRules {
  switch (decision) {
    case 'direct':
      return {
        executable: true,
        requiresSuggestion: false,
        requiresReason: false,
        allowsSuggestion: false,
        allowsAction: true,
      };
    case 'accepted':
    case 'adjusted':
      return {
        executable: true,
        requiresSuggestion: true,
        requiresReason: false,
        allowsSuggestion: true,
        allowsAction: true,
      };
    case 'rejected':
      return {
        executable: false,
        requiresSuggestion: false,
        requiresReason: true,
        allowsSuggestion: true,
        allowsAction: false,
      };
    case 'manual_review':
      return {
        executable: false,
        requiresSuggestion: false,
        requiresReason: false,
        allowsSuggestion: true,
        allowsAction: false,
      };
    default:
      // No decision chosen yet: nothing conditional is collectable.
      return {
        executable: false,
        requiresSuggestion: false,
        requiresReason: false,
        allowsSuggestion: false,
        allowsAction: false,
      };
  }
}

/** The value shape of the action-create form (raw control values). */
export interface ActionFormValue {
  prediction_id: string;
  decision: ActionDecision | '';
  decision_reason: string;
  suggestion_source: string;
  suggested_action_type: ActionType | '';
  action_type: ActionType | '';
  owner: string;
  /** datetime-local raw value ('' = absent). */
  sla_due_at: string;
  eligibility: string;
  /** D6: estimated_cost travels and is sent as pure text. */
  estimated_cost: string;
  notes: string;
  created_by: string;
}

/** The value shape of the action-transition form (raw control values). */
export interface TransitionFormValue {
  status: ActionStatus | '';
  status_reason: string;
  updated_by: string;
}

/** The value shape of the outcome form (raw control values). */
export interface OutcomeFormValue {
  actual_churn: boolean | '';
  /** datetime-local raw value ('' = absent). */
  observed_at: string;
  recorded_by: string;
}

/**
 * Converts a native `datetime-local` value into an ISO-8601 instant with an
 * explicit UTC offset (the backend rejects naive datetimes): the browser
 * parses the value in the local timezone and `toISOString()` states UTC.
 * '' (untouched optional field) stays absent.
 */
export function utcFromLocal(value: string): string | null {
  return value === '' ? null : new Date(value).toISOString();
}

/** Non-empty after trim, or absent: '' and whitespace are the same as unset. */
function text(value: string | undefined): string | null {
  const trimmed = value?.trim();
  return trimmed === undefined || trimmed === '' ? null : trimmed;
}

/**
 * Fresh idempotency key per submission (D3, ADR-0014): a uuid per call —
 * never reused, so a retry after a failure never replays a lost decision.
 */
export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

/**
 * The group-level validator of the optional suggestion pair: the backend
 * model makes a one-legged suggestion unrepresentable (the pair travels
 * together or not at all), so a half-filled optional pair blocks the form
 * instead of being silently dropped or 422'd.
 */
export const suggestionPairValidator = (value: {
  suggestion_source?: string | null;
  suggested_action_type?: ActionType | '' | null;
}): { suggestion_incomplete: true } | null => {
  const hasSource = (value.suggestion_source ?? '').trim() !== '';
  const hasType = value.suggested_action_type !== '' && value.suggested_action_type !== null && value.suggested_action_type !== undefined;
  if (hasSource !== hasType) {
    return { suggestion_incomplete: true };
  }
  return null;
};

/**
 * Builds the POST /api/v1/actions body from the form value — omitting every
 * field the analyst left empty (omitted ≠ sent as null) and null when a
 * required core member is missing (the disabled submit never calls it with
 * an invalid value; the guard keeps the builder honest on its own).
 */
export function buildActionCreateRequest(
  value: Partial<ActionFormValue>,
): RetentionActionCreateRequest | null {
  const decision = value['decision'];
  const predictionId = text(value['prediction_id']);
  const createdBy = text(value['created_by']);
  if (decision === undefined || decision === '' || predictionId === null || createdBy === null) {
    return null;
  }
  const rules = decisionRules(decision);
  const suggestionSource = text(value['suggestion_source']);
  const suggestionType = value['suggested_action_type'];
  const suggestion =
    rules.allowsSuggestion && suggestionSource !== null && suggestionType !== undefined && suggestionType !== ''
      ? { source: suggestionSource, suggested_action_type: suggestionType }
      : null;
  const slaDueAt = utcFromLocal(value['sla_due_at'] ?? '');
  const request: RetentionActionCreateRequest = {
    prediction_id: predictionId,
    decision,
    created_by: createdBy,
  };
  const reason = text(value['decision_reason']);
  if (reason !== null) {
    request['decision_reason'] = reason;
  }
  if (suggestion !== null) {
    request['suggestion'] = suggestion;
  }
  const actionType = value['action_type'];
  if (rules.allowsAction && actionType !== undefined && actionType !== '') {
    request['action_type'] = actionType;
  }
  const owner = text(value['owner']);
  if (rules.allowsAction && owner !== null) {
    request['owner'] = owner;
  }
  if (slaDueAt !== null) {
    request['sla_due_at'] = slaDueAt;
  }
  const eligibility = text(value['eligibility']);
  if (eligibility !== null) {
    request['eligibility'] = eligibility;
  }
  const estimatedCost = text(value['estimated_cost']);
  if (estimatedCost !== null) {
    request['estimated_cost'] = estimatedCost;
  }
  const notes = text(value['notes']);
  if (notes !== null) {
    request['notes'] = notes;
  }
  return request;
}

/**
 * Builds the PATCH /api/v1/actions/{id} body of one lifecycle transition:
 * expected_version comes from the loaded state (optimistic concurrency) and
 * the body never ships without a mutable field (status is required here —
 * the backend rejects a patch of context fields alone).
 */
export function buildActionPatchRequest(
  value: Partial<TransitionFormValue>,
  expectedVersion: number,
): RetentionActionPatchRequest | null {
  const status = value['status'];
  const updatedBy = text(value['updated_by']);
  if (status === undefined || status === '' || updatedBy === null) {
    return null;
  }
  const request: RetentionActionPatchRequest = {
    expected_version: expectedVersion,
    updated_by: updatedBy,
    status,
  };
  const reason = text(value['status_reason']);
  if (reason !== null) {
    request['status_reason'] = reason;
  }
  return request;
}

/**
 * Builds the PATCH /api/v1/predictions/{id}/outcome body: actual_churn and
 * recorded_by required, observed_at optional (datetime-local → UTC offset).
 */
export function buildOutcomeRequest(
  value: Partial<OutcomeFormValue>,
  expectedVersion: number,
): OutcomePatchRequest | null {
  const churn = value['actual_churn'];
  const recordedBy = text(value['recorded_by']);
  if (typeof churn !== 'boolean' || recordedBy === null) {
    return null;
  }
  const request: OutcomePatchRequest = {
    actual_churn: churn,
    expected_version: expectedVersion,
    recorded_by: recordedBy,
  };
  const observedAt = utcFromLocal(value['observed_at'] ?? '');
  if (observedAt !== null) {
    request['observed_at'] = observedAt;
  }
  return request;
}

/**
 * pt-BR explanation of the named mutation errors the UI surfaces (null = the
 * envelope message alone is shown). The immaturity explanation names the
 * window the analyst is hitting, not just the code.
 */
export function mutationErrorExplanation(code: string): string | null {
  switch (code) {
    case 'outcome_window_not_mature':
      return "Um 'não churn' prospectivo só é registrado depois que a janela de observação termina (a base exige a janela madura). Registre o churn observado ou aguarde o fim da janela.";
    case 'concurrency_conflict':
      return 'O registro mudou desde o carregamento (versão desatualizada). Feche o formulário e reabra para partir da versão atual.';
    case 'idempotency_conflict':
      return 'A chave de idempotência já foi usada com outro payload. Tente enviar novamente — uma chave nova é gerada a cada envio.';
    case 'action_not_editable':
      return 'A ação está fechada (concluída, cancelada, falhou ou rejeitada) e não aceita mais transições.';
    case 'prediction_not_actionable':
      return 'A predição alvo não aceita ações (não está ligada a um cliente).';
    default:
      return null;
  }
}

/** One audited payload value rendered honestly (D13): the payload speaks. */
export function payloadValueText(value: JsonValue): string {
  if (value === null) {
    return '—';
  }
  if (typeof value === 'string') {
    return value;
  }
  if (typeof value === 'boolean') {
    return value ? 'sim' : 'não';
  }
  if (typeof value === 'number') {
    return String(value);
  }
  // Arrays and nested objects (the from/to pairs of an updated event) render
  // as JSON: no invented prose over audited data.
  return JSON.stringify(value);
}

/** The full pt-BR text of one mutation failure: explanation + envelope + id. */
export function describeMutationFailure(failure: {
  code: string;
  message: string;
  requestId: string | null;
}): string {
  const explanation = mutationErrorExplanation(failure.code);
  const parts = explanation === null ? [`${failure.message} (código ${failure.code})`] : [explanation, `${failure.message} (código ${failure.code})`];
  if (failure.requestId !== null) {
    parts.push(`request_id ${failure.requestId}`);
  }
  return parts.join(' — ');
}
