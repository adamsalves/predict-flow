import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
  output,
} from '@angular/core';

import { CompareRow, canCompareEpochs, compareEpochs } from '../compare.helpers';
import { formatDateTime, formatPct } from '../format';
import { ORIGIN_LABEL } from '../labels';
import { TimelineEntryView } from '../timeline.types';
import { DialogTrap } from '../ui/dialog-trap';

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
 * both dismiss; the DialogTrap directive (A8) owns focus capture, the Tab
 * wrap and the focus restore on close.
 */
@Component({
  selector: 'app-compare-dialog',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [DialogTrap],
  templateUrl: './compare-dialog.html',
  styleUrls: ['dialog.css', './compare-dialog.css'],
})
export class CompareDialog {
  readonly epochA = input.required<TimelineEntryView>();
  readonly epochB = input.required<TimelineEntryView>();
  readonly closed = output<void>();

  protected readonly fmt = { dateTime: formatDateTime, pct: formatPct };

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
