import { Component } from '@angular/core';

/**
 * Placeholder screen for the sandbox journey (issue #13). Standalone and kept
 * deliberately minimal until the wireframe/prototype flow (ADR-0008)
 * produces the approved design.
 */
@Component({
  selector: 'app-sandbox-page',
  template: `
    <section class="app-page">
      <h1>Sandbox</h1>
      <p>Simulação de cenários de churn — jornada implementada na issue #13.</p>
    </section>
  `,
})
export class SandboxPage {}
