/**
 * Consumer contract of the customer read endpoints (issue #11, PR 2,
 * ADR-0019): the identity-filtered list page and the 360 detail.
 *
 * Mutants it kills:
 * - M4a (backend/app/schemas/pagination.py:23-29): the generic Page fields
 *   — a renamed required field breaks the pydantic construction (500),
 *   which the status assert catches; the `typeof` asserts and the item
 *   lookup are the in-depth layer.
 * - M8 (backend/app/services/customer_queries.py:217-227): the timeline —
 *   an empty timeline or a window-less entry fails the presence asserts.
 */
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { get } from "./helpers/api";
import { seedPrediction } from "./helpers/seed";

type CustomerPage = components["schemas"]["Page_CustomerSummary_"];
type CustomerDetail = components["schemas"]["CustomerDetail"];

describe("GET /api/v1/customers", () => {
  it("lists the seeded customer on a numeric page (M4a)", async () => {
    const seeded = await seedPrediction();
    const response = await get<CustomerPage>(
      `/api/v1/customers?customer_id_ext=${encodeURIComponent(seeded.ext)}`,
    );
    expect(response.status).toBe(200);
    // M4a: Page fields echo back as numbers.
    expect(typeof response.body.total).toBe("number");
    expect(typeof response.body.limit).toBe("number");
    expect(typeof response.body.offset).toBe("number");
    expect(response.body.total).toBeGreaterThanOrEqual(1);
    const found = response.body.items.find(
      (entry) => entry.customer_id_ext === seeded.ext,
    );
    expect(found).toBeDefined();
  });

  it("serves the 360 detail with timeline factors and the outcome window (M8)", async () => {
    const seeded = await seedPrediction();
    const response = await get<CustomerDetail>(
      `/api/v1/customers/${encodeURIComponent(seeded.ext)}`,
    );
    expect(response.status).toBe(200);
    // The five sections of the 360 view (issue #24): services and actions
    // are arrays (possibly empty), the rest carries the seeded data.
    expect(Array.isArray(response.body.services)).toBe(true);
    expect(Array.isArray(response.body.actions)).toBe(true);
    expect(response.body.current_predictions.length).toBeGreaterThanOrEqual(1);
    expect(typeof response.body.timeline_total).toBe("number");
    // M8: the timeline includes the seeded prediction with factors and
    // the server-stamped outcome window (issue #10).
    expect(response.body.timeline.length).toBeGreaterThanOrEqual(1);
    const entry = response.body.timeline[0];
    expect(entry.factors.factors.length).toBeGreaterThanOrEqual(1);
    expect(typeof entry.outcome_window_start).toBe("string");
    expect(typeof entry.outcome_window_end).toBe("string");
  });
});
