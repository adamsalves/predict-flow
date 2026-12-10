import { Routes } from '@angular/router';

/**
 * Route table (ADR-0019): every screen is a standalone component loaded
 * lazily, one route per feature journey. The customer detail path uses the
 * API identity (`customer_id_ext`) so deep links from the worklist keep the
 * exact identifier. Unknown paths land on the wildcard placeholder.
 */
export const routes: Routes = [
  {
    path: '',
    pathMatch: 'full',
    redirectTo: 'worklist',
  },
  {
    path: 'worklist',
    title: 'Fila de trabalho — Predict Flow',
    loadComponent: () => import('./features/worklist/worklist-page').then((m) => m.WorklistPage),
  },
  {
    path: 'customers/:customer_id_ext',
    title: 'Detalhe do cliente — Predict Flow',
    loadComponent: () =>
      import('./features/customer-detail/customer-detail-page').then((m) => m.CustomerDetailPage),
  },
  {
    path: 'sandbox',
    title: 'Sandbox — Predict Flow',
    loadComponent: () => import('./features/sandbox/sandbox-page').then((m) => m.SandboxPage),
  },
  {
    path: '**',
    title: 'Página não encontrada — Predict Flow',
    loadComponent: () => import('./features/not-found/not-found-page').then((m) => m.NotFoundPage),
  },
];
