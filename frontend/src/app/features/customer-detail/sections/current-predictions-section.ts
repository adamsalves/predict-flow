import { ChangeDetectionStrategy, Component, computed, inject, input, output, signal } from '@angular/core';
import { FormControl, FormGroup, ReactiveFormsModule, Validators } from '@angular/forms';

import type { components } from '../../../../types/api-schema';
import { ApiError } from '../../../core/api-error';
import { buildOutcomeRequest, describeMutationFailure, newIdempotencyKey } from '../actions.helpers';
import { CustomerDetailService } from '../customer-detail.service';
import { CustomerDetailStore } from '../customer-detail.store';
import { formatDateTime, formatPct } from '../format';
import { ORIGIN_LABEL } from '../labels';
import { formPulse } from './form.pulse';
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

interface OutcomeControls {
  actual_churn: FormControl<boolean | ''>;
  observed_at: FormControl<string>;
  recorded_by: FormControl<string>;
}

/**
 * The customer's current predictions, one card per origin (issue #25). The
 * detail's `current_predictions` carry the summary only — each card's
 * factors and outcome window come from the SAME prediction's timeline entry
 * (the epoch of that prediction), so the card never renders factors of
 * another epoch. PR 2 adds the outcome form below the cards: the PATCH
 * carries the loaded outcome_version as expected_version, observed_at goes
 * datetime-local → UTC with an explicit offset and a fresh Idempotency-Key
 * per submit; the named immaturity 409 is surfaced with its explanation.
 */
@Component({
  selector: 'app-current-predictions-section',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ReactiveFormsModule, PredictionCard],
  templateUrl: './current-predictions-section.html',
  styleUrls: ['dialog.css'],
})
export class CurrentPredictionsSection {
  readonly predictions = input.required<PredictionSummary[]>();
  /** The detail's timeline entries: the epoch source for factors + window. */
  readonly epochs = input.required<CustomerTimelineEntry[]>();
  /** One outcome mutation succeeded: the page silently refreshes. */
  readonly changed = output<void>();

  private readonly api = inject(CustomerDetailService);
  /** The feature's own store: silently refreshed on a concurrency 409. */
  private readonly store = inject(CustomerDetailStore);

  protected readonly outcomeTarget = signal<PredictionSummary | null>(null);
  protected readonly outcomeWindowEnd = signal<string | null>(null);
  protected readonly outcomeForm = new FormGroup<OutcomeControls>({
    actual_churn: new FormControl<boolean | ''>('', { validators: [Validators.required], nonNullable: true }),
    observed_at: new FormControl<string>('', { nonNullable: true }),
    recorded_by: new FormControl<string>('', {
      validators: [Validators.required, Validators.pattern(/\S/), Validators.maxLength(128)],
      nonNullable: true,
    }),
  });
  protected readonly outcomeFailure = signal<ApiError | null>(null);

  /** The failure text of the last rejected outcome (explanation + envelope). */
  protected failureText(failure: ApiError): string {
    return describeMutationFailure(failure);
  }
  protected readonly outcomeSubmitting = signal(false);
  protected readonly outcomeSubmitted = signal(false);
  private readonly outcomePulse = formPulse(this.outcomeForm);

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

  protected readonly fmt = { dateTime: formatDateTime, pct: formatPct };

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

  /** The honest option label of a prediction card's outcome target (D13). */
  protected outcomeLabel(prediction: PredictionSummary): string {
    return `${ORIGIN_LABEL[prediction.data_origin].label} · ${formatDateTime(prediction.score_at)} · ${formatPct(prediction.churn_probability)}`;
  }

  protected openOutcome(prediction: PredictionSummary): void {
    this.outcomeForm.reset({ actual_churn: '', observed_at: '', recorded_by: '' });
    this.outcomeSubmitted.set(false);
    this.outcomeFailure.set(null);
    // A in-flight submitting of a PREVIOUS submission must not leak into the
    // reopened form: only the error handler releases the signal, so the
    // reopen is the last chance to unblock the next mutation.
    this.outcomeSubmitting.set(false);
    this.outcomeTarget.set(prediction);
    this.outcomeWindowEnd.set(this.epochsById().get(prediction.prediction_id)?.outcome_window_end ?? null);
  }

  protected closeOutcome(): void {
    this.outcomeTarget.set(null);
  }

  protected outcomeCanSubmit(): boolean {
    this.outcomePulse();
    return this.outcomeForm.valid && !this.outcomeSubmitting();
  }

  protected showOutcomeError(name: keyof OutcomeControls): boolean {
    this.outcomePulse();
    const control = this.outcomeForm.controls[name];
    return control.invalid && (control.touched || this.outcomeSubmitted());
  }

  /** The template's submit handler (public for the harness specs). */
  submitOutcome(): void {
    this.outcomeSubmitted.set(true);
    const target = this.outcomeTarget();
    if (target === null) {
      return;
    }
    const body = buildOutcomeRequest(this.outcomeForm.value, target.outcome.outcome_version);
    if (body === null) {
      return;
    }
    this.outcomeSubmitting.set(true);
    this.outcomeFailure.set(null);
    this.api.patchOutcome(target.prediction_id, body, newIdempotencyKey()).subscribe({
      next: () => {
        this.closeOutcome();
        this.changed.emit();
      },
      error: (error: unknown) => {
        this.outcomeSubmitting.set(false);
        const failure = error instanceof ApiError ? error : unknownFailure(error);
        this.outcomeFailure.set(failure);
        // A concurrency 409 means the STORED state moved on: silently
        // refresh the feature store so the reopen starts from the current
        // version instead of looping 409s. The named immaturity 409 keeps
        // the loaded version valid — NO refresh for it (the window just
        // isn't mature yet; the state itself never changed).
        if (failure.code === 'concurrency_conflict') {
          this.store.refresh();
        }
      },
    });
  }
}

/** The non-ApiError fallback (transport/client bug) of the patch path. */
function unknownFailure(error: unknown): ApiError {
  return new ApiError({ code: 'unknown', message: `Falha ao registrar o outcome: ${String(error)}`, requestId: null });
}
