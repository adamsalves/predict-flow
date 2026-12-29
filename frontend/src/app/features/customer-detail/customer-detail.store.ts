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

/**
 * The full UI state with the invariant at the TYPE level (ADR-0019): an
 * error phase always carries the ApiError and a ready phase always carries
 * the detail — the UI never unwraps a null it cannot have.
 */
export type DetailState =
  | { phase: 'loading' }
  | { phase: 'error'; error: ApiError }
  | { phase: 'ready'; detail: CustomerDetail };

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

  private readonly stateSignal = signal<DetailState>({ phase: 'loading' });
  private readonly currentExtSignal = signal<string | null>(null);

  /** The full UI state (loading | error + ApiError | ready + detail). */
  readonly state = this.stateSignal.asReadonly();
  /** The customer the store currently targets (null until the first load). */
  readonly currentExt = this.currentExtSignal.asReadonly();

  /** True when the loaded detail is a bounded window of a longer history. */
  readonly timelineTruncated = computed(() => {
    const state = this.stateSignal();
    if (state.phase !== 'ready') {
      return false;
    }
    return state.detail.timeline.length < state.detail.timeline_total;
  });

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
          this.stateSignal.set({ phase: 'ready', detail });
        },
      });
  }

  /** Loads a customer; an in-flight load for another id is discarded. */
  load(customerIdExt: string): void {
    this.currentExtSignal.set(customerIdExt);
    this.stateSignal.set({ phase: 'loading' });
    this.loadRequests.next(customerIdExt);
  }

  /** Retry after an error (or refresh): re-loads the current customer. */
  reload(): void {
    const ext = this.currentExtSignal();
    if (ext !== null) {
      this.load(ext);
    }
  }

  /**
   * Silent refresh after a successful mutation (issue #25 PR 2): re-issues
   * the detail request KEEPING the rendered detail (no skeleton flash, no
   * focus loss) while `discardStale` cancels any pending load and only the
   * newest answer lands. Versions stay fresh for the next
   * `expected_version`, and a failed refresh still moves the store to the
   * honest error phase.
   */
  refresh(): void {
    const ext = this.currentExtSignal();
    if (ext !== null) {
      this.loadRequests.next(ext);
    }
  }

  private registerError(error: unknown): void {
    this.stateSignal.set({
      phase: 'error',
      error: error instanceof ApiError ? error : unknownError(error),
    });
  }
}
