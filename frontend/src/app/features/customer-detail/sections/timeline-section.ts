import { ChangeDetectionStrategy, Component, ElementRef, computed, inject, input, signal } from '@angular/core';

import { formatDateTime, formatPct } from '../format';
import { bandChip, ORIGIN_LABEL } from '../labels';
import { outcomeChip } from '../outcome.helpers';
import { filterByOrigin, mergeTimeline, OriginFilter, originCounts } from '../timeline.helpers';
import { TimelineEntryView } from '../timeline.types';
import { UiBadge } from '../ui/badge';
import { FactorsView } from './factors-view';

/**
 * Timeline of the customer's prediction epochs (issue #25, C2/C7): one entry
 * per epoch with ITS OWN factors (never the current features), the origin
 * filter with counts, and per-entry expanders. The complete history is
 * paginated by origin — the first page is the detail's bounded window.
 */
@Component({
  selector: 'app-timeline-section',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [UiBadge, FactorsView],
  templateUrl: './timeline-section.html',
  styleUrl: './timeline-section.css',
})
export class TimelineSection {
  /** The detail's timeline entries (the initial bounded window). */
  readonly detailEntries = input.required<TimelineEntryView[]>();
  /** The complete-history size reported by the detail (timeline_total). */
  readonly timelineTotal = input.required<number>();

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);

  // Explicit local state: epochs loaded beyond the first page and the filter.
  protected readonly extras = signal<TimelineEntryView[]>([]);
  protected readonly filter = signal<OriginFilter>('all');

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

  protected originLabel(origin: Exclude<OriginFilter, 'all'>): { label: string; tone: string } {
    return ORIGIN_LABEL[origin];
  }

  protected bandLabel(entry: TimelineEntryView): { label: string; tone: string } | null {
    return bandChip(entry.risk_band);
  }

  protected outcomeLabel(entry: TimelineEntryView): { label: string; tone: string } {
    return outcomeChip(entry.outcome, entry.outcome_window_end);
  }

  /** Scroll target of the sparkline jumps: the epoch element by id. */
  elementFor(predictionId: string): HTMLElement | null {
    const items = this.host.nativeElement.querySelectorAll<HTMLElement>('[data-tl-id]');
    for (const item of items) {
      if (item.dataset['tlId'] === predictionId) {
        return item;
      }
    }
    return null;
  }
}
