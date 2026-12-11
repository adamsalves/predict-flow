/**
 * Consumer contract of GET /api/v1/worklist (issue #11, PR 2, ADR-0019).
 *
 * The seeded prediction must come back exposure-ranked with the honesty
 * labels. Mutants it kills:
 * - M3 (backend/app/api/v1/predictions.py:243): `target_limitations`
 *   removed — the non-empty-string assert fails.
 * - M4b (backend/app/schemas/prediction.py:162-175): the page fields of
 *   the WorklistResponse copy — `typeof` asserts on total/limit/offset
 *   and the seeded item lookup fail on a renamed/dropped field.
 */
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { get } from "./helpers/api";
import { seedPrediction } from "./helpers/seed";

type WorklistResponse = components["schemas"]["WorklistResponse"];
type WorklistItem = components["schemas"]["WorklistItem"];

describe("GET /api/v1/worklist", () => {
  it("ranks the seeded prospective prediction with exposure columns (M3, M4b)", async () => {
    const seeded = await seedPrediction();
    const response = await get<WorklistResponse>(
      "/api/v1/worklist?origin=prospective&limit=100",
    );
    expect(response.status).toBe(200);
    // M4b: the page numbers are numbers echoed back, not strings.
    expect(typeof response.body.total).toBe("number");
    expect(typeof response.body.limit).toBe("number");
    expect(typeof response.body.offset).toBe("number");
    expect(response.body.total).toBeGreaterThanOrEqual(1);
    // M3: the honesty label of the ranking travels in the response.
    expect(typeof response.body.target_limitations).toBe("string");
    expect(response.body.target_limitations.length).toBeGreaterThan(0);
    // The seeded row is found by id and carries its identity.
    const item: WorklistItem | undefined = response.body.items.find(
      (entry) => entry.prediction_id === seeded.prediction.prediction_id,
    );
    expect(item).toBeDefined();
    if (!item) {
      return; // unreachable: the assert above already failed
    }
    expect(item.customer_id_ext).toBe(seeded.ext);
    // Nullable columns are PRESENT keys, null allowed (the dump contract).
    expect("risk_band" in item).toBe(true);
    expect("monthly_charges" in item).toBe(true);
    expect("monthly_exposure" in item).toBe(true);
  });
});
