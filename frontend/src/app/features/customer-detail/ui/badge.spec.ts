import { TestBed } from '@angular/core/testing';

import { BadgeTone } from '../labels';
import { UiBadge } from './badge';

describe('UiBadge', () => {
  beforeEach(() => {
    TestBed.configureTestingModule({ imports: [UiBadge] });
  });

  function render(inputs: { label: string; tone: BadgeTone; live?: boolean }): HTMLElement {
    const fixture = TestBed.createComponent(UiBadge);
    fixture.componentRef.setInput('label', inputs.label);
    fixture.componentRef.setInput('tone', inputs.tone);
    fixture.componentRef.setInput('live', inputs.live === true);
    fixture.detectChanges();
    return fixture.nativeElement as HTMLElement;
  }

  it('renders the label with the tone class', () => {
    const el = render({ label: 'banda alta', tone: 'warning' });
    const pill = el.querySelector('span');
    expect(pill?.classList.contains('app-badge')).toBe(true);
    expect(pill?.classList.contains('app-badge-warning')).toBe(true);
    expect(pill?.textContent?.trim()).toBe('banda alta');
  });

  it('renders every tone mapping', () => {
    for (const tone of ['slate', 'success', 'warning', 'danger', 'info', 'primary'] as const) {
      const el = render({ label: 'x', tone });
      expect(el.querySelector('span')?.classList.contains(`app-badge-${tone}`)).toBe(true);
    }
  });

  it('shows the pulsing dot only for the live provenance', () => {
    const live = render({ label: 'prospectivo (ao vivo)', tone: 'info', live: true });
    expect(live.querySelector('.app-badge-dot')).not.toBeNull();
    const plain = render({ label: 'histórico (demo/backfill)', tone: 'slate', live: false });
    expect(plain.querySelector('.app-badge-dot')).toBeNull();
  });
});
