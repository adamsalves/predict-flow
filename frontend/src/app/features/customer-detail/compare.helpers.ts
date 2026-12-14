import type { components } from '../../../types/api-schema';

import { featureLabel } from './labels';
import { formatContrib, formatValue } from './format';

type LocalExplanation = components['schemas']['LocalExplanation'];

/** One row of the epoch-comparison diff table (issue #25, ADR-0018). */
export interface CompareRow {
  feature: string;
  label: string;
  /** Displayed input value of the epoch ('—' when the epoch omits the feature). */
  valueA: string;
  valueB: string;
  /** Formatted contribution; an absent feature contributes 0 in top-k terms. */
  contribA: string;
  contribB: string;
  delta: number;
  deltaLabel: string;
  /** Red pushes churn in B, green pulls away, dim is noise (<0.05). */
  tone: 'up' | 'down' | 'dim';
}

/**
 * The honest comparability guard (ADR-0018, issue #25): two epochs compare
 * ONLY inside the same explanation method and unit — contributions of
 * different methods/units are never compared or summed.
 */
export function canCompareEpochs(
  a: LocalExplanation | null,
  b: LocalExplanation | null,
): boolean {
  return a !== null && b !== null && a.method === b.method && a.unit === b.unit;
}

const DIM_THRESHOLD = 0.05;

/**
 * Diff per feature across the union of both top-k lists: values and
 * contributions per epoch, the signed delta (B − A) and its tone. The delta
 * is predictive movement between epochs — never causal evidence.
 */
export function compareEpochs(a: LocalExplanation, b: LocalExplanation): CompareRow[] {
  const unionFeatures = [...new Set([...a.factors.map((f) => f.feature), ...b.factors.map((f) => f.feature)])];
  return unionFeatures.map((feature) => {
    const factorA = a.factors.find((factor) => factor.feature === feature);
    const factorB = b.factors.find((factor) => factor.feature === feature);
    const contributionA = factorA?.contribution ?? 0;
    const contributionB = factorB?.contribution ?? 0;
    const delta = contributionB - contributionA;
    const tone: CompareRow['tone'] =
      Math.abs(delta) < DIM_THRESHOLD ? 'dim' : delta > 0 ? 'up' : 'down';
    return {
      feature,
      label: featureLabel(feature),
      valueA: formatValue(factorA?.value ?? null),
      valueB: formatValue(factorB?.value ?? null),
      contribA: formatContrib(contributionA),
      contribB: formatContrib(contributionB),
      delta,
      deltaLabel: formatContrib(delta),
      tone,
    };
  });
}
