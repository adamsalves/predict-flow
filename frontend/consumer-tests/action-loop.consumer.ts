/**
 * Consumer journey of the mutation loop (issue #25 PR 2, C1): the screen
 * closes `abrir cliente → decidir/registrar ação → transicionar → observar
 * outcome` through the REAL API (ADR-0019). Every spec seeds its own
 * prediction via POST /predict (per-run customer id + idempotency key), so
 * the suite re-runs against a dirty database.
 *
 * Mutants it kills:
 * - M7 (backend model validator mirror on the UI): a client that lets a
 *   `direct` body cite a suggestion reaches the named 422 here.
 * - M8 (backend/app/services/actions.py PATCH rules): a cancelled
 *   transition without a status_reason is the named 422; a stale
 *   expected_version is the named 409.
 * - M9 (outcomes maturity translation): the immature prospective negative
 *   is the named 409 outcome_window_not_mature (P8 companion).
 */
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { get, idempotencyKeyHeader, patch, post } from "./helpers/api";
import { newIdempotencyKey, seedPrediction } from "./helpers/seed";

type RetentionActionDetail = components["schemas"]["RetentionActionDetail"];
type PredictionSummary = components["schemas"]["PredictionSummary"];
type ErrorResponse = components["schemas"]["ErrorResponse"];

describe("mutation loop (issue #25 PR 2, C1)", () => {
  it("closes the loop: seed → direct action → done → churn outcome observed", async () => {
    const seeded = await seedPrediction("loop");
    const created = await post<RetentionActionDetail>(
      "/api/v1/actions",
      {
        prediction_id: seeded.prediction.prediction_id,
        decision: "direct",
        action_type: "call",
        owner: "loop-consumer",
        created_by: "loop-consumer",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(created.status).toBe(201);
    expect(created.body.status).toBe("planned");
    expect(created.body.version).toBe(0);

    const done = await patch<RetentionActionDetail>(
      `/api/v1/actions/${created.body.id}`,
      {
        expected_version: created.body.version,
        updated_by: "loop-consumer",
        status: "done",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(done.status).toBe(200);
    expect(done.body.status).toBe("done");
    expect(done.body.version).toBe(created.body.version + 1);

    // The churn side is registrable immediately; only the prospective
    // NEGATIVE waits for the window (the CHECK guards the maturity).
    const outcome = await patch<PredictionSummary>(
      `/api/v1/predictions/${seeded.prediction.prediction_id}/outcome`,
      {
        actual_churn: true,
        expected_version: 0, // the born OutcomeState (null churn, censored) starts at v0
        recorded_by: "loop-consumer",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(outcome.status).toBe(200);
    expect(outcome.body.outcome.actual_churn).toBe(true);
    expect(outcome.body.outcome.outcome_recorded_by).toBe("loop-consumer");
  });

  it("answers an immature prospective negative with the named 409 (M9)", async () => {
    const seeded = await seedPrediction("loop-immature");
    const response = await patch<ErrorResponse>(
      `/api/v1/predictions/${seeded.prediction.prediction_id}/outcome`,
      {
        actual_churn: false,
        expected_version: 0, // the born OutcomeState (null churn, censored) starts at v0
        recorded_by: "loop-consumer",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(response.status).toBe(409);
    // M9: the maturity code the UI surfaces with its explanation.
    expect(response.body.error.code).toBe("outcome_window_not_mature");
    expect(response.body.error.request_id.length).toBeGreaterThan(0);
  });

  it("mirrors the create validator: rejected demands a reason; direct never cites", async () => {
    const seeded = await seedPrediction("loop-validator");
    const noReason = await post<ErrorResponse>(
      "/api/v1/actions",
      {
        prediction_id: seeded.prediction.prediction_id,
        decision: "rejected",
        created_by: "loop-consumer",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(noReason.status).toBe(422);
    expect(noReason.body.error.code).toBe("validation_error");

    // M7: a direct decision citing a suggestion is unrepresentable — the
    // pair validator of the model rejects the body before the database.
    const directCites = await post<ErrorResponse>(
      "/api/v1/actions",
      {
        prediction_id: seeded.prediction.prediction_id,
        decision: "direct",
        action_type: "call",
        owner: "loop-consumer",
        suggestion: { source: "sandbox", suggested_action_type: "email" },
        created_by: "loop-consumer",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(directCites.status).toBe(422);
    expect(directCites.body.error.code).toBe("validation_error");

    // manual_review is the fallback: suggestion optional, no action born.
    const manual = await post<RetentionActionDetail>(
      "/api/v1/actions",
      {
        prediction_id: seeded.prediction.prediction_id,
        decision: "manual_review",
        suggestion: { source: "sandbox", suggested_action_type: "email" },
        created_by: "loop-consumer",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(manual.status).toBe(201);
    expect(manual.body.status).toBeNull();
    expect(manual.body.action_type).toBeNull();
    expect(manual.body.suggestion_source).toBe("sandbox");
  });

  it("mirrors the PATCH rules: reason for cancelled/failed, stale version 409 (M8)", async () => {
    const seeded = await seedPrediction("loop-patch");
    const created = await post<RetentionActionDetail>(
      "/api/v1/actions",
      {
        prediction_id: seeded.prediction.prediction_id,
        decision: "direct",
        action_type: "email",
        owner: "loop-consumer",
        created_by: "loop-consumer",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(created.status).toBe(201);

    const noReason = await patch<ErrorResponse>(
      `/api/v1/actions/${created.body.id}`,
      {
        expected_version: created.body.version,
        updated_by: "loop-consumer",
        status: "cancelled",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(noReason.status).toBe(422);
    expect(noReason.body.error.code).toBe("validation_error");

    const cancelled = await patch<RetentionActionDetail>(
      `/api/v1/actions/${created.body.id}`,
      {
        expected_version: created.body.version,
        updated_by: "loop-consumer",
        status: "cancelled",
        status_reason: "cliente pediu pausa",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(cancelled.status).toBe(200);
    expect(cancelled.body.status).toBe("cancelled");
    expect(cancelled.body.version).toBe(created.body.version + 1);

    // M8: the stale expected_version is the named concurrency conflict.
    const stale = await patch<ErrorResponse>(
      `/api/v1/actions/${created.body.id}`,
      {
        expected_version: created.body.version,
        updated_by: "loop-consumer",
        notes: "tentativa sobre versão velha",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(stale.status).toBe(409);
    expect(stale.body.error.code).toBe("concurrency_conflict");
  });

  it("replays the same key+payload as 200 and serves the events oldest first", async () => {
    const seeded = await seedPrediction("loop-replay");
    const key = newIdempotencyKey();
    const body = {
      prediction_id: seeded.prediction.prediction_id,
      decision: "direct" as const,
      action_type: "call",
      owner: "loop-consumer",
      created_by: "loop-consumer",
    };
    const first = await post<RetentionActionDetail>(
      "/api/v1/actions",
      body,
      idempotencyKeyHeader(key),
    );
    expect(first.status).toBe(201);
    // ADR-0014: same key + equivalent payload replays the CURRENT state (200).
    const replay = await post<RetentionActionDetail>(
      "/api/v1/actions",
      body,
      idempotencyKeyHeader(key),
    );
    expect(replay.status).toBe(200);
    expect(replay.body.id).toBe(first.body.id);
    expect(replay.body.version).toBe(first.body.version);

    // GET detail: current state + append-only history, oldest first — the
    // contract the actions section's expander renders.
    const detail = await get<RetentionActionDetail>(`/api/v1/actions/${first.body.id}`);
    expect(detail.status).toBe(200);
    expect(detail.body.id).toBe(first.body.id);
    expect(detail.body.events.length).toBeGreaterThanOrEqual(1);
    expect(detail.body.events[0].event_type).toBe("created");
  });
});
