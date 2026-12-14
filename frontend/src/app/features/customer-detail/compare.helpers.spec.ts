import { describe, expect, it } from 'vitest';

import type { components } from '../../../types/api-schema';
import { canCompareEpochs, compareEpochs } from './compare.helpers';

type LocalExplanation = components['schemas']['LocalExplanation'];

function explanation(overrides: Partial<LocalExplanation> = {}): LocalExplanation {
  return {
    schema_version: '1',
    method: 'linear',
    unit: 'log_odds',
    model_version: 'v1',
    base_value: -0.32,
    output_value: 0.5,
    top_k: 2,
    interpretation_note: 'note',
    factors: [
      { feature: 'tenure', value: 12, contribution: 1.2 },
      { feature: 'Contract', value: 'Month-to-month', contribution: -0.4 },
    ],
    ...overrides,
  };
}

describe('canCompareEpochs (ADR-0018 guard)', () => {
  it('compares only inside the same method and unit', () => {
    expect(canCompareEpochs(explanation(), explanation())).toBe(true);
    expect(canCompareEpochs(explanation({ method: 'tree_shap' }), explanation())).toBe(false);
    expect(canCompareEpochs(explanation({ unit: 'probability' }), explanation())).toBe(false);
    expect(canCompareEpochs(null, explanation())).toBe(false);
    expect(canCompareEpochs(explanation(), null)).toBe(false);
  });
});

describe('compareEpochs', () => {
  it('diffs the union of both top-k lists with values and deltas', () => {
    const a = explanation();
    const b = explanation({
      factors: [
        { feature: 'tenure', value: 3, contribution: 0.9 },
        { feature: 'OnlineSecurity', value: 'No', contribution: 0.21 },
      ],
    });
    const rows = compareEpochs(a, b);
    expect(rows.map((row) => row.feature)).toEqual(['tenure', 'Contract', 'OnlineSecurity']);
    const tenure = rows[0];
    expect(tenure.label).toBe('Tempo de casa');
    expect(tenure.valueA).toBe('12');
    expect(tenure.valueB).toBe('3');
    expect(tenure.contribA).toBe('+1,20');
    expect(tenure.contribB).toBe('+0,90');
    expect(tenure.delta).toBeCloseTo(-0.3);
    expect(tenure.tone).toBe('down');
    // Contract exists only in A: B contributes 0 and shows the delta.
    const contract = rows[1];
    expect(contract.valueB).toBe('—');
    expect(contract.contribB).toBe('+0,00');
    expect(contract.deltaLabel).toBe('+0,40');
    expect(contract.tone).toBe('up');
    // OnlineSecurity exists only in B.
    expect(rows[2].valueA).toBe('—');
    expect(rows[2].tone).toBe('up');
  });

  it('dims noise below the 0.05 threshold', () => {
    const rows = compareEpochs(
      explanation({ factors: [{ feature: 'tenure', value: 1, contribution: 0.5 }] }),
      explanation({ factors: [{ feature: 'tenure', value: 1, contribution: 0.53 }] }),
    );
    expect(rows[0].tone).toBe('dim');
    expect(rows[0].deltaLabel).toBe('+0,03');
  });
});
