/**
 * Consumer contract of the error envelope (issue #11, PR 2, ADR-0019).
 *
 * Every failure answers the common envelope with a usable `request_id`
 * (issue #40). Mutant it kills:
 * - M2 (backend/app/api/errors.py:44-51): the request_id dropped from the
 *   envelope — the non-empty request_id asserts fail on both paths.
 *
 * No seed for the 404: an unknown uuid fails before any lookup side
 * effect; the 422 posts a contract-breaking payload (one feature
 * dropped from the typed sample).
 */
import { randomUUID } from "node:crypto";
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { idempotencyKeyHeader, patch, post } from "./helpers/api";
import { newIdempotencyKey, sampleWithout } from "./helpers/seed";

type ErrorResponse = components["schemas"]["ErrorResponse"];

describe("the common error envelope", () => {
  it("answers unknown predictions with code/message/request_id (M2)", async () => {
    const response = await patch<ErrorResponse>(
      `/api/v1/predictions/${randomUUID()}/outcome`,
      {
        actual_churn: false,
        expected_version: 0,
        recorded_by: "consumer-tests",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(response.status).toBe(404);
    // The error code is runtime truth (a free string in the schema): the
    // named 404 code is part of the consumer contract.
    expect(response.body.error.code).toBe("prediction_not_found");
    expect(response.body.error.message.length).toBeGreaterThan(0);
    // M2: the request id travels in the envelope, not only in the header.
    expect(response.body.error.request_id.length).toBeGreaterThan(0);
  });

  it("answers contract-breaking payloads with 422 details (M2)", async () => {
    const response = await post<ErrorResponse>(
      "/api/v1/predict",
      // One contract feature missing: pydantic rejects before scoring.
      sampleWithout("tenure"),
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(response.status).toBe(422);
    // Runtime-only truth again: the validation path answers the named code.
    expect(response.body.error.code).toBe("validation_error");
    expect(response.body.error.request_id.length).toBeGreaterThan(0);
    // Sanitized details exist but never echo the offending input (PII).
    expect(response.body.error.details?.length).toBeGreaterThan(0);
  });
});
