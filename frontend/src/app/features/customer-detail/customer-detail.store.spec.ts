import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { Observable, throwError } from 'rxjs';

import type { components } from '../../../types/api-schema';
import { apiErrorInterceptor } from '../../core/api-error-interceptor';
import { CustomerDetailService, TIMELINE_PAGE_SIZE } from './customer-detail.service';
import { CustomerDetailStore } from './customer-detail.store';

type CustomerDetail = components['schemas']['CustomerDetail'];

const DETAIL_URL = '/api/v1/customers/%EXT%?timeline_limit=10&actions_limit=10';

/** Minimal typed detail fixture: only the profile is populated. */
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

function detailUrl(ext: string): string {
  return DETAIL_URL.replace('%EXT%', encodeURIComponent(ext));
}

/** Flushes the pending request of one customer with a minimal payload. */
function flushDetail(controller: HttpTestingController, ext: string): void {
  controller.expectOne(detailUrl(ext)).flush(minimalDetail(ext));
}

describe('CustomerDetailStore', () => {
  let store: CustomerDetailStore;
  let controller: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(withInterceptors([apiErrorInterceptor])),
        provideHttpClientTesting(),
      ],
    });
    store = TestBed.inject(CustomerDetailStore);
    controller = TestBed.inject(HttpTestingController);
  });

  it('loads the detail into the ready phase', () => {
    store.load('0003-MKNFE');
    expect(store.currentExt()).toBe('0003-MKNFE');
    expect(store.state()).toEqual({ phase: 'loading' });
    flushDetail(controller, '0003-MKNFE');
    expect(store.state()).toEqual({ phase: 'ready', detail: minimalDetail('0003-MKNFE') });
  });

  it('normalizes a 404 envelope into the error phase with the ApiError', () => {
    store.load('unknown');
    controller
      .expectOne(detailUrl('unknown'))
      .flush(
        { error: { code: 'customer_not_found', message: 'Cliente não encontrado.', request_id: 'req-9' } },
        { status: 404, statusText: 'Not Found' },
      );
    const state = store.state();
    if (state.phase !== 'error') {
      throw new Error(`expected error phase, received ${state.phase}`);
    }
    expect(state.error.code).toBe('customer_not_found');
    expect(state.error.requestId).toBe('req-9');
  });

  it('survives an error and recovers on a new load', () => {
    store.load('broken');
    controller.expectOne(detailUrl('broken')).error(new ProgressEvent('error'));
    expect(store.state().phase).toBe('error');
    store.load('0003-MKNFE');
    flushDetail(controller, '0003-MKNFE');
    expect(store.state()).toEqual({ phase: 'ready', detail: minimalDetail('0003-MKNFE') });
  });

  it('discards the obsolete response of a superseded load', () => {
    store.load('older');
    store.load('newer');
    // The newest request wins; the superseded one is CANCELLED — its late
    // answer can never reach the store.
    flushDetail(controller, 'newer');
    expect(store.state()).toEqual({ phase: 'ready', detail: minimalDetail('newer') });
    expect(controller.expectOne(detailUrl('older')).cancelled).toBe(true);
  });

  it('clears the old detail while a new load is in flight', () => {
    store.load('0003-MKNFE');
    flushDetail(controller, '0003-MKNFE');
    expect(store.state().phase).toBe('ready');
    store.load('other');
    expect(store.state()).toEqual({ phase: 'loading' });
    flushDetail(controller, 'other');
    controller.verify();
  });

  it('reloads the current customer on retry', () => {
    store.load('0003-MKNFE');
    flushDetail(controller, '0003-MKNFE');
    store.reload();
    flushDetail(controller, '0003-MKNFE');
    expect(store.state().phase).toBe('ready');
    expect(controller.verify()).toBeUndefined();
  });

  it('reload without a current customer is a no-op', () => {
    store.reload();
    controller.verify();
  });

  it('marks a bounded history through the detail totals', () => {
    store.load('0003-MKNFE');
    const detail = minimalDetail('0003-MKNFE');
    detail.timeline_total = 3;
    detail.timeline = [];
    controller.expectOne(detailUrl('0003-MKNFE')).flush(detail);
    expect(store.timelineTruncated()).toBe(true);
  });

  it('reports an unbounded history when the page is complete', () => {
    store.load('0003-MKNFE');
    controller.expectOne(detailUrl('0003-MKNFE')).flush(minimalDetail('0003-MKNFE'));
    expect(store.timelineTruncated()).toBe(false);
  });

  it('reports false while loading or errored (not ready yet)', () => {
    store.load('0003-MKNFE');
    expect(store.timelineTruncated()).toBe(false);
    controller
      .expectOne(detailUrl('0003-MKNFE'))
      .flush(
        { error: { code: 'internal_error', message: 'boom', request_id: 'req-1' } },
        { status: 500, statusText: 'Internal Error' },
      );
    expect(store.timelineTruncated()).toBe(false);
  });
});

describe('CustomerDetailStore (non-envelope failures)', () => {
  it('normalizes a client-side failure to the unknown ApiError', () => {
    TestBed.configureTestingModule({
      providers: [
        {
          provide: CustomerDetailService,
          useValue: {
            getCustomer: (): Observable<CustomerDetail> =>
              throwError(() => new TypeError('client bug')),
          },
        },
      ],
    });
    const store = TestBed.inject(CustomerDetailStore);
    store.load('any');
    const state = store.state();
    if (state.phase !== 'error') {
      throw new Error(`expected error phase, received ${state.phase}`);
    }
    expect(state.error.code).toBe('unknown');
    expect(state.error.message).toContain('client bug');
    expect(state.error.requestId).toBeNull();
  });

  it('requests the ratified window sizes through the service', () => {
    let requestedTimeline: number | null = null;
    TestBed.configureTestingModule({
      providers: [
        {
          provide: CustomerDetailService,
          useValue: {
            getCustomer: (_ext: string, limits: { timelineLimit: number }): Observable<CustomerDetail> => {
              requestedTimeline = limits.timelineLimit;
              return throwError(() => new TypeError('stop'));
            },
          },
        },
      ],
    });
    const store = TestBed.inject(CustomerDetailStore);
    store.load('any');
    expect(requestedTimeline).toBe(TIMELINE_PAGE_SIZE);
  });
});

describe('CustomerDetailStore (refresh pós-mutação, PR 2)', () => {
  let store: CustomerDetailStore;
  let controller: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(withInterceptors([apiErrorInterceptor])),
        provideHttpClientTesting(),
      ],
    });
    store = TestBed.inject(CustomerDetailStore);
    controller = TestBed.inject(HttpTestingController);
  });

  it('re-requests the detail keeping the rendered one until the fresh answer lands', () => {
    store.load('0003-MKNFE');
    const first = minimalDetail('0003-MKNFE');
    first.actions = [];
    controller.expectOne(detailUrl('0003-MKNFE')).flush(first);
    expect(store.state()).toEqual({ phase: 'ready', detail: first });
    // Mutante M-refresh: um refresh que despeja a tela em loading destrói
    // o foco dos formulários (C8) — o refresh silencioso mantém a fase.
    store.refresh();
    expect(store.state()).toEqual({ phase: 'ready', detail: first });
    controller.expectOne(detailUrl('0003-MKNFE')).flush(minimalDetail('0003-MKNFE'));
    expect(store.state()).toEqual({ phase: 'ready', detail: minimalDetail('0003-MKNFE') });
  });

  it('cancels the superseded request and fails honestly when the refresh errors', () => {
    store.load('0003-MKNFE');
    controller.expectOne(detailUrl('0003-MKNFE')).flush(minimalDetail('0003-MKNFE'));
    store.refresh();
    store.refresh();
    // The first pending refresh is cancelled by discardStale.
    const pending = controller.match((req) => req.urlWithParams === detailUrl('0003-MKNFE'));
    expect(pending.length).toBe(2);
    expect(pending[0].cancelled).toBe(true);
    pending[1].flush(
      { error: { code: 'internal_error', message: 'boom', request_id: 'req-2' } },
      { status: 500, statusText: 'Internal Server Error' },
    );
    expect(store.state().phase).toBe('error');
  });

  it('refresh without a current customer is a no-op', () => {
    store.refresh();
    controller.verify();
  });
});
