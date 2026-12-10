import { ObservableInput, OperatorFunction } from 'rxjs';
import { switchMap } from 'rxjs';

/**
 * Single mechanism against obsolete responses (ADR-0019): search, filter and
 * navigation flows combine their parameter stream with the HTTP request
 * stream through this operator. When the parameter stream emits again, the
 * pending request is cancelled and only the response of the newest emission
 * reaches the subscriber — a late response from an older query is discarded.
 *
 * Contract for features: the parameter stream (query, filters, route state)
 * is the outer observable; the request factory returns the HTTP observable.
 * Out-of-order protection outside this pattern (e.g. `httpResource`, once
 * types land in issue #11) must be a new documented decision, not a local
 * reimplementation.
 */
export function discardStale<T, R>(
  project: (value: T, index: number) => ObservableInput<R>,
): OperatorFunction<T, R> {
  return (source) => source.pipe(switchMap(project));
}
