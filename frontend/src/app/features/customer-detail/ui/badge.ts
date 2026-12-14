import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import { BadgeTone } from '../labels';

/**
 * Presentational badge (shared on the 4th use, ADR-0008/D1): one pill used by
 * the profile, services, predictions, timeline and actions sections of the
 * 360 view. Tones map to the global `.app-badge-*` classes built on the
 * semantic tokens of styles.css.
 */
@Component({
  selector: 'app-ui-badge',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <span [class]="badgeClass()">
      @if (live()) {
        <span class="app-badge-dot" aria-hidden="true"></span>
      }
      {{ label() }}
    </span>
  `,
})
export class UiBadge {
  /** pt-BR display label. */
  readonly label = input.required<string>();
  /** Visual tone of the pill. */
  readonly tone = input.required<BadgeTone>();
  /** Pulsing dot for the live (prospective) provenance. */
  readonly live = input<boolean>(false);

  protected readonly badgeClass = computed(() => `app-badge app-badge-${this.tone()}`);
}
