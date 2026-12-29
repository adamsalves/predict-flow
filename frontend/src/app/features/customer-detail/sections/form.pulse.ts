import type { Signal } from '@angular/core';
import { AbstractControl, FormGroup } from '@angular/forms';
import { toSignal } from '@angular/core/rxjs-interop';
import { merge, scan } from 'rxjs';

/**
 * One reactive read for a whole form under zoneless CD (issue #25 PR 2):
 * merges the group's and every control's `events` into a single tick-count
 * signal. Templates read it before touching form state (validity, touched,
 * group errors) — the READ registers the reactivity dependency, the value
 * only counts ticks. The app runs without zone.js, so validity-driven
 * bindings (disabled submit, error text) re-evaluate through this signal.
 *
 * Must be called inside an injection context (a field initializer).
 */
export function formPulse<T extends { [K in keyof T]: AbstractControl }>(form: FormGroup<T>): Signal<number> {
  const sources = [form, ...Object.values(form.controls)].map((control) => control.events);
  // A component-scoped toSignal: the subscription lives and dies with the
  // injector that runs this field initializer.
  return toSignal(merge(...sources).pipe(scan((ticks) => ticks + 1, 0)), { initialValue: 0 });
}
