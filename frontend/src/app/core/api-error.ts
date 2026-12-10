/**
 * Transport-level error normalized by the API error interceptor.
 *
 * The typed envelope DTO arrives with the OpenAPI codegen (issue #11,
 * ADR-0007); this class deliberately does not duplicate that contract — it
 * only carries the parsed fields across the interceptor boundary so features
 * can render error state without re-parsing responses. `details` stays an
 * opaque passthrough until the generated types land.
 */
export class ApiError extends Error {
  /** Machine-readable error code from the backend envelope (e.g. `customer_not_found`). */
  readonly code: string;
  /** Correlation id from the backend, or `null` for responses without an envelope. */
  readonly requestId: string | null;
  /** Opaque validation details from the envelope, empty when absent. */
  readonly details: readonly unknown[];

  constructor(input: {
    code: string;
    message: string;
    requestId: string | null;
    details?: readonly unknown[];
  }) {
    super(input.message);
    this.name = 'ApiError';
    this.code = input.code;
    this.requestId = input.requestId;
    this.details = input.details ?? [];
  }
}
