import { InjectionToken } from '@angular/core';

import { environment } from '../../environments/environment';

/**
 * Base URL of the backend API, read from the environment files (both point at
 * the same-origin path `/api`): the dev server proxies it (proxy.conf.json)
 * and the production nginx proxies it, so the browser never crosses origins
 * and CORS stays a backend-only fallback (ADR-0010 demo setup).
 *
 * Features must resolve request URLs through this token instead of importing
 * the environment directly, keeping provider overrides testable.
 */
export const API_URL = new InjectionToken<string>('API_URL', {
  providedIn: 'root',
  factory: () => environment.apiUrl,
});
