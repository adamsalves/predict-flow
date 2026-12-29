import { ChangeDetectionStrategy, Component, computed, inject, input, output, signal } from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { FormControl, FormGroup, ReactiveFormsModule, Validators } from '@angular/forms';

import type { components } from '../../../../types/api-schema';
import { ApiError } from '../../../core/api-error';
import {
  buildActionPatchRequest,
  describeMutationFailure,
  newIdempotencyKey,
  payloadValueText,
} from '../actions.helpers';
import { CustomerDetailService } from '../customer-detail.service';
import { CustomerDetailStore } from '../customer-detail.store';
import { formatCost, formatDateTime } from '../format';
import { ACTION_EVENT_TYPE_LABEL, ACTION_TYPE_LABEL, DECISION_LABEL, STATUS_LABEL } from '../labels';
import { UiBadge } from '../ui/badge';
import { ActionDialog } from './action-dialog';
import { formPulse } from './form.pulse';

type ActionStatus = components['schemas']['ActionStatus'];
type PredictionSummary = components['schemas']['PredictionSummary'];
type RetentionActionDetail = components['schemas']['RetentionActionDetail'];
type RetentionActionSummary = components['schemas']['RetentionActionSummary'];

const AUTHOR_MAX = 128;
const FREE_TEXT_MAX = 1000;
const REQUIRED_TEXT = [Validators.required, Validators.pattern(/\S/)];
/** The lifecycle moves of one planned action (planned is the birth state). */
const TRANSITION_STATUSES: ActionStatus[] = ['done', 'cancelled', 'failed'];

/** The expander state of one action's append-only history. */
interface ActionHistory {
  id: string | null;
  phase: 'loading' | 'ready' | 'error';
  detail: RetentionActionDetail | null;
}

interface TransitionControls {
  status: FormControl<ActionStatus | ''>;
  status_reason: FormControl<string>;
  updated_by: FormControl<string>;
}

/**
 * The retention actions section of the customer 360 (issue #25): the PR 1
 * read-only listing gains the mutation loop of PR 2 — the create dialog
 * ("Registrar ação" over the customer's current predictions), the inline
 * transition form of a planned action (PATCH with the loaded
 * expected_version; cancelled/failed demand a reason) and the append-only
 * history expander fed by GET /api/v1/actions/{id} (oldest first). Every
 * mutation success emits `changed`: the page refreshes the store so the
 * next expected_version is fresh. The internal customer_id (a uuid) is
 * NEVER rendered (D6).
 */
@Component({
  selector: 'app-actions-section',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ReactiveFormsModule, UiBadge, ActionDialog],
  templateUrl: './actions-section.html',
  styleUrls: ['./actions-section.css', 'dialog.css'],
})
export class ActionsSection {
  readonly actions = input.required<RetentionActionSummary[]>();
  /** The customer's current predictions: the selectable create targets. */
  readonly predictions = input<PredictionSummary[]>([]);
  /** One mutation succeeded: the page silently refreshes the store. */
  readonly changed = output<void>();

  private readonly api = inject(CustomerDetailService);
  /** The feature's own store: silently refreshed on a concurrency 409. */
  private readonly store = inject(CustomerDetailStore);

  protected readonly transitionStatuses = TRANSITION_STATUSES;
  protected readonly statusLabels = STATUS_LABEL;
  protected readonly eventTypeLabel = ACTION_EVENT_TYPE_LABEL;

  protected readonly createOpen = signal(false);

  protected readonly transitionTarget = signal<RetentionActionSummary | null>(null);
  protected readonly transitionForm = new FormGroup<TransitionControls>(
    {
      status: new FormControl<ActionStatus | ''>('', {
        validators: [Validators.required],
        nonNullable: true,
      }),
      status_reason: new FormControl<string>('', {
        validators: [Validators.maxLength(FREE_TEXT_MAX)],
        nonNullable: true,
      }),
      updated_by: new FormControl<string>('', {
        validators: [...REQUIRED_TEXT, Validators.maxLength(AUTHOR_MAX)],
        nonNullable: true,
      }),
    },
  );
  private readonly transitionStatus = toSignal(this.transitionForm.controls.status.valueChanges, {
    initialValue: '' as ActionStatus | '',
  });
  /** cancelled/failed transitions demand the reason (backend validator). */
  protected readonly transitionReasonRequired = computed(
    () => this.transitionStatus() === 'cancelled' || this.transitionStatus() === 'failed',
  );
  protected readonly transitionFailure = signal<ApiError | null>(null);

  /** The failure text of the last rejected transition (explanation + envelope). */
  protected failureText(failure: ApiError): string {
    return describeMutationFailure(failure);
  }
  protected readonly transitionSubmitting = signal(false);
  protected readonly transitionSubmitted = signal(false);
  private readonly transitionPulse = formPulse(this.transitionForm);

  protected readonly history = signal<ActionHistory>({ id: null, phase: 'loading', detail: null });

  protected readonly fmt = { cost: formatCost, dateTime: formatDateTime };

  constructor() {
    this.transitionForm.controls.status.valueChanges.pipe(takeUntilDestroyed()).subscribe((status) => {
      const required = status === 'cancelled' || status === 'failed';
      const reason = this.transitionForm.controls.status_reason;
      reason.setValidators(
        required ? [...REQUIRED_TEXT, Validators.maxLength(FREE_TEXT_MAX)] : [Validators.maxLength(FREE_TEXT_MAX)],
      );
      reason.updateValueAndValidity({ emitEvent: false });
      if (!required) {
        reason.reset('', { emitEvent: false });
      }
    });
  }

  protected typeLabel(action: RetentionActionSummary): string | null {
    return action.action_type === null ? null : ACTION_TYPE_LABEL[action.action_type];
  }

  protected decisionLabel(action: RetentionActionSummary): string {
    return DECISION_LABEL[action.decision];
  }

  protected statusLabelOf(action: RetentionActionSummary): { label: string; tone: string } | null {
    return action.status === null ? null : STATUS_LABEL[action.status];
  }

  /** Suggestion with its bundled source, or null when the action has none. */
  protected suggestionLabel(action: RetentionActionSummary): string | null {
    if (action.suggested_action_type === null) {
      return null;
    }
    const type = ACTION_TYPE_LABEL[action.suggested_action_type];
    return action.suggestion_source === null ? type : `${type} (fonte: ${action.suggestion_source})`;
  }

  /** The audited payload of one event, rendered honestly (D13). */
  protected payloadText(payload: Record<string, components['schemas']['JsonValue']>): string {
    return Object.entries(payload)
      .map(([key, value]) => `${key}: ${payloadValueText(value)}`)
      .join('; ');
  }

  // -- create dialog ---------------------------------------------------------

  protected openCreate(): void {
    this.createOpen.set(true);
  }

  protected closeCreate(): void {
    this.createOpen.set(false);
  }

  /** A stored (or replayed) action: close the dialog, refresh the section. */
  protected onCreated(): void {
    this.createOpen.set(false);
    this.changed.emit();
  }

  // -- transition form -------------------------------------------------------

  protected openTransition(action: RetentionActionSummary): void {
    this.transitionForm.reset({ status: '', status_reason: '', updated_by: '' });
    this.transitionSubmitted.set(false);
    this.transitionFailure.set(null);
    // A in-flight submitting of a PREVIOUS submission must not leak into the
    // reopened form: only the error handler releases the signal, so the
    // reopen is the last chance to unblock the next mutation.
    this.transitionSubmitting.set(false);
    this.transitionTarget.set(action);
  }

  protected closeTransition(): void {
    this.transitionTarget.set(null);
  }

  protected transitionCanSubmit(): boolean {
    this.transitionPulse();
    return this.transitionForm.valid && !this.transitionSubmitting();
  }

  protected showTransitionError(name: keyof TransitionControls): boolean {
    this.transitionPulse();
    const control = this.transitionForm.controls[name];
    return control.invalid && (control.touched || this.transitionSubmitted());
  }

  /** The template's submit handler (public for the harness specs). */
  submitTransition(): void {
    this.transitionSubmitted.set(true);
    const target = this.transitionTarget();
    if (target === null) {
      return;
    }
    const body = buildActionPatchRequest(this.transitionForm.value, target.version);
    if (body === null) {
      return;
    }
    this.transitionSubmitting.set(true);
    this.transitionFailure.set(null);
    this.api.patchAction(target.id, body, newIdempotencyKey()).subscribe({
      next: () => {
        this.closeTransition();
        // An open expander for the transitioned action still shows the OLD
        // append-only events: re-fetch the detail so the fresh state lands
        // without a manual toggle. The id guard inside fetchHistory already
        // discards a late answer for an expander closed meanwhile.
        if (this.history().id === target.id) {
          this.fetchHistory(target.id);
        }
        this.changed.emit();
      },
      error: (error: unknown) => {
        this.transitionSubmitting.set(false);
        const failure = error instanceof ApiError ? error : unknownFailure(error);
        this.transitionFailure.set(failure);
        // A concurrency 409 means the STORED state moved on: silently
        // refresh the feature store so the reopen starts from the current
        // version instead of looping 409s (the rendered message promises
        // "feche e reabra para partir da versão atual"). Other 409s keep
        // the loaded version valid — no refresh for them.
        if (failure.code === 'concurrency_conflict') {
          this.store.refresh();
        }
      },
    });
  }

  // -- history expander ------------------------------------------------------

  protected isHistoryOpen(action: RetentionActionSummary): boolean {
    return this.history().id === action.id;
  }

  /**
   * One open expander at a time: toggling closed is instant, opening
   * fetches the detail fresh (versions and events change) and a late answer
   * for an already-closed expander is discarded.
   */
  protected toggleHistory(action: RetentionActionSummary): void {
    if (this.isHistoryOpen(action)) {
      this.history.set({ id: null, phase: 'loading', detail: null });
      return;
    }
    this.history.set({ id: action.id, phase: 'loading', detail: null });
    this.fetchHistory(action.id);
  }

  /** Loads the detail into the expander (an id-guard drops late answers). */
  private fetchHistory(actionId: string): void {
    this.api.getAction(actionId).subscribe({
      next: (detail) => {
        if (this.history().id === actionId) {
          this.history.set({ id: actionId, phase: 'ready', detail });
        }
      },
      error: () => {
        if (this.history().id === actionId) {
          this.history.set({ id: actionId, phase: 'error', detail: null });
        }
      },
    });
  }
}

/** The non-ApiError fallback (transport/client bug) of the patch path. */
function unknownFailure(error: unknown): ApiError {
  return new ApiError({ code: 'unknown', message: `Falha ao transicionar a ação: ${String(error)}`, requestId: null });
}
