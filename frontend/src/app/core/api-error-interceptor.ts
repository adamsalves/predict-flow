import { HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { catchError, throwError } from 'rxjs';

import { ApiError } from './api-error';

const FALLBACK_MESSAGE = 'Erro inesperado. Tente novamente.';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Structural parse of the backend error envelope (backend/app/schemas/errors.py):
 * `{ "error": { code, message, request_id, details? } }`.
 *
 * The check is structural with type guards — no manual DTO — because the typed
 * envelope arrives via OpenAPI codegen (issue #11, ADR-0007). Anything that
 * does not match the envelope is normalized to a fallback `ApiError` so
 * callers always face one error shape.
 */
function parseErrorEnvelope(payload: unknown): ApiError {
  if (isRecord(payload)) {
    const body = payload['error'];
    if (
      isRecord(body) &&
      typeof body['code'] === 'string' &&
      typeof body['message'] === 'string' &&
      typeof body['request_id'] === 'string'
    ) {
      const details = body['details'];
      return new ApiError({
        code: body['code'],
        message: body['message'],
        requestId: body['request_id'],
        details: Array.isArray(details) ? details : [],
      });
    }
  }
  return new ApiError({ code: 'unknown', message: FALLBACK_MESSAGE, requestId: null });
}

/**
 * Functional interceptor that normalizes every HTTP failure to `ApiError`
 * (backend/app/schemas/errors.py envelope) while letting successes and
 * non-HTTP failures pass untouched. Registered globally in app.config.ts.
 */
export const apiErrorInterceptor: HttpInterceptorFn = (req, next) =>
  next(req).pipe(
    catchError((error: unknown) => {
      if (error instanceof HttpErrorResponse) {
        throw parseErrorEnvelope(error.error);
      }
      // Client-side failures keep their identity: only transport errors are
      // normalized here.
      return throwError(() => error);
    }),
  );
