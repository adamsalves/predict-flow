import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';

import type { components } from '../../../../types/api-schema';
import { formatDate, formatDateTime, formatPct } from '../format';
import { bandChip, ORIGIN_LABEL } from '../labels';
import { outcomeChip } from '../outcome.helpers';
import { CountUpDirective } from '../ui/count-up';
import { UiBadge } from '../ui/badge';
import { FactorsView } from './factors-view';

type PredictionSummary = components['schemas']['PredictionSummary'];
type LocalExplanation = components['schemas']['LocalExplanation'];

/** Outcome window of the epoch (only the timeline entries carry it). */
export interface OutcomeWindow {
  start: string | null;
  end: string | null;
}

/**
 * One current-prediction card of the 360 view (issue #25): the animated
 * probability with the threshold meter, the payload identity (model+version,
 * score_at, prediction id in mono), the outcome window and the factor block
 * of the epoch. The factors and the window ride with the TIMELINE entry of
 * the same prediction (the current_predictions section of the detail carries
 * the summary only) — the caller resolves and passes them; without the epoch
 * the card honestly renders no factors and no window.
 */
@Component({
  selector: 'app-prediction-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [UiBadge, CountUpDirective, FactorsView],
  templateUrl: './prediction-card.html',
  styleUrl: './prediction-card.css',
})
export class PredictionCard {
  /** Heading above the card (the origin is announced by the badge). */
  readonly heading = input.required<string>();
  readonly prediction = input.required<PredictionSummary>();
  /** Factor block of this epoch, or null when the listing serves none. */
  readonly factors = input<LocalExplanation | null>(null);
  /** Outcome window of this epoch, or null (historical/backfill rows). */
  readonly window = input<OutcomeWindow | null>(null);
  /** "Registrar outcome" pressed: the section opens its outcome form. */
  readonly outcomeRequested = output<void>();

  protected readonly fmt = { pct: formatPct, dateTime: formatDateTime, date: formatDate };

  protected readonly origin = computed(() => ORIGIN_LABEL[this.prediction().data_origin]);
  protected readonly band = computed(() => bandChip(this.prediction().risk_band));
  protected readonly chip = computed(() =>
    outcomeChip(this.prediction().outcome, this.window()?.end ?? null),
  );
  protected readonly probabilityPct = computed(() => {
    // One decimal keeps the inline style readable (37.1% not 37.142857…%).
    return Math.round(this.prediction().churn_probability * 1000) / 10;
  });
  /** Raw decision threshold (payload), or null when the row carries none. */
  protected readonly threshold = computed(() => this.prediction().decision_threshold ?? null);
  protected readonly thresholdPct = computed(() => {
    const threshold = this.threshold();
    return threshold === null ? null : Math.round(threshold * 1000) / 10;
  });

  /** Accessible description of the meter (WCAG alternative to the graphic). */
  protected readonly meterAria = computed(() => {
    const threshold = this.threshold();
    const base = `probabilidade de churn ${formatPct(this.prediction().churn_probability)}`;
    return threshold === null ? base : `${base}, limiar ${formatPct(threshold)}`;
  });

  /** The tip text over the threshold marker (hover and focus reveal it). */
  protected readonly thresholdTip = computed(() => {
    const threshold = this.threshold();
    return threshold === null ? null : `limiar ${formatPct(threshold)} · acima → banda alta`;
  });

  protected readonly isHighBand = computed(() => this.prediction().risk_band === 'high');
}
