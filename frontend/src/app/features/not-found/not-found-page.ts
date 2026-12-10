import { Component } from '@angular/core';

/**
 * Wildcard target: any unknown path lands here. It is a shell-level screen
 * (not one of the three product journeys from ADR-0019) and keeps its own
 * feature folder so the wildcard stays lazy.
 */
@Component({
  selector: 'app-not-found-page',
  template: `
    <section class="app-page">
      <h1>Página não encontrada</h1>
      <p>O endereço acessado não existe nesta aplicação.</p>
    </section>
  `,
})
export class NotFoundPage {}
