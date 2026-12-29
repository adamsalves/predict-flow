import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import type { components } from '../../../types/api-schema';
import { apiErrorInterceptor } from '../../core/api-error-interceptor';
import { ApiError } from '../../core/api-error';
import {
  ACTIONS_LIMIT,
  CustomerDetailService,
  PredictionPageQuery,
  TIMELINE_PAGE_SIZE,
} from './customer-detail.service';

type CustomerDetail = components['schemas']['CustomerDetail'];
type PredictionPage = components['schemas']['Page_PredictionSummary_'];
type PredictionSummary = components['schemas']['PredictionSummary'];
type RetentionActionDetail = components['schemas']['RetentionActionDetail'];
type RetentionActionCreateRequest = components['schemas']['RetentionActionCreateRequest'];
type RetentionActionPatchRequest = components['schemas']['RetentionActionPatchRequest'];
type OutcomePatchRequest = components['schemas']['OutcomePatchRequest'];

/** Asserts the normalized error shape without `any` or unchecked casts. */
function expectApiError(value: unknown): ApiError {
  if (!(value instanceof ApiError)) {
    throw new Error(`expected ApiError, received: ${String(value)}`);
  }
  return value;
}

/** Minimal typed detail: sections exist, only the profile is populated. */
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

function minimalPage(items: PredictionPage['items']): PredictionPage {
  return { items, total: items.length, limit: TIMELINE_PAGE_SIZE, offset: 0 };
}

/** Typed action detail with one created event (the fixture of the mutations). */
function createDetail(): RetentionActionDetail {
  return {
    id: 'ff1654c5-9e58-4e3f-9fab-442628c58a3f',
    prediction_id: '3709131b-0dbd-48b8-8a2b-6895a67ae559',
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
        payload: { decision: 'direct', status: 'planned' },
        actor: 'analista',
        created_at: '2026-12-20T10:00:00.000000Z',
      },
    ],
  };
}

/** Typed prediction summary fixture (the outcome patch answer). */
function minimalSummary(predictionId: string): PredictionSummary {
  return {
    prediction_id: predictionId,
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'prospective',
    score_at: '2026-12-20T09:30:00.000000Z',
    churn_probability: 0.712,
    decision_threshold: 0.34,
    risk_band: 'high',
    is_current: true,
    outcome: {
      actual_churn: true,
      outcome_origin: 'prospective',
      outcome_recorded_by: 'analista',
      outcome_observed_at: null,
      outcome_recorded_at: '2026-12-20T10:00:00.000000Z',
      outcome_updated_at: null,
      censored_at: null,
      outcome_version: 1,
    },
  };
}

describe('CustomerDetailService', () => {
  let service: CustomerDetailService;
  let controller: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(withInterceptors([apiErrorInterceptor])), provideHttpClientTesting()],
    });
    service = TestBed.inject(CustomerDetailService);
    controller = TestBed.inject(HttpTestingController);
  });

  it('GETs the 360 detail with the explicit window params', () => {
    let received: CustomerDetail | null = null;
    service
      .getCustomer('0003-MKNFE', { timelineLimit: TIMELINE_PAGE_SIZE, actionsLimit: ACTIONS_LIMIT })
      .subscribe((detail) => (received = detail));
    const req = controller.expectOne(
      '/api/v1/customers/0003-MKNFE?timeline_limit=10&actions_limit=10',
    );
    expect(req.request.method).toBe('GET');
    const payload = minimalDetail('0003-MKNFE');
    req.flush(payload);
    expect(received).toEqual(payload);
  });

  it('URL-encodes the customer id in the path', () => {
    service
      .getCustomer('a b/c?d', { timelineLimit: 5, actionsLimit: 5 })
      .subscribe(() => undefined);
    const req = controller.expectOne('/api/v1/customers/a%20b%2Fc%3Fd?timeline_limit=5&actions_limit=5');
    expect(req.request.method).toBe('GET');
    req.flush(minimalDetail('a b/c?d'));
  });

  it('propagates the ApiError of a 404 (customer_not_found envelope)', () => {
    let received: unknown = null;
    service
      .getCustomer('unknown', { timelineLimit: TIMELINE_PAGE_SIZE, actionsLimit: ACTIONS_LIMIT })
      .subscribe({ error: (error: unknown) => (received = error) });
    const req = controller.expectOne('/api/v1/customers/unknown?timeline_limit=10&actions_limit=10');
    req.flush(
      { error: { code: 'customer_not_found', message: 'Cliente não encontrado.', request_id: 'req-1' } },
      { status: 404, statusText: 'Not Found' },
    );
    expect(received instanceof ApiError).toBe(true);
    const apiError = expectApiError(received);
    expect(apiError.code).toBe('customer_not_found');
    expect(apiError.requestId).toBe('req-1');
  });

  it('GETs one origin page of the history with every query explicit', () => {
    let received: PredictionPage | null = null;
    const query: PredictionPageQuery = {
      customer_id_ext: 'cust-live-1',
      origin: 'historical_test',
      limit: TIMELINE_PAGE_SIZE,
      offset: 10,
    };
    service.listPredictions(query).subscribe((page) => (received = page));
    const req = controller.expectOne(
      '/api/v1/predictions?customer_id_ext=cust-live-1&origin=historical_test&limit=10&offset=10',
    );
    expect(req.request.method).toBe('GET');
    const payload = minimalPage([]);
    req.flush(payload);
    expect(received).toEqual(payload);
  });

  it('keeps window sizes out of the caller when constants are used', () => {
    expect(TIMELINE_PAGE_SIZE).toBe(10);
    expect(ACTIONS_LIMIT).toBe(10);
  });
});

describe('CustomerDetailService (mutações, issue #25 PR 2)', () => {
  let service: CustomerDetailService;
  let controller: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(withInterceptors([])), provideHttpClientTesting()],
    });
    service = TestBed.inject(CustomerDetailService);
    controller = TestBed.inject(HttpTestingController);
  });

  it('POSTs the action create with the per-submission Idempotency-Key', () => {
    let received: RetentionActionDetail | null = null;
    const body: RetentionActionCreateRequest = {
      prediction_id: '3709131b-0dbd-48b8-8a2b-6895a67ae559',
      decision: 'direct',
      action_type: 'call',
      owner: 'analista',
      created_by: 'analista',
    };
    service.createAction(body, 'key-create-1').subscribe((detail) => (received = detail));
    const req = controller.expectOne('/api/v1/actions');
    expect(req.request.method).toBe('POST');
    // Mutante M-svc-key: um header ausente quebra a idempotência (ADR-0014).
    expect(req.request.headers.get('Idempotency-Key')).toBe('key-create-1');
    expect(req.request.body).toEqual(body);
    req.flush(createDetail());
    expect(received).toEqual(createDetail());
  });

  it('PATCHes the action with the loaded expected_version', () => {
    let received: RetentionActionDetail | null = null;
    const body: RetentionActionPatchRequest = {
      expected_version: 0,
      updated_by: 'analista',
      status: 'done',
    };
    const id = 'ff1654c5-9e58-4e3f-9fab-442628c58a3f';
    service.patchAction(id, body, 'key-patch-1').subscribe((detail) => (received = detail));
    const req = controller.expectOne(`/api/v1/actions/${id}`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.headers.get('Idempotency-Key')).toBe('key-patch-1');
    expect(req.request.body).toEqual(body);
    req.flush(createDetail());
    expect(received).toEqual(createDetail());
  });

  it('GETs the action detail with its event history', () => {
    let received: RetentionActionDetail | null = null;
    const id = 'ff1654c5-9e58-4e3f-9fab-442628c58a3f';
    service.getAction(id).subscribe((detail) => (received = detail));
    const req = controller.expectOne(`/api/v1/actions/${id}`);
    expect(req.request.method).toBe('GET');
    req.flush(createDetail());
    expect(received).toEqual(createDetail());
  });

  it('PATCHes the outcome with the per-submission key', () => {
    let received: PredictionSummary | null = null;
    const body: OutcomePatchRequest = {
      actual_churn: true,
      expected_version: 0,
      recorded_by: 'analista',
    };
    const id = '3709131b-0dbd-48b8-8a2b-6895a67ae559';
    service.patchOutcome(id, body, 'key-outcome-1').subscribe((summary) => (received = summary));
    const req = controller.expectOne(`/api/v1/predictions/${id}/outcome`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.headers.get('Idempotency-Key')).toBe('key-outcome-1');
    expect(req.request.body).toEqual(body);
    req.flush(minimalSummary(id));
    expect(received).toEqual(minimalSummary(id));
  });
});
