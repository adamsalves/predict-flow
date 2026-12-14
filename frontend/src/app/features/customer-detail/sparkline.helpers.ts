import { formatDate, formatDateTime, formatPct } from './format';
import { TimelineEntryView } from './timeline.types';

/** One clickable point of the probability sparkline. */
export interface SparkPoint {
  prediction_id: string;
  cx: number;
  cy: number;
  /** `score_at · probability` — the tooltip and the accessible name. */
  title: string;
}

/** Geometry of the probability-over-time sparkline (issue #25). */
export interface SparklineLayout {
  path: string;
  points: SparkPoint[];
  /** Y of the dashed threshold line, or null when no epoch carries one. */
  thresholdY: number | null;
  startLabel: string;
  endLabel: string;
}

const EMPTY: SparklineLayout = {
  path: '',
  points: [],
  thresholdY: null,
  startLabel: '',
  endLabel: '',
};

/**
 * Lays the epochs on a time×probability scale (time ascending). Needs at
 * least two epochs — a single point renders no sparkline. The threshold
 * line comes from the CALLER (the section picks the newest epoch's
 * decision_threshold), never derived.
 */
export function sparklineLayout(
  entries: TimelineEntryView[],
  threshold: number | null,
  width = 420,
  height = 64,
  padX = 26,
  padY = 14,
): SparklineLayout {
  if (entries.length < 2) {
    return EMPTY;
  }
  const sorted = [...entries].sort((a, b) => Date.parse(a.score_at) - Date.parse(b.score_at));
  const times = sorted.map((entry) => Date.parse(entry.score_at));
  const tMin = times[0];
  const tMax = times[times.length - 1];
  const spanT = tMax - tMin || 1;
  const px = (time: number): number => padX + ((time - tMin) / spanT) * (width - padX * 2);
  const py = (probability: number): number => height - padY - probability * (height - padY * 2);
  const path = sorted
    .map(
      (entry, index) =>
        `${index === 0 ? 'M' : 'L'}${px(times[index]).toFixed(1)},${py(entry.churn_probability).toFixed(1)}`,
    )
    .join(' ');
  const points: SparkPoint[] = sorted.map((entry, index) => ({
    prediction_id: entry.prediction_id,
    cx: px(times[index]),
    cy: py(entry.churn_probability),
    title: `${formatDateTime(entry.score_at)} · ${formatPct(entry.churn_probability)}`,
  }));
  return {
    path,
    points,
    thresholdY: threshold === null ? null : py(threshold),
    startLabel: formatDate(sorted[0].score_at),
    endLabel: formatDate(sorted[sorted.length - 1].score_at),
  };
}
