/**
 * Typed fetch helpers over the generated OpenAPI types (issue #11, PR 2).
 *
 * The consumer suite talks to a REAL uvicorn (ADR-0019) through the native
 * Node fetch. Responses are parsed once and verified structurally by the
 * specs themselves — the consumer contract is "trust and VERIFY": the
 * single `as T` below is the only type assertion in the suite, and every
 * spec backs it up with presence asserts on the parsed body.
 */

/** Base URL of the API under test (P9); the runner script exports it. */
export const API_BASE: string =
  process.env["CONSUMER_API_BASE"] ?? "http://127.0.0.1:8001";

/** One HTTP answer: the status plus the parsed body. */
export interface ApiResponse<T> {
  status: number;
  body: T;
}

/** The canonical idempotency header of the mutable verbs (ADR-0014). */
export function idempotencyKeyHeader(key: string): Record<string, string> {
  return { "Idempotency-Key": key };
}

async function request<T>(path: string, init: RequestInit): Promise<ApiResponse<T>> {
  const response = await fetch(`${API_BASE}${path}`, init);
  // The single point of type assertion in the suite (honest parse): the
  // structural truth of T is proven by the specs' presence asserts, never
  // assumed here.
  const data: unknown = await response.json();
  return { status: response.status, body: data as T };
}

/** GET a JSON resource. */
export function get<T>(path: string): Promise<ApiResponse<T>> {
  return request<T>(path, { method: "GET" });
}

/** POST a JSON body with optional extra headers (e.g. Idempotency-Key). */
export function post<T>(
  path: string,
  body: unknown,
  headers: Record<string, string> = {},
): Promise<ApiResponse<T>> {
  return request<T>(path, {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
}

/** PATCH a JSON body with optional extra headers (e.g. Idempotency-Key). */
export function patch<T>(
  path: string,
  body: unknown,
  headers: Record<string, string> = {},
): Promise<ApiResponse<T>> {
  return request<T>(path, {
    method: "PATCH",
    headers: { "content-type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
}
