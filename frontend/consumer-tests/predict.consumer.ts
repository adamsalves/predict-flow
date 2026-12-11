/**
 * Consumer contract of POST /api/v1/predict (issue #11, PR 2, ADR-0019).
 *
 * The journey starts at the scoring endpoint itself: a contract-shaped
 * row is seeded through real HTTP against the live uvicorn. Mutants it
 * kills (backend sites measured in the plan):
 * - M1 (backend/app/schemas/prediction.py:103): `risk_level` renamed —
 *   the 201/Literal assert fails (renaming the value breaks the response
 *   validation; renaming the field breaks the presence assert).
 * - M7 (backend/app/services/predict.py:147-150): the replay early-return
 *   removed — the same key+payload re-scores, violates
 *   `uq_churn_predictions_idempotency_key` and the answer is no longer a
 *   deep-equal 200.
 */
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { idempotencyKeyHeader, post } from "./helpers/api";
import { newCustomerExt, newIdempotencyKey, sampleFeatures } from "./helpers/seed";

type PredictResponse = components["schemas"]["PredictResponse"];
type ErrorResponse = components["schemas"]["ErrorResponse"];

describe("POST /api/v1/predict", () => {
  it("scores a contract row and answers the stable DTO (M1)", async () => {
    const response = await post<PredictResponse>(
      "/api/v1/predict",
      { ...sampleFeatures(), customer_id_ext: newCustomerExt() },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(response.status).toBe(201);
    // M1: risk_level is the enum value itself, not a renamed variant.
    expect(["high", "low"]).toContain(response.body.risk_level);
    // Presence asserts, never only the status: the explanation carries
    // factors and the honesty labels travel with the answer (ADR-0009).
    expect(response.body.explanation.factors.length).toBeGreaterThanOrEqual(1);
    expect(response.body.target_limitations.length).toBeGreaterThan(0);
    expect(response.body.prediction_id.length).toBeGreaterThan(0);
  });

  it("replays the same key+payload as a deep-equal 200 (M7)", async () => {
    const idempotencyKey = newIdempotencyKey();
    const payload = { ...sampleFeatures(), customer_id_ext: newCustomerExt() };
    const first = await post<PredictResponse>(
      "/api/v1/predict",
      payload,
      idempotencyKeyHeader(idempotencyKey),
    );
    expect(first.status).toBe(201);
    const replay = await post<PredictResponse>(
      "/api/v1/predict",
      payload,
      idempotencyKeyHeader(idempotencyKey),
    );
    expect(replay.status).toBe(200);
    // The persisted row is served, not re-scored: prediction_id, score_at
    // and every factor round-trip identically (ADR-0014).
    expect(replay.body).toEqual(first.body);
  });

  it("rejects a missing Idempotency-Key with the error envelope", async () => {
    const response = await post<ErrorResponse>(
      "/api/v1/predict",
      sampleFeatures(),
    );
    expect(response.status).toBe(422);
    expect(response.body.error.code.length).toBeGreaterThan(0);
    expect(response.body.error.request_id.length).toBeGreaterThan(0);
  });
});
