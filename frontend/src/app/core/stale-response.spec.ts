import { TestScheduler } from 'rxjs/testing';

import { discardStale } from './stale-response';

describe('discardStale (obsolete-response mechanism, ADR-0019)', () => {
  it('discards the late response of an obsolete query', () => {
    const scheduler = new TestScheduler((actual, expected) => expect(actual).toEqual(expected));
    scheduler.run(({ cold, expectObservable }) => {
      // Query 'a' fires first and its response is slow; query 'b' replaces
      // it, so the late 'A' response must never reach the subscriber. The
      // source completes at frame 3; the pending inner 'a' is unsubscribed
      // at frame 2 (same frame as the newer query — the outer emission is
      // processed first), dropping its frame-5 response.
      const query$ = cold('a-b|');
      const result = query$.pipe(
        discardStale((query: string) => (query === 'a' ? cold('-----A|') : cold('--B|'))),
      );
      expectObservable(result).toBe('----B|');
    });
  });

  it('delivers the newest response when it wins the race (latest wins)', () => {
    const scheduler = new TestScheduler((actual, expected) => expect(actual).toEqual(expected));
    scheduler.run(({ cold, expectObservable }) => {
      // 'A' completes at frame 1, before query 'b' is issued at frame 2 (a
      // legitimate in-order response); the final value delivered must be
      // 'B' at frame 4.
      const query$ = cold('a-b|');
      const result = query$.pipe(
        discardStale((query: string) => (query === 'a' ? cold('-A|') : cold('--B|'))),
      );
      expectObservable(result).toBe('-A--B|');
    });
  });
});
