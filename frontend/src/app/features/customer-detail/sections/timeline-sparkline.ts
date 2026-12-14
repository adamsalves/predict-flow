import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';

import { SparkPoint, sparklineLayout } from '../sparkline.helpers';
import { TimelineEntryView } from '../timeline.types';

/**
 * Probability sparkline of the timeline (issue #25): a small SVG with one
 * clickable, keyboard-activatable point per epoch and the dashed threshold
 * line. Clicking (or pressing Enter/Space) emits the epoch id so the parent
 * scrolls to and expands that entry.
 */
@Component({
  selector: 'app-timeline-sparkline',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (layout().points.length > 0) {
      <div class="cd-spark-wrap">
        <svg
          class="cd-spark"
          width="420"
          height="64"
          role="img"
          [attr.aria-label]="'probabilidade de churn ao longo do tempo, ' + layout().points.length + ' pontuações'"
        >
          @if (layout().thresholdY !== null) {
            <line
              class="cd-spark-thr"
              x1="26"
              [attr.y1]="layout().thresholdY"
              x2="394"
              [attr.y2]="layout().thresholdY"
            ></line>
          }
          <path class="cd-spark-line" [attr.d]="layout().path" />
          @for (point of layout().points; track point.prediction_id) {
            <circle
              class="cd-spark-pt"
              tabindex="0"
              role="button"
              [attr.cx]="point.cx"
              [attr.cy]="point.cy"
              r="4.5"
              [attr.aria-label]="point.title"
              [title]="point.title"
              (click)="activate(point)"
              (keydown.enter)="activate(point)"
              (keydown.space)="activate(point)"
            ></circle>
          }
          <text class="cd-spark-ax" x="26" y="62">{{ layout().startLabel }}</text>
          <text class="cd-spark-ax" x="354" y="62" text-anchor="end">{{ layout().endLabel }}</text>
        </svg>
        <p class="app-meta">
          probabilidade por pontuação · linha tracejada = limiar · clique num ponto pula para a época
        </p>
      </div>
    }
  `,
  styles: `
    .cd-spark-wrap {
      display: flex;
      align-items: center;
      gap: 14px;
      margin: 4px 0 12px;
      flex-wrap: wrap;
    }

    .cd-spark-pt {
      fill: var(--app-focus-ring-color);
      cursor: pointer;
    }

    .cd-spark-pt:hover {
      fill: var(--app-focus-text-strong);
    }

    .cd-spark-line {
      fill: none;
      stroke: var(--app-focus-ring-color);
      stroke-width: 2;
    }

    .cd-spark-thr {
      stroke: var(--app-surface-muted);
      stroke-dasharray: 4 3;
    }

    .cd-spark-ax {
      font-size: 9px;
      fill: var(--app-text-muted);
    }
  `,
})
export class TimelineSparkline {
  /** The loaded epochs (≥2 render the graphic). */
  readonly entries = input.required<TimelineEntryView[]>();
  /** Threshold of the newest epoch (dashed line), or null. */
  readonly threshold = input<number | null>(null);
  /** The epoch the analyst activated — the parent scrolls to it. */
  readonly jump = output<string>();

  protected readonly layout = computed(() => sparklineLayout(this.entries(), this.threshold()));

  protected activate(point: SparkPoint): void {
    this.jump.emit(point.prediction_id);
  }
}
