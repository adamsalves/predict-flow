/**
 * Consumer contract of PATCH /api/v1/predictions/{prediction_id}/outcome
 * for the immature window (issue #11, PR 2, ADR-0019, P8).
 *
 * Only the 409 side is provable 100% through the API: POST /predict
 * stamps the simulated outcome window (`score_at + OUTCOME_WINDOW_DAYS`,
 * issue #10), so an immediate prospective negative is rejected by the
 * database CHECK translated into the envelope. Mutant it kills:
 * - M5 (backend/app/services/outcomes.py:161-166): the maturity CHECK
 *   translation removed — the request no longer answers the named 409.
 *
 * The mature side needs the window to elapse (server-stamped) and stays
 * covered by the backend service tests (PredictionSeeder).
 */
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { idempotencyKeyHeader, patch } from "./helpers/api";
import { newIdempotencyKey, seedPrediction } from "./helpers/seed";

type ErrorResponse = components["schemas"]["ErrorResponse"];

describe("PATCH /api/v1/predictions/{id}/outcome", () => {
  it("rejects an immature prospective negative with the envelope (M5)", async () => {
    const seeded = await seedPrediction();
    const response = await patch<ErrorResponse>(
      `/api/v1/predictions/${seeded.prediction.prediction_id}/outcome`,
      {
        actual_churn: false,
        expected_version: 0,
        recorded_by: "consumer-tests",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(response.status).toBe(409);
    // M5: the named maturity code, not a generic failure.
    expect(response.body.error.code).toBe("outcome_window_not_mature");
    expect(response.body.error.request_id.length).toBeGreaterThan(0);
  });
});
