import {
  HttpClient,
  HttpErrorResponse,
  HttpInterceptorFn,
  provideHttpClient,
  withInterceptors,
} from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { throwError } from 'rxjs';

import { apiErrorInterceptor } from './api-error-interceptor';
import { ApiError } from './api-error';

/** Asserts the transport error shape without `any` or unchecked casts. */
function expectApiError(value: unknown): ApiError {
  if (!(value instanceof ApiError)) {
    throw new Error(`expected ApiError, received: ${String(value)}`);
  }
  return value;
}

describe('apiErrorInterceptor', () => {
  let http: HttpClient;
  let controller: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(withInterceptors([apiErrorInterceptor])),
        provideHttpClientTesting(),
      ],
    });
    http = TestBed.inject(HttpClient);
    controller = TestBed.inject(HttpTestingController);
  });

  it('parses the backend envelope into ApiError with code, message and request_id', () => {
    let received: unknown;
    http.get('/api/v1/customers').subscribe({ error: (error: unknown) => (received = error) });
    const req = controller.expectOne('/api/v1/customers');
    req.flush(
      {
        error: {
          code: 'customer_not_found',
          message: 'Cliente não encontrado.',
          request_id: 'req-42',
          details: [{ loc: ['path'], msg: 'unknown customer', type: 'value_error' }],
        },
      },
      { status: 404, statusText: 'Not Found' },
    );
    const apiError = expectApiError(received);
    expect(apiError.code).toBe('customer_not_found');
    expect(apiError.message).toBe('Cliente não encontrado.');
    expect(apiError.requestId).toBe('req-42');
    expect(apiError.details).toHaveLength(1);
  });

  it('normalizes the envelope without details to an empty list', () => {
    let received: unknown;
    http.get('/api/v1/customers').subscribe({ error: (error: unknown) => (received = error) });
    const req = controller.expectOne('/api/v1/customers');
    req.flush(
      {
        error: {
          code: 'validation_failed',
          message: 'Dados inválidos.',
          request_id: 'req-7',
          details: null,
        },
      },
      { status: 422, statusText: 'Unprocessable Entity' },
    );
    const apiError = expectApiError(received);
    expect(apiError.code).toBe('validation_failed');
    expect(apiError.requestId).toBe('req-7');
    expect(apiError.details).toHaveLength(0);
  });

  it('normalizes responses without the envelope to the fallback ApiError', () => {
    let received: unknown;
    http.get('/api/v1/customers').subscribe({ error: (error: unknown) => (received = error) });
    const req = controller.expectOne('/api/v1/customers');
    req.flush('proxmox gateway timeout', { status: 504, statusText: 'Gateway Timeout' });
    const apiError = expectApiError(received);
    expect(apiError.code).toBe('unknown');
    expect(apiError.requestId).toBeNull();
    expect(apiError.details).toHaveLength(0);
    expect(apiError.message).toBe('Erro inesperado. Tente novamente.');
  });

  it('normalizes JSON bodies that are not the envelope to the fallback ApiError', () => {
    let received: unknown;
    http.get('/api/v1/customers').subscribe({ error: (error: unknown) => (received = error) });
    const req = controller.expectOne('/api/v1/customers');
    req.flush({ foo: 'bar' }, { status: 500, statusText: 'Internal Server Error' });
    const apiError = expectApiError(received);
    expect(apiError.code).toBe('unknown');
    expect(apiError.requestId).toBeNull();
  });

  it('lets successes pass untouched', () => {
    let received: unknown;
    http.get('/api/v1/health/live').subscribe({ next: (value: unknown) => (received = value) });
    const req = controller.expectOne('/api/v1/health/live');
    req.flush({ status: 'ok' });
    expect(received).toEqual({ status: 'ok' });
    controller.verify();
  });
});

/**
 * Client-side failure source: fails GET requests synchronously while other
 * methods flow through — both parameters are genuinely used.
 */
const clientSideFailure: HttpInterceptorFn = (req, next) =>
  req.method === 'GET' ? throwError(() => new Error('client-side failure')) : next(req);

describe('apiErrorInterceptor (non-HTTP failures)', () => {
  let http: HttpClient;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        // The failure source sits AFTER the error interceptor, so the error
        // actually crosses its catchError (order matters: interceptors wrap
        // the ones declared after them).
        provideHttpClient(withInterceptors([apiErrorInterceptor, clientSideFailure])),
        provideHttpClientTesting(),
      ],
    });
    http = TestBed.inject(HttpClient);
  });

  it('lets non-HTTP failures keep their identity', () => {
    let received: unknown;
    http.get('/api/v1/customers').subscribe({ error: (error: unknown) => (received = error) });
    expect(received).toBeInstanceOf(Error);
    expect(received).not.toBeInstanceOf(ApiError);
    expect(received).not.toBeInstanceOf(HttpErrorResponse);
  });
});
