import { TestBed } from '@angular/core/testing';

import { CustomerDetailPage } from './customer-detail/customer-detail-page';
import { SandboxPage } from './sandbox/sandbox-page';
import { WorklistPage } from './worklist/worklist-page';

describe('placeholder screens', () => {
  const cases = [
    { component: WorklistPage, title: 'Fila de trabalho' },
    { component: CustomerDetailPage, title: 'Detalhe do cliente' },
    { component: SandboxPage, title: 'Sandbox' },
  ];

  for (const { component, title } of cases) {
    it(`renders the "${title}" placeholder in pt-BR`, async () => {
      await TestBed.configureTestingModule({ imports: [component] }).compileComponents();
      const fixture = TestBed.createComponent(component);
      await fixture.whenStable();
      const compiled = fixture.nativeElement as HTMLElement;
      expect(compiled.querySelector('h1')?.textContent).toBe(title);
      expect(compiled.querySelector('p')).not.toBeNull();
    });
  }
});
