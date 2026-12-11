/**
 * Consumer contract of POST /api/v1/predict (issue #11, PR 2, ADR-0019).
 *
 * The journey starts at the scoring endpoint itself: a contract-shaped
 * row is seeded through real HTTP against the live uvicorn. Mutants it
 * kills (backend sites measured in the plan):
 * - M1 (backend/app/schemas/prediction.py:103): `risk_level` renamed —
 *   either rename (value or field) breaks the pydantic response
 *   validation before serialization, so the endpoint answers 500 and the
 *   201 status assert fails; the enum/presence assert below is the
 *   in-depth layer if validation ever let a wrong value through.
 * - M7 (backend/app/services/predict.py:147-150), the replay protection,
 *   has two variants — both observed in the mutation round:
 *   - M7a (whole-branch, the pre-insert lookup gone): the divergent 409
 *     below still holds — the insert-conflict resolution re-checks the
 *     hash and re-raises the SAME `idempotency_conflict` — so the
 *     whole-branch variant only leaks a 200 when the hash re-check of
 *     the conflict path (predict.py:219-220) goes WITH it; registered.
 *   - M7b (early-return-only): EQUIVALENT. The handler re-serves the
 *     winner row for the same hash (deep-equal 200) and re-raises the
 *     divergent 409; the early return is an optimization (it skips a
 *     score + insert round-trip); the real protection is the unique
 *     constraint plus the conflict resolution (ADR-0014).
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

  it("conflicts on the same key with a divergent payload (M7a)", async () => {
    const ext = newCustomerExt();
    const idempotencyKey = newIdempotencyKey();
    const first = await post<PredictResponse>(
      "/api/v1/predict",
      { ...sampleFeatures(), customer_id_ext: ext },
      idempotencyKeyHeader(idempotencyKey),
    );
    expect(first.status).toBe(201);
    // The double-submit mistake: SAME key, SAME customer, one feature
    // changed (tenure 12 -> 13). The divergence contract of the
    // idempotency protocol (ADR-0014) is the named 409, never a silent
    // re-score behind the client's back.
    const divergent = await post<ErrorResponse>(
      "/api/v1/predict",
      { ...sampleFeatures(), customer_id_ext: ext, tenure: 13 },
      idempotencyKeyHeader(idempotencyKey),
    );
    expect(divergent.status).toBe(409);
    expect(divergent.body.error.code).toBe("idempotency_conflict");
    expect(divergent.body.error.request_id.length).toBeGreaterThan(0);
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
