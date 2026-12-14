import type { components } from '../../../types/api-schema';

import { formatValue } from './format';
import { featureLabel } from './labels';

type LocalExplanation = components['schemas']['LocalExplanation'];

/** One row of the divergent-bars factor view (issue #25). */
export interface FactorBar {
  feature: string;
  /** pt-BR label; unknown contract features fall back to the raw name. */
  label: string;
  /** Raw input value rendered as text (never recomputed). */
  rawValue: string;
  /** Bar width in % of the half track (0–50), scaled by the largest |contribution|. */
  widthPct: number;
  /** Positive contributions push churn: they grow to the right of the 0 axis. */
  up: boolean;
  contribution: number;
}

/**
 * Geometry of the divergent bars: the 0 axis stays centered and every bar is
 * scaled against the largest absolute contribution of ITS explanation.
 */
export function divergentBars(explanation: LocalExplanation): FactorBar[] {
  const max = Math.max(...explanation.factors.map((factor) => Math.abs(factor.contribution)), 0.001);
  return explanation.factors.map((factor) => ({
    feature: factor.feature,
    label: featureLabel(factor.feature),
    rawValue: formatValue(factor.value),
    widthPct: (Math.abs(factor.contribution) / max) * 50,
    up: factor.contribution > 0,
    contribution: factor.contribution,
  }));
}

/** Factor ordering chips (issue #25): payload order or magnitude. */
export type FactorSort = 'payload' | 'magnitude';

/** Applies the ordering to bar rows; the payload order is the reference. */
export function sortedBars(bars: FactorBar[], sort: FactorSort): FactorBar[] {
  if (sort === 'payload') {
    return bars;
  }
  return [...bars].sort((a, b) => Math.abs(b.contribution) - Math.abs(a.contribution));
}

/** One row of the waterfall (base → accumulated contributions → output). */
export interface WaterfallSegment {
  kind: 'base' | 'factor' | 'final';
  feature: string | null;
  key: string;
  label: string;
  /** Positive = pushes churn. Neutral (null) for the base and output rows. */
  up: boolean | null;
  /** Signed value rendered on the row, in the explanation's declared unit. */
  contribution: number;
  startPct: number;
  widthPct: number;
}

/** Waterfall geometry: segments positioned on one shared scale. */
export interface WaterfallLayout {
  segments: WaterfallSegment[];
  /** Position of the 0 axis in % of the track. */
  zeroPct: number;
}

type WaterfallRow = Omit<WaterfallSegment, 'startPct' | 'widthPct'> & {
  start: number;
  end: number;
};

/**
 * Waterfall of the payload math (ADR-0018/D13): base_value accumulates the
 * contributions in PAYLOAD order and ends at output_value. The final
 * probability is NEVER derived here — the card renders the payload's
 * `churn_probability` (calibration is a monotone remap the frontend does
 * not perform).
 */
export function waterfallSegments(explanation: LocalExplanation): WaterfallLayout {
  const rows: WaterfallRow[] = [
    {
      kind: 'base',
      feature: null,
      key: 'base_value',
      label: 'Base do modelo',
      up: null,
      contribution: explanation.base_value,
      start: 0,
      end: explanation.base_value,
    },
  ];
  let cumulative = explanation.base_value;
  for (const factor of explanation.factors) {
    const start = cumulative;
    cumulative = cumulative + factor.contribution;
    rows.push({
      kind: 'factor',
      feature: factor.feature,
      key: factor.feature,
      label: featureLabel(factor.feature),
      up: factor.contribution > 0,
      contribution: factor.contribution,
      start,
      end: cumulative,
    });
  }
  rows.push({
    kind: 'final',
    feature: null,
    key: 'output_value',
    label: 'Saída',
    up: null,
    contribution: explanation.output_value,
    start: 0,
    end: explanation.output_value,
  });
  const points = rows.flatMap((row) => [row.start, row.end, 0]);
  const min = Math.min(...points);
  const max = Math.max(...points);
  const span = max - min || 1;
  const pct = (value: number): number => ((value - min) / span) * 100;
  const segments = rows.map((row) => ({
    kind: row.kind,
    feature: row.feature,
    key: row.key,
    label: row.label,
    up: row.up,
    contribution: row.contribution,
    startPct: Math.min(pct(row.start), pct(row.end)),
    widthPct: Math.abs(pct(row.end) - pct(row.start)),
  }));
  return { segments, zeroPct: pct(0) };
}
