import { TestBed } from '@angular/core/testing';

import type { components } from '../../../../types/api-schema';
import { CurrentPredictionsSection } from './current-predictions-section';

type PredictionSummary = components['schemas']['PredictionSummary'];
type CustomerTimelineEntry = components['schemas']['CustomerTimelineEntry'];

const PREDICTION_ID = '3709131b-0dbd-48b8-8a2b-6895a67ae559';

function prediction(overrides: Partial<PredictionSummary> = {}): PredictionSummary {
  return {
    prediction_id: PREDICTION_ID,
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'historical_test',
    score_at: '2026-11-30T14:23:52.956662Z',
    churn_probability: 0.37142857142857144,
    decision_threshold: 0.34030478164843336,
    risk_band: 'high',
    is_current: true,
    outcome: {
      actual_churn: false,
      outcome_origin: 'historical_test',
      outcome_recorded_by: 'backfill-cli',
      outcome_observed_at: null,
      outcome_recorded_at: '2026-11-30T14:23:52.986626Z',
      outcome_updated_at: null,
      censored_at: null,
      outcome_version: 1,
    },
    ...overrides,
  };
}

function epoch(predictionId: string, overrides: Partial<CustomerTimelineEntry> = {}): CustomerTimelineEntry {
  return {
    prediction_id: predictionId,
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'historical_test',
    score_at: '2026-11-30T14:23:52.956662Z',
    churn_probability: 0.37142857142857144,
    decision_threshold: 0.34030478164843336,
    risk_band: 'high',
    is_current: true,
    outcome: {
      actual_churn: false,
      outcome_origin: 'historical_test',
      outcome_recorded_by: 'backfill-cli',
      outcome_observed_at: null,
      outcome_recorded_at: '2026-11-30T14:23:52.986626Z',
      outcome_updated_at: null,
      censored_at: null,
      outcome_version: 1,
    },
    factors: {
      schema_version: '1',
      method: 'linear',
      unit: 'log_odds',
      model_version: 'v1',
      base_value: -0.32,
      output_value: 0.5,
      top_k: 1,
      interpretation_note: 'note',
      factors: [{ feature: 'tenure', value: 9, contribution: 1.21 }],
    },
    outcome_window_start: '2026-11-30T12:44:10.095025Z',
    outcome_window_end: '2027-02-28T12:44:10.095025Z',
    ...overrides,
  };
}

function setup(predictions: PredictionSummary[], epochs: CustomerTimelineEntry[]): {
  el: HTMLElement;
} {
  TestBed.configureTestingModule({ imports: [CurrentPredictionsSection] });
  const fixture = TestBed.createComponent(CurrentPredictionsSection);
  fixture.componentRef.setInput('predictions', predictions);
  fixture.componentRef.setInput('epochs', epochs);
  fixture.detectChanges();
  return { el: fixture.nativeElement as HTMLElement };
}

describe('CurrentPredictionsSection (issue #25)', () => {
  it('renders one card per origin with the epoch heading', () => {
    const { el } = setup([prediction(), prediction({ data_origin: 'prospective' })], [
      epoch(PREDICTION_ID),
      epoch('00000000-0000-0000-0000-000000000002'),
    ]);
    const cards = el.querySelectorAll('app-prediction-card');
    expect(cards).toHaveLength(2);
    expect(cards[0].textContent).toContain('Predição vigente');
    expect(cards[1].textContent).toContain('Predição vigente (outra origem)');
    expect(cards[1].textContent).toContain('prospectivo (ao vivo)');
  });

  it('serves each card the factors and window of ITS epoch', () => {
    const { el } = setup([prediction()], [epoch(PREDICTION_ID)]);
    const card = el.querySelector('app-prediction-card');
    expect(card?.querySelector('app-factors-view')).not.toBeNull();
    expect(card?.textContent).toContain('Tempo de casa');
    expect(card?.textContent).toContain('janela do outcome');
  });

  it('renders the card without factors when the epoch is absent', () => {
    const { el } = setup([prediction()], []);
    const card = el.querySelector('app-prediction-card');
    expect(card?.querySelector('app-factors-view')).toBeNull();
    expect(card?.textContent).not.toContain('janela do outcome');
  });

  it('announces the empty state honestly', () => {
    const { el } = setup([], []);
    expect(el.textContent).toContain('Sem predições ainda');
    expect(el.textContent).toContain('nenhum lote de pontuação');
  });
});
