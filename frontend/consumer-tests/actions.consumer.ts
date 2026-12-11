/**
 * Consumer contract of the retention action endpoints (issue #11, PR 2,
 * ADR-0019): the idempotent create and the optimistic-concurrency PATCH.
 *
 * Mutant it kills:
 * - M6 (backend/app/models/retention_action.py:69-77): an ActionDecision
 *   value renamed — the canonical "direct" body stops validating (422
 *   instead of 201) and the echoed decision assert fails.
 *
 * Contract note (checked against the backend before asserting): a
 * `direct` decision is executable, so the model validator REQUIRES
 * `action_type` + `owner` — the body carries them.
 */
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { idempotencyKeyHeader, patch, post } from "./helpers/api";
import { newIdempotencyKey, seedPrediction } from "./helpers/seed";

type RetentionActionDetail = components["schemas"]["RetentionActionDetail"];

describe("POST /api/v1/actions", () => {
  it("records a direct decision and executes it through the PATCH (M6)", async () => {
    const seeded = await seedPrediction();
    const created = await post<RetentionActionDetail>(
      "/api/v1/actions",
      {
        prediction_id: seeded.prediction.prediction_id,
        decision: "direct",
        action_type: "call",
        owner: "consumer-tests",
        created_by: "consumer-tests",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(created.status).toBe(201); // 422 under mutant M6
    // M6: the canonical decision value round-trips, not a renamed variant.
    expect(created.body.decision).toBe("direct");
    // Executable decisions are born planned, never created done.
    expect(created.body.status).toBe("planned");
    expect(created.body.version).toBe(0);
    expect(created.body.id.length).toBeGreaterThan(0);
    // The append-only history starts with the created event.
    expect(created.body.events.length).toBeGreaterThanOrEqual(1);

    const patched = await patch<RetentionActionDetail>(
      `/api/v1/actions/${created.body.id}`,
      {
        expected_version: created.body.version,
        updated_by: "consumer-tests",
        status: "done",
      },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(patched.status).toBe(200);
    expect(patched.body.status).toBe("done");
    // Optimistic concurrency: the version bumps by exactly one.
    expect(patched.body.version).toBe(created.body.version + 1);
    expect(patched.body.events.length).toBe(created.body.events.length + 1);
  });
});
