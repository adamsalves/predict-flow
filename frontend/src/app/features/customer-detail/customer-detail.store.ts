import { Injectable, computed, inject, signal } from '@angular/core';
import { Subject } from 'rxjs';
import { EMPTY, catchError } from 'rxjs';

import type { components } from '../../../types/api-schema';
import { ApiError } from '../../core/api-error';
import { discardStale } from '../../core/stale-response';
import {
  ACTIONS_LIMIT,
  CustomerDetailService,
  TIMELINE_PAGE_SIZE,
} from './customer-detail.service';

type CustomerDetail = components['schemas']['CustomerDetail'];

/** UI phases of the detail load (empty states are section-local). */
export type DetailPhase = 'loading' | 'error' | 'ready';

/** Normalizes a non-ApiError failure (transport/client) to one error shape. */
function unknownError(error: unknown): ApiError {
  return new ApiError({
    code: 'unknown',
    message: `Falha ao carregar o cliente: ${String(error)}`,
    requestId: null,
  });
}

/**
 * Signal store of the customer 360 detail (issue #25, ADR-0019): explicit
 * state, obsolete responses discarded through the single `discardStale`
 * mechanism and a reload/retry path. An error INSIDE a superseded request
 * never reaches the UI, and a failed request never tears the stream down —
 * the store outlives its errors.
 */
@Injectable({ providedIn: 'root' })
export class CustomerDetailStore {
  private readonly api = inject(CustomerDetailService);
  private readonly loadRequests = new Subject<string>();

  private readonly detailSignal = signal<CustomerDetail | null>(null);
  private readonly errorSignal = signal<ApiError | null>(null);
  private readonly phaseSignal = signal<DetailPhase>('loading');
  private readonly currentExtSignal = signal<string | null>(null);

  /** The loaded 360 payload, or null while loading/errored. */
  readonly detail = this.detailSignal.asReadonly();
  /** The normalized failure of the last load, or null. */
  readonly error = this.errorSignal.asReadonly();
  /** UI phase: loading until the first answer, error on failure, ready after. */
  readonly phase = this.phaseSignal.asReadonly();
  /** The customer the store currently targets (null until the first load). */
  readonly currentExt = this.currentExtSignal.asReadonly();

  /** True when the loaded detail is the initial bounded window of a longer history. */
  readonly timelineTruncated = computed(
    () => this.detailSignal() !== null && this.detailSignal()!.timeline.length < this.detailSignal()!.timeline_total,
  );

  constructor() {
    this.loadRequests
      .pipe(
        discardStale((ext) =>
          this.api
            .getCustomer(ext, { timelineLimit: TIMELINE_PAGE_SIZE, actionsLimit: ACTIONS_LIMIT })
            .pipe(
              catchError((error: unknown) => {
                this.registerError(error);
                return EMPTY;
              }),
            ),
        ),
      )
      .subscribe({
        next: (detail) => {
          this.detailSignal.set(detail);
          this.errorSignal.set(null);
          this.phaseSignal.set('ready');
        },
      });
  }

  /** Loads a customer; an in-flight load for another id is discarded. */
  load(customerIdExt: string): void {
    this.currentExtSignal.set(customerIdExt);
    this.detailSignal.set(null);
    this.errorSignal.set(null);
    this.phaseSignal.set('loading');
    this.loadRequests.next(customerIdExt);
  }

  /** Retry after an error (or refresh): re-loads the current customer. */
  reload(): void {
    const ext = this.currentExtSignal();
    if (ext !== null) {
      this.load(ext);
    }
  }

  private registerError(error: unknown): void {
    this.detailSignal.set(null);
    this.errorSignal.set(error instanceof ApiError ? error : unknownError(error));
    this.phaseSignal.set('error');
  }
}
