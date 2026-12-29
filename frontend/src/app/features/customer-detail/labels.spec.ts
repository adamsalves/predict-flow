import {
  formatContrib,
  formatCost,
  formatDate,
  formatDateTime,
  formatNumber,
  formatPct,
  formatValue,
} from './format';
import {
  ACTION_EVENT_TYPE_LABEL,
  ACTION_TYPE_LABEL,
  bandChip,
  DECISION_LABEL,
  FEATURE_LABELS,
  featureLabel,
  ORIGIN_LABEL,
  STATUS_LABEL,
} from './labels';

describe('customer-detail labels (issue #25 D8)', () => {
  it('labels exactly the 19 contract features', () => {
    expect(Object.keys(FEATURE_LABELS)).toHaveLength(19);
    expect(FEATURE_LABELS['tenure']).toBe('Tempo de casa');
    expect(FEATURE_LABELS['MonthlyCharges']).toBe('Mensalidade');
  });

  it('falls back to the raw feature name when the contract grows', () => {
    expect(featureLabel('tenure')).toBe('Tempo de casa');
    expect(featureLabel('future_feature')).toBe('future_feature');
  });

  it('labels every data origin with the ratified wording', () => {
    expect(ORIGIN_LABEL.demo_backfill).toEqual({
      label: 'histórico (demo/backfill)',
      tone: 'slate',
    });
    expect(ORIGIN_LABEL.demo_import.label).toBe('demo (importação)');
    expect(ORIGIN_LABEL.historical_test.label).toBe('histórico (demo/backfill)');
    // The prospective provenance is the live one: badge tone + pulsing dot.
    expect(ORIGIN_LABEL.prospective).toEqual({
      label: 'prospectivo (ao vivo)',
      tone: 'info',
      live: true,
    });
  });

  it('labels every action decision, status and type', () => {
    expect(DECISION_LABEL.manual_review).toBe('Revisão manual');
    expect(DECISION_LABEL.accepted).toBe('Aceita (sugestão)');
    expect(STATUS_LABEL.planned).toEqual({ label: 'Planejada', tone: 'info' });
    expect(STATUS_LABEL.done).toEqual({ label: 'Concluída', tone: 'success' });
    expect(STATUS_LABEL.cancelled).toEqual({ label: 'Cancelada', tone: 'slate' });
    expect(STATUS_LABEL.failed).toEqual({ label: 'Falhou', tone: 'danger' });
    expect(ACTION_TYPE_LABEL.offer_discount).toBe('Desconto no plano');
  });

  it('labels every history event kind (PR 2)', () => {
    expect(ACTION_EVENT_TYPE_LABEL.created).toBe('Criação');
    expect(ACTION_EVENT_TYPE_LABEL.updated).toBe('Atualização');
    expect(ACTION_EVENT_TYPE_LABEL.status_changed).toBe('Mudança de status');
  });

  it('maps the risk band with tone and renders null/unknown honestly', () => {
    expect(bandChip('high')).toEqual({ label: 'banda alta', tone: 'warning' });
    expect(bandChip('low')).toEqual({ label: 'banda baixa', tone: 'success' });
    expect(bandChip(null)).toBeNull();
    // Unknown free-string band renders raw (contract keeps band untyped).
    expect(bandChip('weird')).toEqual({ label: 'weird', tone: 'slate' });
  });
});

describe('customer-detail formatters (pt-BR)', () => {
  it('formats percentages with one decimal', () => {
    expect(formatPct(0.37142857142857144)).toBe('37,1%');
    expect(formatPct(0)).toBe('0,0%');
    expect(formatPct(1)).toBe('100,0%');
  });

  it('formats signed contributions with two decimals', () => {
    expect(formatContrib(1.21)).toBe('+1,21');
    expect(formatContrib(-0.5)).toBe('-0,50');
    expect(formatContrib(0)).toBe('+0,00');
  });

  it('formats plain numbers in pt-BR', () => {
    expect(formatNumber(1074)).toBe('1.074');
    expect(formatNumber(89.5)).toBe('89,5');
  });

  it('renders factor values by type with the em dash for null', () => {
    expect(formatValue(null)).toBe('—');
    expect(formatValue(1074)).toBe('1.074');
    expect(formatValue('Month-to-month')).toBe('Month-to-month');
  });

  it('formats dates and date-times from ISO payloads (timezone-safe)', () => {
    // Built from a LOCAL date then round-tripped through ISO, so the
    // assertion holds whatever timezone the test host runs in.
    const noon = new Date(2026, 10, 30, 14, 23).toISOString();
    expect(formatDate(noon)).toBe('30/11/2026');
    expect(formatDateTime(noon)).toBe('30/11/2026 14:23');
    expect(formatDate(null)).toBe('—');
    expect(formatDateTime(null)).toBe('—');
  });

  it('renders the estimated cost as pure text (D6)', () => {
    expect(formatCost('120.00')).toBe('120.00');
    expect(formatCost(null)).toBe('—');
    expect(formatCost('')).toBe('—');
  });
});
