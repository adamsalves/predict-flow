import { Component } from '@angular/core';

/**
 * Placeholder screen for the customer detail journey (issue #25). Standalone
 * and kept deliberately minimal until the wireframe/prototype flow (ADR-0008)
 * produces the approved design.
 */
@Component({
  selector: 'app-customer-detail-page',
  template: `
    <section class="app-page">
      <h1>Detalhe do cliente</h1>
      <p>Visão 360 do cliente — jornada implementada na issue #25.</p>
    </section>
  `,
})
export class CustomerDetailPage {}
