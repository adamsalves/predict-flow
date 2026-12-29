import { ComponentFixture, TestBed } from '@angular/core/testing';

import type { components } from '../../../../types/api-schema';
import { formatDateTime } from '../format';
import { PredictionCard, OutcomeWindow } from './prediction-card';

type PredictionSummary = components['schemas']['PredictionSummary'];
type LocalExplanation = components['schemas']['LocalExplanation'];

const PROBABILITY = 0.37142857142857144;
const THRESHOLD = 0.34030478164843336;

function prediction(overrides: Partial<PredictionSummary> = {}): PredictionSummary {
  return {
    prediction_id: '3709131b-0dbd-48b8-8a2b-6895a67ae559',
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'historical_test',
    score_at: '2026-11-30T14:23:52.956662Z',
    churn_probability: PROBABILITY,
    decision_threshold: THRESHOLD,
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

function explanation(): LocalExplanation {
  return {
    schema_version: '1',
    method: 'linear',
    unit: 'log_odds',
    model_version: 'v1',
    base_value: -0.3216,
    output_value: 0.5,
    top_k: 2,
    interpretation_note: 'Contributions explain…',
    factors: [{ feature: 'tenure', value: 12, contribution: 1.21 }],
  };
}

const WINDOW: OutcomeWindow = {
  start: '2026-11-30T12:44:10.095025Z',
  end: '2027-02-28T12:44:10.095025Z',
};

/**
 * The dd/mm/yyyy the HOST timezone renders for an ISO instant (A9 review
 * finding): the formatters run in the host TZ, so a hardcoded calendar
 * date only holds for UTC hosts. The Date's own local fields are the
 * ground truth the rendered string must match, whatever the host offset.
 */
function ptDateOf(iso: string): string {
  const date = new Date(iso);
  const day = String(date.getDate()).padStart(2, '0');
  const month = String(date.getMonth() + 1).padStart(2, '0');
  return `${day}/${month}/${date.getFullYear()}`;
}

function setup(inputs: {
  heading: string;
  prediction: PredictionSummary;
  factors?: LocalExplanation | null;
  window?: OutcomeWindow | null;
}): { el: HTMLElement; requested: number[]; fixture: ComponentFixture<PredictionCard> } {
  TestBed.configureTestingModule({ imports: [PredictionCard] });
  const fixture = TestBed.createComponent(PredictionCard);
  fixture.componentRef.setInput('heading', inputs.heading);
  fixture.componentRef.setInput('prediction', inputs.prediction);
  fixture.componentRef.setInput('factors', inputs.factors ?? null);
  fixture.componentRef.setInput('window', inputs.window ?? null);
  const requested: number[] = [];
  fixture.componentInstance.outcomeRequested.subscribe(() => requested.push(1));
  fixture.detectChanges();
  return { el: fixture.nativeElement as HTMLElement, requested, fixture };
}

describe('PredictionCard (issue #25)', () => {
  it('renders the heading with origin and band badges', () => {
    const { el } = setup({ heading: 'Predição vigente', prediction: prediction() });
    expect(el.querySelector('.app-sec-title')?.textContent).toContain('Predição vigente');
    expect(el.querySelector('.app-sec-title')?.textContent).toContain('histórico (demo/backfill)');
    expect(el.querySelector('.app-sec-title')?.textContent).toContain('banda alta');
  });

  it('shows the animated probability and the meter with the threshold marker', () => {
    const { el } = setup({ heading: 'h', prediction: prediction() });
    const num = el.querySelector('.cd-prob-num');
    expect(num?.textContent?.trim()).toBe('37,1%');
    const wrap = el.querySelector<HTMLElement>('.cd-meter-wrap');
    expect(wrap?.getAttribute('tabindex')).toBe('0');
    expect(wrap?.getAttribute('aria-label')).toBe(
      'probabilidade de churn 37,1%, limiar 34,0%',
    );
    const meter = el.querySelector<HTMLElement>('.cd-meter');
    expect(meter?.querySelector('i')?.getAttribute('style')).toContain('width: 37.1%');
    expect(meter?.classList.contains('risk')).toBe(true);
    const marker = meter?.querySelector('.cd-meter-thr');
    expect(marker?.getAttribute('style')).toContain('left: 34%');
    expect(el.querySelector('.cd-meter-tip')?.textContent).toContain('aqui está o cliente');
    expect(el.textContent).toContain('limiar 34,0% · acima → banda alta');
  });

  it('low band meters drop the risk color', () => {
    const { el } = setup({
      heading: 'h',
      prediction: prediction({ risk_band: 'low', churn_probability: 0.2 }),
    });
    expect(el.querySelector('.cd-meter')?.classList.contains('risk')).toBe(false);
    expect(el.querySelector('.app-sec-title')?.textContent).toContain('banda baixa');
  });

  it('renders the payload identity: model, score, mono id and outcome chip', () => {
    const { el } = setup({ heading: 'h', prediction: prediction(), window: WINDOW });
    const text = el.querySelector('.app-kv')?.textContent ?? '';
    // The score time is timezone-dependent: assert against the same Date the
    // component formats (same for both), never a literal clock string.
    const expectedScore = formatDateTime(prediction().score_at);
    expect(text).toContain(`v1 · score ${expectedScore}`);
    expect(el.querySelector('code.app-mono')?.textContent).toBe('3709131b-0dbd-48b8-8a2b-6895a67ae559');
    expect(text).toContain('janela do outcome');
    const [windowStart, windowEnd] = [WINDOW.start, WINDOW.end];
    if (windowStart === null || windowEnd === null) {
      throw new Error('window missing from the fixture');
    }
    expect(text).toContain(`${ptDateOf(windowStart)} → ${ptDateOf(windowEnd)}`);
    expect(text).toContain('outcome: não-churn (v1 · backfill-cli)');
  });

  it('hides the window when the epoch carries none (historical rows)', () => {
    const { el } = setup({ heading: 'h', prediction: prediction() });
    expect(el.querySelector('.app-kv')?.textContent).not.toContain('janela do outcome');
  });

  it('hides the threshold marker and tooltip when the threshold is null', () => {
    const { el } = setup({
      heading: 'h',
      prediction: prediction({ decision_threshold: null }),
    });
    expect(el.querySelector('.cd-meter-thr')).toBeNull();
    expect(el.querySelector('.cd-meter-wrap')?.getAttribute('aria-label')).toBe(
      'probabilidade de churn 37,1%',
    );
    expect(el.textContent).not.toContain('acima → banda alta');
  });

  it('hides the band badge when risk_band is null', () => {
    const { el } = setup({ heading: 'h', prediction: prediction({ risk_band: null }) });
    const title = el.querySelector('.app-sec-title');
    expect(title?.querySelectorAll('app-ui-badge')).toHaveLength(1);
  });

  it('renders the open-window outcome chip without an observed outcome', () => {
    const { el } = setup({ heading: 'h', prediction: prediction(), window: WINDOW });
    // Observed non-churn wins over the window: chip reflects the payload.
    expect(el.textContent).toContain('outcome: não-churn');
  });

  it('renders the factor block when the epoch carries one', () => {
    const { el } = setup({ heading: 'h', prediction: prediction(), factors: explanation() });
    expect(el.querySelector('app-factors-view')).not.toBeNull();
    expect(el.querySelector('.app-divider')).not.toBeNull();
    expect(el.querySelector('app-factors-view')?.textContent).toContain('Tempo de casa');
  });

  it('renders no factor block without an epoch', () => {
    const { el } = setup({ heading: 'h', prediction: prediction() });
    expect(el.querySelector('app-factors-view')).toBeNull();
  });

  it('labels the prospective origin as live with the pulsing dot', () => {
    const { el } = setup({
      heading: 'Predição vigente (outra origem)',
      prediction: prediction({ data_origin: 'prospective' }),
    });
    expect(el.querySelector('.app-sec-title')?.textContent).toContain('prospectivo (ao vivo)');
    expect(el.querySelector('.app-badge-dot')).not.toBeNull();
  });

  it('offers the outcome registration and reports it to the section (PR 2)', () => {
    const { el, requested } = setup({
      heading: 'Predição vigente',
      prediction: prediction(),
    });
    const button = Array.from(el.querySelectorAll<HTMLButtonElement>('button')).find(
      (candidate) => candidate.textContent?.trim() === 'Registrar outcome',
    );
    if (button === undefined) {
      throw new Error('outcome button missing');
    }
    button.click();
    expect(requested).toHaveLength(1);
  });
});
