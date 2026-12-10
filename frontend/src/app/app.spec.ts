import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { App } from './app';
import { routes } from './app.routes';

describe('App shell', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [provideRouter(routes)],
    }).compileComponents();
  });

  it('creates the app', () => {
    const fixture = TestBed.createComponent(App);
    const app = fixture.componentInstance;
    expect(app).toBeTruthy();
  });

  it('renders the persistent demo banner (ADR-0010)', async () => {
    const fixture = TestBed.createComponent(App);
    await fixture.whenStable();
    const compiled = fixture.nativeElement as HTMLElement;
    const banner = compiled.querySelector('.app-demo-banner');
    expect(banner?.textContent).toContain('Dados de demonstração');
  });

  it('renders the main navigation with pt-BR labels', () => {
    const fixture = TestBed.createComponent(App);
    fixture.detectChanges();
    const compiled = fixture.nativeElement as HTMLElement;
    const nav = compiled.querySelector('nav[aria-label="Navegação principal"]');
    expect(nav).not.toBeNull();
    const labels = Array.from(nav?.querySelectorAll('a') ?? []).map(
      (link) => link.textContent?.trim() ?? '',
    );
    expect(labels).toContain('Predict Flow');
    expect(labels).toContain('Fila de trabalho');
    expect(labels).toContain('Sandbox');
  });

  it('offers a skip-to-content link (WCAG 2.2 AA)', () => {
    const fixture = TestBed.createComponent(App);
    fixture.detectChanges();
    const compiled = fixture.nativeElement as HTMLElement;
    const skipLink = compiled.querySelector('.app-skip-link');
    expect(skipLink?.getAttribute('href')).toBe('#main-content');
  });
});
