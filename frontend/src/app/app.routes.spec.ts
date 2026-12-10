import { Component } from '@angular/core';
import { Title } from '@angular/platform-browser';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter, Router, RouterOutlet } from '@angular/router';

import { routes } from './app.routes';

/** Minimal host so the lazy routes actually render into an outlet. */
@Component({
  selector: 'app-test-host',
  imports: [RouterOutlet],
  template: '<router-outlet />',
})
class TestHost {}

describe('app.routes', () => {
  let fixture: ComponentFixture<TestHost>;
  let router: Router;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [TestHost],
      providers: [provideRouter(routes)],
    }).compileComponents();
    fixture = TestBed.createComponent(TestHost);
    router = TestBed.inject(Router);
  });

  it('declares every screen route as lazy (ADR-0019)', () => {
    const screenRoutes = routes.filter((route) => !route.redirectTo);
    expect(screenRoutes).toHaveLength(4);
    for (const route of screenRoutes) {
      expect(typeof route.loadComponent).toBe('function');
    }
  });

  it('redirects the empty path to the worklist', async () => {
    await router.navigate(['/']);
    expect(router.url).toBe('/worklist');
  });

  it('lazily renders the worklist journey', async () => {
    await router.navigate(['/worklist']);
    await fixture.whenStable();
    fixture.detectChanges();
    const compiled = fixture.nativeElement as HTMLElement;
    expect(compiled.querySelector('h1')?.textContent).toBe('Fila de trabalho');
    expect(TestBed.inject(Title).getTitle()).toBe('Fila de trabalho — Predict Flow');
  });

  it('lazily renders the customer detail journey with the API identity param', async () => {
    await router.navigate(['/customers/cust-live-1']);
    await fixture.whenStable();
    fixture.detectChanges();
    const compiled = fixture.nativeElement as HTMLElement;
    expect(compiled.querySelector('h1')?.textContent).toBe('Detalhe do cliente');
    expect(TestBed.inject(Title).getTitle()).toBe('Detalhe do cliente — Predict Flow');
  });

  it('lazily renders the sandbox journey', async () => {
    await router.navigate(['/sandbox']);
    await fixture.whenStable();
    fixture.detectChanges();
    const compiled = fixture.nativeElement as HTMLElement;
    expect(compiled.querySelector('h1')?.textContent).toBe('Sandbox');
    expect(TestBed.inject(Title).getTitle()).toBe('Sandbox — Predict Flow');
  });

  it('lands unknown paths on the wildcard placeholder', async () => {
    await router.navigate(['/nope/unknown']);
    await fixture.whenStable();
    fixture.detectChanges();
    const compiled = fixture.nativeElement as HTMLElement;
    expect(compiled.querySelector('h1')?.textContent).toBe('Página não encontrada');
    expect(TestBed.inject(Title).getTitle()).toBe('Página não encontrada — Predict Flow');
  });
});
