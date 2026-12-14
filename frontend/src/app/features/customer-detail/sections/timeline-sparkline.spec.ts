import { TestBed } from '@angular/core/testing';

import type { components } from '../../../../types/api-schema';
import { entryFromListing, TimelineEntryView } from '../timeline.types';
import { TimelineSparkline } from './timeline-sparkline';

type PredictionSummary = components['schemas']['PredictionSummary'];

function item(overrides: Partial<PredictionSummary> = {}): TimelineEntryView {
  return entryFromListing({
    prediction_id: '00000000-0000-0000-0000-000000000001',
    customer_id_ext: '0003-MKNFE',
    model_version: 'v1',
    data_origin: 'prospective',
    score_at: '2026-12-01T09:30:00.000000Z',
    churn_probability: 0.5,
    decision_threshold: 0.34,
    risk_band: 'high',
    is_current: true,
    outcome: {
      actual_churn: null,
      outcome_origin: null,
      outcome_recorded_by: null,
      outcome_observed_at: null,
      outcome_recorded_at: null,
      outcome_updated_at: null,
      censored_at: null,
      outcome_version: 1,
    },
    ...overrides,
  });
}

function setup(entries: TimelineEntryView[], threshold: number | null = 0.34): {
  el: HTMLElement;
  fixture: ReturnType<TestBed['createComponent']>;
  jumps: string[];
} {
  TestBed.configureTestingModule({ imports: [TimelineSparkline] });
  const fixture = TestBed.createComponent(TimelineSparkline);
  fixture.componentRef.setInput('entries', entries);
  fixture.componentRef.setInput('threshold', threshold);
  const jumps: string[] = [];
  fixture.componentInstance.jump.subscribe((id) => jumps.push(id));
  fixture.detectChanges();
  return { el: fixture.nativeElement as HTMLElement, fixture, jumps };
}

describe('TimelineSparkline (issue #25)', () => {
  it('renders the graphic with one point per epoch and the threshold line', () => {
    const { el } = setup([
      item(),
      item({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-12-10T09:30:00Z' }),
    ]);
    expect(el.querySelector('svg')).not.toBeNull();
    expect(el.querySelectorAll('circle')).toHaveLength(2);
    expect(el.querySelector('.cd-spark-thr')).not.toBeNull();
    const path = el.querySelector('path');
    expect(path?.getAttribute('d')?.startsWith('M')).toBe(true);
    const circle = el.querySelector<SVGCircleElement>('circle');
    expect(circle?.getAttribute('tabindex')).toBe('0');
    expect(circle?.getAttribute('role')).toBe('button');
    expect(circle?.getAttribute('aria-label')).toContain('50,0%');
  });

  it('drops the dashed line when no epoch carries a threshold', () => {
    const { el } = setup(
      [
        item({ decision_threshold: null }),
        item({ prediction_id: '00000000-0000-0000-0000-000000000002', score_at: '2026-12-10T09:30:00Z', decision_threshold: null }),
      ],
      null,
    );
    expect(el.querySelector('.cd-spark-thr')).toBeNull();
  });

  it('emits the epoch id on click and keyboard activation', () => {
    const second = '00000000-0000-0000-0000-000000000002';
    const { el, jumps } = setup([
      item(),
      item({ prediction_id: second, score_at: '2026-12-10T09:30:00Z' }),
    ]);
    const circles = Array.from(el.querySelectorAll<SVGCircleElement>('circle'));
    circles[1].dispatchEvent(new MouseEvent('click'));
    expect(jumps).toEqual([second]);
    circles[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    expect(jumps).toEqual([second, '00000000-0000-0000-0000-000000000001']);
    circles[0].dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }));
    expect(jumps).toHaveLength(3);
  });

  it('renders nothing for a single epoch', () => {
    const { el } = setup([item()]);
    expect(el.querySelector('svg')).toBeNull();
  });

  it('renders nothing for an empty epoch list', () => {
    const { el } = setup([]);
    expect(el.querySelector('svg')).toBeNull();
  });
});
