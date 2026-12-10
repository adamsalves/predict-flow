import { ApplicationConfig, provideBrowserGlobalErrorListeners } from '@angular/core';
import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { provideAnimationsAsync } from '@angular/platform-browser/animations/async';
import { providePrimeNG } from 'primeng/config';
import { provideRouter } from '@angular/router';

import { apiErrorInterceptor } from './core/api-error-interceptor';
import { appPreset } from './core/theme/app-preset';
import { routes } from './app.routes';

export const appConfig: ApplicationConfig = {
  providers: [
    provideBrowserGlobalErrorListeners(),
    provideRouter(routes),
    provideHttpClient(withInterceptors([apiErrorInterceptor])),
    // PrimeNG requires the animation driver; async keeps the bundle lazy
    // (primeng/config setup).
    provideAnimationsAsync(),
    providePrimeNG({
      theme: {
        preset: appPreset,
        options: {
          // Dark mode follows the operating system, in sync with the CSS
          // custom properties in styles.css (same media query).
          darkModeSelector: 'system',
        },
      },
    }),
  ],
};
