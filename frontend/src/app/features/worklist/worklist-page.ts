import { Component } from '@angular/core';

/**
 * Placeholder screen for the worklist journey (issue #20). Standalone and
 * kept deliberately minimal until the wireframe/prototype flow (ADR-0008)
 * produces the approved design.
 */
@Component({
  selector: 'app-worklist-page',
  template: `
    <section class="app-page">
      <h1>Fila de trabalho</h1>
      <p>Lista de clientes com score vigente — jornada implementada na issue #20.</p>
    </section>
  `,
})
export class WorklistPage {}
