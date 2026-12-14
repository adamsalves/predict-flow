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
