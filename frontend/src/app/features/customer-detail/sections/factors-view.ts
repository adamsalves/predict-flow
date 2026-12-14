import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';

import type { components } from '../../../../types/api-schema';
import { divergentBars, FactorSort, sortedBars, WaterfallSegment, waterfallSegments } from '../factors.helpers';
import { formatContrib, formatPct } from '../format';

type LocalExplanation = components['schemas']['LocalExplanation'];

/**
 * Interactive factor block of the 360 view (issue #25, ADR-0018/D13): the
 * divergent-bars ↔ waterfall toggle, the payload ↔ contribution ordering and
 * the always-visible predictive-not-causal note. Everything rendered comes
 * from the payload's LocalExplanation — the final probability badge shows
 * the payload `churn_probability` (calibration), never `output_value`.
 * `compact` renders the timeline variant: rows only, no interaction chips —
 * the payload's interpretation note renders in BOTH variants (A10 review
 * finding: it was unreachable inside the timeline expanders).
 */
@Component({
  selector: 'app-factors-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './factors-view.html',
  styleUrl: './factors-view.css',
})
export class FactorsView {
  /** The epoch's explanation DTO (method/unit explicit on the header). */
  readonly explanation = input.required<LocalExplanation>();
  /** The payload probability shown in the cascade foot (calibration note). */
  readonly probability = input.required<number>();
  /** Timeline variant: factor rows only, no view/sort chips. */
  readonly compact = input<boolean>(false);

  protected readonly view = signal<'barras' | 'cascata'>('barras');
  protected readonly sort = signal<FactorSort>('payload');
  protected readonly bars = computed(() =>
    sortedBars(divergentBars(this.explanation()), this.sort()),
  );
  protected readonly waterfall = computed(() => waterfallSegments(this.explanation()));
  protected readonly fmt = { pct: formatPct, contrib: formatContrib };

  protected setView(view: 'barras' | 'cascata'): void {
    this.view.set(view);
  }

  protected setSort(sort: FactorSort): void {
    this.sort.set(sort);
  }

  /** Waterfall row class from the segment kind and push direction. */
  protected segmentClass(segment: WaterfallSegment): string {
    if (segment.kind === 'base') {
      return 'base';
    }
    if (segment.kind === 'final') {
      return 'final';
    }
    return segment.up ? 'up' : 'down';
  }

  /** Hover title of one bar row: the exact contribution in the declared unit. */
  protected rowTitle(contribution: number): string {
    return `contribuição ${formatContrib(contribution)} em ${this.explanation().unit}`;
  }
}
