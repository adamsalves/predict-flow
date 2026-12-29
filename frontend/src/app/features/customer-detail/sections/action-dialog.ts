import { ChangeDetectionStrategy, Component, inject, input, output, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { AbstractControl, FormControl, FormGroup, ReactiveFormsModule, ValidationErrors, ValidatorFn, Validators } from '@angular/forms';

import type { components } from '../../../../types/api-schema';
import { ApiError } from '../../../core/api-error';
import {
  buildActionCreateRequest,
  decisionRules,
  describeMutationFailure,
  newIdempotencyKey,
  suggestionPairValidator,
} from '../actions.helpers';
import { CustomerDetailService } from '../customer-detail.service';
import { formatDateTime, formatPct } from '../format';
import { ACTION_TYPE_LABEL, DECISION_LABEL, ORIGIN_LABEL } from '../labels';
import { DialogTrap } from '../ui/dialog-trap';
import { formPulse } from './form.pulse';

type ActionDecision = components['schemas']['ActionDecision'];
type ActionType = components['schemas']['ActionType'];
type PredictionSummary = components['schemas']['PredictionSummary'];
type RetentionActionDetail = components['schemas']['RetentionActionDetail'];

const DECISIONS: ActionDecision[] = ['direct', 'accepted', 'adjusted', 'rejected', 'manual_review'];
const ACTION_TYPES: ActionType[] = ['call', 'email', 'offer_discount', 'plan_change'];
const AUTHOR_MAX = 128;
const FREE_TEXT_MAX = 1000;
const REQUIRED_TEXT = [Validators.required, Validators.pattern(/\S/)];
/** D6: the backend takes a Decimal — the client prevents the comma 422. */
const COST_PATTERN = /^\d+(\.\d+)?$/;

/** The control shape of the create form (typed reactive forms, no any). */
interface ActionControls {
  prediction_id: FormControl<string>;
  decision: FormControl<ActionDecision | ''>;
  decision_reason: FormControl<string>;
  suggestion_source: FormControl<string>;
  suggested_action_type: FormControl<ActionType | ''>;
  action_type: FormControl<ActionType | ''>;
  owner: FormControl<string>;
  sla_due_at: FormControl<string>;
  eligibility: FormControl<string>;
  estimated_cost: FormControl<string>;
  notes: FormControl<string>;
  created_by: FormControl<string>;
}

/** Non-nullable text control: reset keeps the '' value, never null. */
function textControl(validators: ValidatorFn[]): FormControl<string> {
  return new FormControl<string>('', { validators, nonNullable: true });
}

/**
 * The create-action dialog of the customer 360 (issue #25 PR 2): reactive
 * form whose conditional fields mirror the backend model validator —
 * executable decisions demand action_type + owner, accepted/adjusted cite
 * the suggestion pair, rejected demands a reason, direct never cites a
 * suggestion. `estimated_cost` travels as pure text (D6) and every submit
 * carries a FRESH Idempotency-Key (D3), so a 200 replay is just success.
 */
@Component({
  selector: 'app-action-dialog',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ReactiveFormsModule, DialogTrap],
  templateUrl: './action-dialog.html',
  styleUrls: ['dialog.css'],
})
export class ActionDialog {
  /** The customer's current predictions: the selectable targets. */
  readonly predictions = input.required<PredictionSummary[]>();
  /** Cancel/Escape: the host removes the dialog from the DOM. */
  readonly closed = output<void>();
  /** The stored detail (201 create or 200 replay) after a successful post. */
  readonly created = output<RetentionActionDetail>();

  protected readonly decisions = DECISIONS;
  protected readonly actionTypes = ACTION_TYPES;
  protected readonly decisionLabel = DECISION_LABEL;
  protected readonly typeLabel = ACTION_TYPE_LABEL;

  private readonly api = inject(CustomerDetailService);

  protected readonly form = new FormGroup<ActionControls>(
    {
      prediction_id: textControl(REQUIRED_TEXT),
      decision: new FormControl<ActionDecision | ''>('', {
        validators: [Validators.required],
        nonNullable: true,
      }),
      decision_reason: textControl([Validators.maxLength(FREE_TEXT_MAX)]),
      suggestion_source: textControl([Validators.maxLength(FREE_TEXT_MAX)]),
      suggested_action_type: new FormControl<ActionType | ''>('', { nonNullable: true }),
      action_type: new FormControl<ActionType | ''>('', { nonNullable: true }),
      owner: textControl([Validators.maxLength(AUTHOR_MAX)]),
      sla_due_at: textControl([]),
      eligibility: textControl([Validators.maxLength(FREE_TEXT_MAX)]),
      estimated_cost: textControl([Validators.pattern(COST_PATTERN)]),
      notes: textControl([Validators.maxLength(FREE_TEXT_MAX)]),
      created_by: textControl([...REQUIRED_TEXT, Validators.maxLength(AUTHOR_MAX)]),
    },
    {
      validators: [(control: AbstractControl): ValidationErrors | null => suggestionPairValidator(control.value)],
    },
  );

  /** The conditional rules of the picked decision (starts with none picked). */
  protected readonly rules = signal(decisionRules(''));
  protected readonly submitting = signal(false);
  protected readonly submitted = signal(false);
  protected readonly failure = signal<ApiError | null>(null);
  private readonly pulse = formPulse(this.form);

  constructor() {
    this.syncDecision();
    this.form.controls.decision.valueChanges.pipe(takeUntilDestroyed()).subscribe((decision) => {
      this.rules.set(decisionRules(decision));
      this.syncDecision();
    });
  }

  /** The failure text of the last rejected submit (explanation + envelope). */
  protected failureText(failure: ApiError): string {
    return describeMutationFailure(failure);
  }

  /** The group-level guard: the suggestion pair is never one-legged. */
  protected suggestionIncomplete(): boolean {
    this.pulse();
    return this.form.hasError('suggestion_incomplete');
  }

  /** Submit disabled while the form is invalid or a mutation is in flight. */
  protected canSubmit(): boolean {
    this.pulse();
    return this.form.valid && !this.submitting();
  }

  /** Live error text: invalid after touch or a submit attempt (D9 ao vivo). */
  protected showError(name: keyof ActionControls): boolean {
    this.pulse();
    const control = this.form.controls[name];
    return control.invalid && (control.touched || this.submitted());
  }

  /** The honest option label of a target prediction (D13: payload data). */
  protected predictionLabel(prediction: PredictionSummary): string {
    return `${ORIGIN_LABEL[prediction.data_origin].label} · ${formatDateTime(prediction.score_at)} · ${formatPct(prediction.churn_probability)}`;
  }

  protected close(): void {
    this.closed.emit();
  }

  /**
   * The template's submit handler (public for the harness specs): the body
   * builder is the gate — a submission it cannot build simply never leaves.
   */
  submit(): void {
    this.submitted.set(true);
    const body = buildActionCreateRequest(this.form.value);
    if (body === null) {
      return;
    }
    this.submitting.set(true);
    this.failure.set(null);
    this.api.createAction(body, newIdempotencyKey()).subscribe({
      next: (detail) => this.created.emit(detail),
      error: (error: unknown) => {
        this.submitting.set(false);
        this.failure.set(error instanceof ApiError ? error : unknownFailure(error));
      },
    });
  }

  /** Enables/resets the conditional fields of the picked decision. */
  private syncDecision(): void {
    const rules = this.rules();
    const controls = this.form.controls;
    this.setConditional(controls.action_type, rules.allowsAction, rules.allowsAction);
    this.setConditional(controls.owner, rules.allowsAction, rules.allowsAction);
    this.setConditional(controls.suggestion_source, rules.allowsSuggestion, rules.requiresSuggestion);
    this.setConditional(controls.suggested_action_type, rules.allowsSuggestion, rules.requiresSuggestion);
    const reason = controls.decision_reason;
    reason.setValidators(
      rules.requiresReason ? [...REQUIRED_TEXT, Validators.maxLength(FREE_TEXT_MAX)] : [Validators.maxLength(FREE_TEXT_MAX)],
    );
    reason.updateValueAndValidity({ emitEvent: false });
    if (!rules.allowsAction) {
      controls.action_type.reset('', { emitEvent: false });
      controls.owner.reset('', { emitEvent: false });
    }
    if (!rules.allowsSuggestion) {
      controls.suggestion_source.reset('', { emitEvent: false });
      controls.suggested_action_type.reset('', { emitEvent: false });
    }
  }

  private setConditional<T extends string>(
    control: FormControl<T>,
    enabled: boolean,
    required: boolean,
  ): void {
    control.setValidators(enabled && required ? [...REQUIRED_TEXT] : []);
    if (enabled) {
      control.enable({ emitEvent: false });
    } else {
      control.disable({ emitEvent: false });
    }
    control.updateValueAndValidity({ emitEvent: false });
  }
}

/** The non-ApiError fallback (transport/client bug) of the submit path. */
function unknownFailure(error: unknown): ApiError {
  return new ApiError({ code: 'unknown', message: `Falha ao registrar a ação: ${String(error)}`, requestId: null });
}
