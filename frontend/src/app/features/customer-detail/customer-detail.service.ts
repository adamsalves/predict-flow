import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import type { components } from '../../../types/api-schema';
import { API_URL } from '../../core/api-config';

type CustomerDetail = components['schemas']['CustomerDetail'];
type PredictionPage = components['schemas']['Page_PredictionSummary_'];
type DataOrigin = components['schemas']['DataOrigin'];

/** Window sizes of the customer 360 view (issue #25, D7 of the backend). */
export const TIMELINE_PAGE_SIZE = 10;
export const ACTIONS_LIMIT = 10;

/** Explicit window sizes for the detail request (never the server defaults). */
export interface DetailLimits {
  timelineLimit: number;
  actionsLimit: number;
}

/** One paginated page of the complete prediction history (GET /predictions). */
export interface PredictionPageQuery {
  customer_id_ext: string;
  /** The origin is ALWAYS explicit: the server defaults to prospective (B7). */
  origin: DataOrigin;
  limit: number;
  offset: number;
}

/**
 * Typed HTTP client of the customer 360 view (issue #25, ADR-0019): the
 * request/response shapes are the OpenAPI-generated types — no manual DTO.
 * Errors are normalized to `ApiError` by the global interceptor.
 */
@Injectable({ providedIn: 'root' })
export class CustomerDetailService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = inject(API_URL);

  /** `GET /api/v1/customers/{customer_id_ext}` — the single 360 payload. */
  getCustomer(customerIdExt: string, limits: DetailLimits): Observable<CustomerDetail> {
    const params = new HttpParams()
      .set('timeline_limit', String(limits.timelineLimit))
      .set('actions_limit', String(limits.actionsLimit));
    return this.http.get<CustomerDetail>(
      `${this.baseUrl}/v1/customers/${encodeURIComponent(customerIdExt)}`,
      { params },
    );
  }

  /**
   * `GET /api/v1/predictions` filtered to one customer and ONE origin — the
   * pagination contract that serves the "load more" of the timeline.
   */
  listPredictions(query: PredictionPageQuery): Observable<PredictionPage> {
    const params = new HttpParams()
      .set('customer_id_ext', query.customer_id_ext)
      .set('origin', query.origin)
      .set('limit', String(query.limit))
      .set('offset', String(query.offset));
    return this.http.get<PredictionPage>(`${this.baseUrl}/v1/predictions`, { params });
  }
}
