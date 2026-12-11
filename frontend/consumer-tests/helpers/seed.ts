/**
 * Seed helpers of the consumer suite (issue #11, PR 2).
 *
 * Every journey spec seeds its OWN prediction through the real
 * POST /predict, with a per-run customer id and idempotency key (uuid) so
 * the suite stays re-runnable against a dirty demo database. The payload
 * is built as a TYPED literal: a malformed construction is a compile
 * error — that is the type-level half of the consumer contract (P4).
 */
import { randomUUID } from "node:crypto";
import { expect } from "vitest";
import type { components } from "../../src/types/api-schema";
import { idempotencyKeyHeader, post } from "./api";

type PredictRequest = components["schemas"]["PredictRequest"];
type PredictResponse = components["schemas"]["PredictResponse"];

/** The 19 contract features (SAMPLE_INPUT, backend/tests/conftest.py). */
export function sampleFeatures(): PredictRequest {
  const payload: PredictRequest = {
    gender: "Female",
    SeniorCitizen: 0,
    Partner: "Yes",
    Dependents: "No",
    tenure: 12,
    PhoneService: "Yes",
    MultipleLines: "No",
    InternetService: "Fiber optic",
    OnlineSecurity: "No",
    OnlineBackup: "Yes",
    DeviceProtection: "No",
    TechSupport: "No",
    StreamingTV: "Yes",
    StreamingMovies: "No",
    Contract: "Month-to-month",
    PaperlessBilling: "Yes",
    PaymentMethod: "Electronic check",
    MonthlyCharges: 89.5,
    TotalCharges: 1074.0,
  };
  return payload;
}

/** One contract feature dropped — a deliberately invalid request body. */
export function sampleWithout(
  feature: keyof PredictRequest,
): Partial<PredictRequest> {
  const clone: Partial<PredictRequest> = { ...sampleFeatures() };
  delete clone[feature];
  return clone;
}

/** Fresh idempotency key per call: a uuid unique across runs. */
export function newIdempotencyKey(): string {
  return randomUUID();
}

/** Unique customer id per call: ``consumer-<8 hex chars>``. */
export function newCustomerExt(): string {
  return `consumer-${randomUUID().slice(0, 8)}`;
}

/** A seeded prediction: the identity, its key and the 201 answer. */
export interface SeededPrediction {
  ext: string;
  idempotencyKey: string;
  prediction: PredictResponse;
}

/** Seed one named prospective prediction through the real POST /predict. */
export async function seedPrediction(
  prefix = "consumer",
): Promise<SeededPrediction> {
  const ext = `${prefix}-${randomUUID().slice(0, 8)}`;
  const idempotencyKey = randomUUID();
  const response = await post<PredictResponse>(
    "/api/v1/predict",
    { ...sampleFeatures(), customer_id_ext: ext },
    idempotencyKeyHeader(idempotencyKey),
  );
  // Seeding is a precondition of the journey specs: fail fast with a named
  // message instead of cascading undefined-body asserts downstream.
  expect(response.status, "seed POST /api/v1/predict").toBe(201);
  return { ext, idempotencyKey, prediction: response.body };
}
