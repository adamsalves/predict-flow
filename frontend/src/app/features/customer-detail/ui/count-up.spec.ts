import { Component, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import {
  animateCount,
  COUNT_UP_CLOCK,
  CountUpClock,
  CountUpDirective,
  defaultClock,
  readReducedMotion,
  REDUCED_MOTION,
} from './count-up';

/** Hand-driven frame clock: specs schedule and fire frames explicitly. */
function fakeClock(): {
  clock: CountUpClock;
  frames: ((timestamp: number) => void)[];
  cancelled: number[];
} {
  const frames: ((timestamp: number) => void)[] = [];
  const cancelled: number[] = [];
  const clock: CountUpClock = {
    requestFrame: (callback) => {
      frames.push(callback);
      return frames.length;
    },
    cancelFrame: (id) => {
      cancelled.push(id);
    },
  };
  return { clock, frames, cancelled };
}

describe('animateCount (issue #25 count-up)', () => {
  it('renders the final value immediately under reduced motion', () => {
    const target = document.createElement('span');
    const { clock, frames } = fakeClock();
    const cancel = animateCount(target, 0.3714, clock, true);
    expect(target.textContent).toBe('37,1%');
    expect(frames).toHaveLength(0);
    // Cancelling the never-started animation is a no-op.
    cancel();
    expect(frames).toHaveLength(0);
  });

  it('renders the final value when no frame clock is available', () => {
    const target = document.createElement('span');
    const cancel = animateCount(target, 0.3714, {}, false);
    expect(target.textContent).toBe('37,1%');
    cancel();
  });

  it('eases 0 → value across frames and stops at the exact target', () => {
    const target = document.createElement('span');
    const { clock, frames } = fakeClock();
    animateCount(target, 0.5, clock, false);
    // First frame establishes t0 → renders the 0 point.
    frames[0](0);
    expect(target.textContent).toBe('0,0%');
    // Halfway: ease-out at 50% progress is 87.5% → 0,4375 → 43,8%.
    frames[1](275);
    expect(target.textContent).toBe('43,8%');
    // Final frame lands exactly on the payload value.
    frames[2](550);
    expect(target.textContent).toBe('50,0%');
    expect(frames).toHaveLength(3);
  });

  it('cancels the pending frame so the browser fires no further steps', () => {
    const target = document.createElement('span');
    const { clock, frames, cancelled } = fakeClock();
    const cancel = animateCount(target, 0.5, clock, false);
    frames[0](0);
    cancel();
    // The pending frame (id 2) was cancelled; nothing else was scheduled.
    expect(cancelled).toEqual([2]);
    expect(frames).toHaveLength(2);
  });

  it('cancels nothing when the clock lacks a cancel hook', () => {
    const target = document.createElement('span');
    const frames: ((timestamp: number) => void)[] = [];
    const clock: CountUpClock = {
      requestFrame: (callback) => {
        frames.push(callback);
        return frames.length;
      },
    };
    const cancel = animateCount(target, 0.25, clock, false);
    frames[0](0);
    frames[1](550);
    expect(target.textContent).toBe('25,0%');
    cancel();
    expect(target.textContent).toBe('25,0%');
  });
});

describe('defaultClock (production frame clock)', () => {
  it('wraps the browser rAF pair', () => {
    const requested: ((timestamp: number) => void)[] = [];
    const cancelledIds: number[] = [];
    const originalRaf = window.requestAnimationFrame;
    const originalCaf = window.cancelAnimationFrame;
    window.requestAnimationFrame = (callback: (timestamp: number) => void) => {
      requested.push(callback);
      return requested.length;
    };
    window.cancelAnimationFrame = (id: number) => {
      cancelledIds.push(id);
    };
    try {
      const clock = defaultClock();
      const noop = (): void => undefined;
      clock.requestFrame?.(noop);
      clock.cancelFrame?.(7);
      expect(requested).toHaveLength(1);
      expect(cancelledIds).toEqual([7]);
    } finally {
      window.requestAnimationFrame = originalRaf;
      window.cancelAnimationFrame = originalCaf;
    }
  });
});

describe('readReducedMotion (structural media query reader)', () => {
  it('reads the media query when the platform provides matchMedia', () => {
    expect(readReducedMotion({ matchMedia: () => ({ matches: true }) })).toBe(true);
    expect(readReducedMotion({ matchMedia: () => ({ matches: false }) })).toBe(false);
  });

  it('reads false when the platform has no matchMedia (test jsdom)', () => {
    expect(readReducedMotion({})).toBe(false);
    // Real window of the test environment: also without matchMedia.
    expect(readReducedMotion(window)).toBe(false);
  });
});

@Component({
  selector: 'app-count-up-host',
  imports: [CountUpDirective],
  template: `<span [appCountUp]="value()">placeholder</span>`,
})
class CountUpHost {
  readonly value = signal(0.3714);
}

describe('CountUpDirective', () => {
  it('resolves the OS default: matchMedia read, rAF clock, cancel on destroy', () => {
    TestBed.configureTestingModule({ imports: [CountUpHost] });
    const fixture = TestBed.createComponent(CountUpHost);
    fixture.detectChanges();
    // The root factories run on first injection: reduced motion comes from
    // the (jsdom-false) media query and the clock is the rAF pair.
    expect(TestBed.inject(REDUCED_MOTION)).toBe(false);
    expect(TestBed.inject(COUNT_UP_CLOCK).requestFrame).toBeDefined();
    // The animation scheduled through the real rAF; destroying cancels it.
    const span = (fixture.nativeElement as HTMLElement).querySelector('span');
    expect(span?.textContent).toBe('placeholder');
    fixture.destroy();
  });

  it('renders the final percentage when reduced motion is on', () => {
    const driven = fakeClock();
    TestBed.configureTestingModule({
      imports: [CountUpHost],
      providers: [
        { provide: COUNT_UP_CLOCK, useValue: driven.clock },
        { provide: REDUCED_MOTION, useValue: true },
      ],
    });
    const fixture = TestBed.createComponent(CountUpHost);
    fixture.detectChanges();
    const span = (fixture.nativeElement as HTMLElement).querySelector('span');
    expect(span?.textContent).toBe('37,1%');
    expect(driven.frames).toHaveLength(0);
  });

  it('animates: schedules frames, re-renders cancel the pending one', () => {
    const driven = fakeClock();
    TestBed.configureTestingModule({
      imports: [CountUpHost],
      providers: [
        { provide: COUNT_UP_CLOCK, useValue: driven.clock },
        { provide: REDUCED_MOTION, useValue: false },
      ],
    });
    const fixture = TestBed.createComponent(CountUpHost);
    const host = fixture.componentInstance;
    fixture.detectChanges();
    // Initial render scheduled exactly one frame (id 1).
    expect(driven.frames).toHaveLength(1);
    // First frame: t0 = 0 → the animation starts from the 0 point.
    driven.frames[0](0);
    expect(driven.frames).toHaveLength(2);
    const span = (fixture.nativeElement as HTMLElement).querySelector('span');
    expect(span?.textContent).toBe('0,0%');
    // A value change cancels the pending frame (id 2) and schedules id 3.
    host.value.set(0.6734);
    fixture.detectChanges();
    expect(driven.cancelled).toEqual([2]);
    // The new animation starts over: first frame sets its t0.
    driven.frames[2](550);
    expect(span?.textContent).toBe('0,0%');
    // Its second frame lands exactly on the new payload value.
    driven.frames[3](1100);
    expect(span?.textContent).toBe('67,3%');
    // Destroy cancels the still-pending frame of the latest animation.
    fixture.destroy();
    expect(driven.cancelled).toEqual([2, 4]);
  });
});
