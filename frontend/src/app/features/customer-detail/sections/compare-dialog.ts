import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  OnDestroy,
  afterNextRender,
  computed,
  inject,
  input,
  output,
} from '@angular/core';

import { CompareRow, canCompareEpochs, compareEpochs } from '../compare.helpers';
import { formatDateTime, formatPct } from '../format';
import { ORIGIN_LABEL } from '../labels';
import { TimelineEntryView } from '../timeline.types';

/** Either the diff table or the honest impossibility message (ADR-0018). */
interface CompareState {
  rows: CompareRow[] | null;
  error: string | null;
  /** The comparable pair's method/unit (null in the error states). */
  method: string | null;
  unit: string | null;
}

/**
 * Modal diff of two selected epochs (issue #25, ADR-0018): one row per
 * feature across the union of both top-k lists with the signed Δ. Epochs
 * with different methods/units (or without factors) render the honest
 * impossibility message instead of a table. Escape and the close button
 * both dismiss; the dialog takes focus on open, Tab/Shift+Tab wrap inside
 * it and focus returns to the opener on close (A8 review finding).
 */
@Component({
  selector: 'app-compare-dialog',
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './compare-dialog.html',
  styleUrl: './compare-dialog.css',
})
export class CompareDialog implements OnDestroy {
  readonly epochA = input.required<TimelineEntryView>();
  readonly epochB = input.required<TimelineEntryView>();
  readonly closed = output<void>();

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  /** The element focus returns to when the dialog closes (the opener). */
  private restoreTo: HTMLElement | null = null;

  protected readonly fmt = { dateTime: formatDateTime, pct: formatPct };

  constructor() {
    afterNextRender(() => {
      // Focus trap: whoever held focus before the dialog opened gets it
      // back on close; the dialog itself takes focus on open (keyboard
      // entry point).
      const active = document.activeElement;
      this.restoreTo = active instanceof HTMLElement ? active : null;
      this.host.nativeElement.querySelector<HTMLElement>('.cd-dialog')?.focus();
    });
  }

  ngOnDestroy(): void {
    // Focusing a detached element is a no-op per the HTML spec: if the
    // whole page already left the DOM there is nothing worth restoring.
    this.restoreTo?.focus();
  }

  /**
   * Keyboard trap (WCAG 2.1.2): Tab and Shift+Tab wrap inside the dialog
   * instead of escaping to the page behind the overlay. The template binds
   * both `keydown.tab` and `keydown.shift.tab` — Angular matches key
   * bindings exactly (Shift+Tab does not fire the bare binding).
   */
  protected trapTab(event: KeyboardEvent): void {
    const focusables = Array.from(
      this.host.nativeElement.querySelectorAll<HTMLElement>(
        'button:not([disabled]), a[href], input:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    );
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === this.host.nativeElement.querySelector('.cd-dialog'))) {
      event.preventDefault();
      last?.focus();
      return;
    }
    if (!event.shiftKey && active === last) {
      event.preventDefault();
      first?.focus();
    }
  }

  protected readonly originLabel = (origin: TimelineEntryView['data_origin']): { label: string; tone: string } =>
    ORIGIN_LABEL[origin];

  protected close(): void {
    this.closed.emit();
  }

  protected readonly state = computed<CompareState>(() => {
    const a = this.epochA().factors;
    const b = this.epochB().factors;
    if (a === null || b === null) {
      return {
        rows: null,
        error: 'Uma das épocas não carrega fatores (contrato da listagem paginada).',
        method: a?.method ?? null,
        unit: a?.unit ?? null,
      };
    }
    // The comparability rule lives in ONE place (canCompareEpochs,
    // ADR-0018): the dialog used to re-implement it inline while the helper
    // stayed dead code (A11 review finding). With both epochs present the
    // helper is exactly the method/unit check.
    if (!canCompareEpochs(a, b)) {
      return {
        rows: null,
        error: `Método/unidade diferentes (${a.method}·${a.unit} vs ${b.method}·${b.unit}) — ADR-0018: contribuições de métodos/unidades diferentes não são comparáveis.`,
        method: a.method,
        unit: a.unit,
      };
    }
    return { rows: compareEpochs(a, b), error: null, method: a.method, unit: a.unit };
  });
}
