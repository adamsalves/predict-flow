import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import type { components } from '../../../../types/api-schema';
import { formatCost, formatDateTime } from '../format';
import { ACTION_TYPE_LABEL, DECISION_LABEL, STATUS_LABEL } from '../labels';
import { UiBadge } from '../ui/badge';

type RetentionActionSummary = components['schemas']['RetentionActionSummary'];

/**
 * Read-only listing of the customer's retention actions (issue #25 PR 1):
 * decision, status, owner, SLA, reason, execution, cost (pure text, D6),
 * notes, suggestion + source and the version. The internal `customer_id`
 * (a uuid) is NEVER rendered (D6). Action events are not part of this
 * read-only summary contract — they ride with the mutation responses
 * (RetentionActionDetail) and arrive with PR 2.
 */
@Component({
  selector: 'app-actions-section',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [UiBadge],
  templateUrl: './actions-section.html',
  styleUrl: './actions-section.css',
})
export class ActionsSection {
  readonly actions = input.required<RetentionActionSummary[]>();

  protected readonly fmt = { cost: formatCost, dateTime: formatDateTime };

  protected typeLabel(action: RetentionActionSummary): string | null {
    return action.action_type === null ? null : ACTION_TYPE_LABEL[action.action_type];
  }

  protected decisionLabel(action: RetentionActionSummary): string {
    return DECISION_LABEL[action.decision];
  }

  protected statusLabel(action: RetentionActionSummary): { label: string; tone: string } | null {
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
}
