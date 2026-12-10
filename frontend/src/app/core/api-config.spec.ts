import { TestBed } from '@angular/core/testing';

import { environment } from '../../environments/environment';
import { environment as developmentEnvironment } from '../../environments/environment.development';
import { API_URL } from './api-config';

describe('API_URL', () => {
  it('carries the same-origin /api path in both environments', () => {
    expect(environment.apiUrl).toBe('/api');
    expect(developmentEnvironment.apiUrl).toBe('/api');
  });

  it('defaults to the environment value', () => {
    TestBed.configureTestingModule({});
    expect(TestBed.inject(API_URL)).toBe('/api');
  });

  it('honors provider overrides (environment swap in tests)', () => {
    TestBed.configureTestingModule({
      providers: [{ provide: API_URL, useValue: 'https://api.other-host.test' }],
    });
    expect(TestBed.inject(API_URL)).toBe('https://api.other-host.test');
  });
});
