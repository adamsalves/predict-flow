import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import type { components } from '../../../../types/api-schema';
import { OutcomeWindow, PredictionCard } from './prediction-card';

type PredictionSummary = components['schemas']['PredictionSummary'];
type CustomerTimelineEntry = components['schemas']['CustomerTimelineEntry'];
type LocalExplanation = components['schemas']['LocalExplanation'];

/** What a card needs from its epoch: the factors and the outcome window. */
interface EpochInfo {
  factors: LocalExplanation;
  outcome_window_start: string | null;
  outcome_window_end: string | null;
}

/**
 * The customer's current predictions, one card per origin (issue #25). The
 * detail's `current_predictions` carry the summary only — each card's
 * factors and outcome window come from the SAME prediction's timeline entry
 * (the epoch of that prediction), so the card never renders factors of
 * another epoch.
 */
@Component({
  selector: 'app-current-predictions-section',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [PredictionCard],
  templateUrl: './current-predictions-section.html',
})
export class CurrentPredictionsSection {
  readonly predictions = input.required<PredictionSummary[]>();
  /** The detail's timeline entries: the epoch source for factors + window. */
  readonly epochs = input.required<CustomerTimelineEntry[]>();

  private readonly epochsById = computed(() => {
    const byId = new Map<string, EpochInfo>();
    for (const epoch of this.epochs()) {
      byId.set(epoch.prediction_id, {
        factors: epoch.factors,
        outcome_window_start: epoch.outcome_window_start,
        outcome_window_end: epoch.outcome_window_end,
      });
    }
    return byId;
  });

  protected factorsOf(prediction: PredictionSummary): LocalExplanation | null {
    return this.epochsById().get(prediction.prediction_id)?.factors ?? null;
  }

  protected windowOf(prediction: PredictionSummary): OutcomeWindow | null {
    const epoch = this.epochsById().get(prediction.prediction_id);
    if (epoch === undefined) {
      return null;
    }
    return { start: epoch.outcome_window_start, end: epoch.outcome_window_end };
  }

  protected heading(index: number): string {
    return index === 0 ? 'Predição vigente' : 'Predição vigente (outra origem)';
  }
}
