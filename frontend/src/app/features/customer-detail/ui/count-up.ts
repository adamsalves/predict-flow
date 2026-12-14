import {
  Directive,
  ElementRef,
  InjectionToken,
  OnChanges,
  OnDestroy,
  inject,
  input,
} from '@angular/core';

import { formatPct } from '../format';

/**
 * Frame clock abstraction of the count-up animation (issue #25): the
 * production clock is rAF, tests drive frames by hand and environments
 * without a frame clock render the final value directly.
 */
export interface CountUpClock {
  requestFrame?: (callback: (timestamp: number) => void) => number;
  cancelFrame?: (id: number) => void;
}

/** The production clock: browser requestAnimationFrame (CSR-only app). */
export function defaultClock(): CountUpClock {
  return {
    requestFrame: (callback) => requestAnimationFrame(callback),
    cancelFrame: (id) => cancelAnimationFrame(id),
  };
}

export const COUNT_UP_CLOCK = new InjectionToken<CountUpClock>('COUNT_UP_CLOCK', {
  providedIn: 'root',
  factory: defaultClock,
});

/** True when the OS asks for reduced motion: the number never animates. */
export const REDUCED_MOTION = new InjectionToken<boolean>('REDUCED_MOTION', {
  providedIn: 'root',
  factory: () => readReducedMotion(window),
});

/**
 * Structural reduced-motion reader: only `matches` of the media query is
 * consumed, so the parameter models exactly that surface (no cast) and
 * platforms without matchMedia (test jsdom) read `false`.
 */
export function readReducedMotion(
  target: { matchMedia?: (query: string) => { matches: boolean } },
): boolean {
  return target.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches ?? false;
}

const DURATION_MS = 550;

/**
 * Animated count-up on a percentage (issue #25): eases 0 → value with a
 * cubic ease-out and renders the FINAL value immediately under reduced
 * motion or without a frame clock. The probability shown is always the
 * payload's — the animation only interpolates the rendering.
 *
 * Returns the cancel function: calling it stops the pending frame so a
 * re-render (or destroy) never writes stale text.
 */
export function animateCount(
  target: HTMLElement,
  value: number,
  clock: CountUpClock,
  reduced: boolean,
): () => void {
  if (reduced || !clock.requestFrame) {
    target.textContent = formatPct(value);
    return () => undefined;
  }
  // After the guard above the clock has a frame request; bind it locally so
  // the step closure reads a non-optional, non-undefined-returning call.
  const requestFrame = clock.requestFrame;
  let start: number | null = null;
  const step = (timestamp: number): void => {
    if (start === null) {
      start = timestamp;
    }
    const progress = Math.min(1, (timestamp - start) / DURATION_MS);
    const eased = 1 - Math.pow(1 - progress, 3);
    target.textContent = formatPct(value * eased);
    if (progress < 1) {
      frameId = requestFrame(step);
    }
  };
  let frameId = requestFrame(step);
  return () => {
    clock.cancelFrame?.(frameId);
  };
}

/**
 * `<span [appCountUp]="p.churn_probability">` — renders the probability with
 * the ratified count-up, honoring `prefers-reduced-motion` (ADR-0008 a11y).
 */
@Directive({
  selector: '[appCountUp]',
})
export class CountUpDirective implements OnChanges, OnDestroy {
  /** Probability to animate, aliased to the attribute `appCountUp`. */
  readonly value = input.required<number>({ alias: 'appCountUp' });

  private readonly element = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly clock = inject(COUNT_UP_CLOCK);
  private readonly reduced = inject(REDUCED_MOTION);
  private cancel: (() => void) | null = null;

  ngOnChanges(): void {
    this.cancel?.();
    this.cancel = animateCount(this.element.nativeElement, this.value(), this.clock, this.reduced);
  }

  ngOnDestroy(): void {
    this.cancel?.();
  }
}
