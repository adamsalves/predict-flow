import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  OnChanges,
  SimpleChanges,
  computed,
  inject,
  input,
  signal,
} from '@angular/core';

import { formatDateTime, formatPct } from '../format';
import { bandChip, ORIGIN_LABEL } from '../labels';
import { outcomeChip } from '../outcome.helpers';
import { filterByOrigin, mergeTimeline, OriginFilter, originCounts } from '../timeline.helpers';
import { TimelineEntryView } from '../timeline.types';
import { REDUCED_MOTION } from '../ui/count-up';
import { UiBadge } from '../ui/badge';
import { CompareDialog } from './compare-dialog';
import { FactorsView } from './factors-view';
import { TimelineSparkline } from './timeline-sparkline';

/**
 * Timeline of the customer's prediction epochs (issue #25, C2/C7): one entry
 * per epoch with ITS OWN factors (never the current features), the origin
 * filter with counts, and per-entry expanders. The complete history is
 * paginated by origin — the first page is the detail's bounded window.
 */
@Component({
  selector: 'app-timeline-section',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [UiBadge, FactorsView, TimelineSparkline, CompareDialog],
  templateUrl: './timeline-section.html',
  styleUrl: './timeline-section.css',
})
export class TimelineSection implements OnChanges {
  /** The detail's timeline entries (the initial bounded window). */
  readonly detailEntries = input.required<TimelineEntryView[]>();
  /** The complete-history size reported by the detail (timeline_total). */
  readonly timelineTotal = input.required<number>();

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly reduced = inject(REDUCED_MOTION);

  // Explicit local state: epochs loaded beyond the first page, the filter,
  // the comparison selection and the modal. The expander open/closed state is
  // the native <details> state — the jump opens it imperatively (one-way
  // bindings would fight the analyst's own toggles through the dirty check).
  protected readonly extras = signal<TimelineEntryView[]>([]);
  protected readonly filter = signal<OriginFilter>('all');
  protected readonly selected = signal<TimelineEntryView[]>([]);
  protected readonly compareOpen = signal(false);

  protected readonly fmt = { dateTime: formatDateTime, pct: formatPct };

  protected readonly loadedEntries = computed(() =>
    mergeTimeline(this.detailEntries(), this.extras()),
  );
  protected readonly counts = computed(() => originCounts(this.loadedEntries()));
  protected readonly visible = computed(() => filterByOrigin(this.loadedEntries(), this.filter()));

  /** Chip row: everything loaded plus one chip per contract origin. */
  protected readonly chips = computed<{ id: OriginFilter; label: string; count: number }[]>(() => {
    const counts = this.counts();
    return [
      { id: 'all', label: 'todas', count: this.loadedEntries().length },
      { id: 'demo_backfill', label: ORIGIN_LABEL.demo_backfill.label, count: counts.demo_backfill },
      { id: 'demo_import', label: ORIGIN_LABEL.demo_import.label, count: counts.demo_import },
      { id: 'historical_test', label: ORIGIN_LABEL.historical_test.label, count: counts.historical_test },
      { id: 'prospective', label: ORIGIN_LABEL.prospective.label, count: counts.prospective },
    ];
  });

  protected setFilter(filter: OriginFilter): void {
    this.filter.set(filter);
  }

  /** Epoch selection reset when a new detail arrives (ngOnChanges). */
  ngOnChanges(changes: SimpleChanges): void {
    if (changes['detailEntries'] !== undefined && !changes['detailEntries'].firstChange) {
      this.selected.set([]);
      this.compareOpen.set(false);
    }
  }

  /**
   * Comparison selection (at most two, the comparison is pairwise). The
   * checkbox is uncontrolled: a rejected third selection snaps its own box
   * back — a [checked] binding would lose the write to Angular's dirty check
   * after the model rejected the change.
   */
  protected onToggleCompare(entry: TimelineEntryView, box: HTMLInputElement, checked: boolean): void {
    if (!checked) {
      this.selected.update((current) => current.filter((selected) => selected !== entry));
      return;
    }
    if (this.selected().length >= 2) {
      box.checked = false;
      return;
    }
    this.selected.update((current) => [...current, entry]);
  }

  /** The pair to compare, or null while fewer than two epochs are selected. */
  protected readonly comparePair = computed<{ a: TimelineEntryView; b: TimelineEntryView } | null>(
    () => {
      const selected = this.selected();
      if (selected.length !== 2) {
        return null;
      }
      return { a: selected[0], b: selected[1] };
    },
  );

  protected openCompare(): void {
    this.compareOpen.set(true);
  }

  protected closeCompare(): void {
    this.compareOpen.set(false);
  }

  /** Threshold line of the sparkline: the newest loaded epoch's. */
  protected readonly sparkThreshold = computed(
    () => this.loadedEntries()[0]?.decision_threshold ?? null,
  );

  /**
   * Sparkline activation: opens the epoch's expander, scrolls it into view
   * and moves focus to the epoch's summary (keyboard entry point, focusable
   * because the expander is opened first).
   */
  jumpTo(predictionId: string): void {
    const details = this.detailsFor(predictionId);
    details.open = true;
    if (typeof details.scrollIntoView === 'function') {
      details.scrollIntoView({ block: 'center', behavior: this.reduced ? 'auto' : 'smooth' });
    }
    this.summaryOf(details).focus();
  }

  /** The expander element of one epoch, looked up by prediction id. */
  detailsFor(predictionId: string): HTMLDetailsElement {
    const item = this.elementFor(predictionId);
    const details = item.querySelector('details');
    if (details === null) {
      throw new Error(`timeline epoch without expander: ${predictionId}`);
    }
    return details;
  }

  /** The epoch article element, looked up by prediction id. */
  elementFor(predictionId: string): HTMLElement {
    const items = this.host.nativeElement.querySelectorAll<HTMLElement>('[data-tl-id]');
    for (const item of items) {
      if (item.dataset['tlId'] === predictionId) {
        return item;
      }
    }
    throw new Error(`timeline epoch not rendered: ${predictionId}`);
  }

  private summaryOf(details: HTMLDetailsElement): HTMLElement {
    const summary = details.querySelector('summary');
    if (summary === null) {
      throw new Error('timeline epoch expander without summary');
    }
    return summary;
  }

  protected originLabel(origin: Exclude<OriginFilter, 'all'>): { label: string; tone: string } {
    return ORIGIN_LABEL[origin];
  }

  protected bandLabel(entry: TimelineEntryView): { label: string; tone: string } | null {
    return bandChip(entry.risk_band);
  }

  protected outcomeLabel(entry: TimelineEntryView): { label: string; tone: string } {
    return outcomeChip(entry.outcome, entry.outcome_window_end);
  }
}
