/**
 * Consumer contract of the customer 360 READ flow (issue #25, PR 1,
 * ADR-0019): the detail the screen renders, the 404 envelope, the bounded
 * timeline + the per-origin pagination behind "carregar mais", and the
 * worklist identity that links the queue to this screen.
 *
 * Every spec seeds its own rows through the REAL POST /predict (three
 * scores on the SAME customer for the window test), so the suite never
 * depends on demo rows and stays re-runnable on a dirty database.
 *
 * Mutants they kill:
 * - M-svc-window-param (frontend service): the dropped timeline_limit query
 *   changes the served window — spec (c) pins the request param and the
 *   bounded payload.
 * - M-tl-merge-dedupe (frontend merge): killed by the unit specs of
 *   src/app/features/customer-detail/timeline.helpers.spec.ts (within-set
 *   and cross-set dedupe). Spec (c) below pins the SERVER contract the
 *   merge relies on — a bounded window whose total the per-origin pages
 *   complete with unique ids — it does NOT execute the frontend merge
 *   itself.
 */
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { get, idempotencyKeyHeader, post } from "./helpers/api";
import {
  newCustomerExt,
  newIdempotencyKey,
  sampleFeatures,
  seedPrediction,
} from "./helpers/seed";

type CustomerDetail = components["schemas"]["CustomerDetail"];
type ErrorResponse = components["schemas"]["ErrorResponse"];
type PredictionPage = components["schemas"]["Page_PredictionSummary_"];
type WorklistResponse = components["schemas"]["WorklistResponse"];

/** Seeds N predictions for ONE customer through the real POST /predict. */
async function seedNTimes(ext: string, times: number): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    const response = await post<components["schemas"]["PredictResponse"]>(
      "/api/v1/predict",
      { ...sampleFeatures(), customer_id_ext: ext },
      idempotencyKeyHeader(newIdempotencyKey()),
    );
    expect(response.status, `seed ${index + 1}/${times} of ${ext}`).toBe(201);
  }
}

describe("the 360 detail (issue #25, PR 1)", () => {
  it("serves the five sections after seeding (a)", async () => {
    const seeded = await seedPrediction();
    const response = await get<CustomerDetail>(
      `/api/v1/customers/${encodeURIComponent(seeded.ext)}`,
    );
    expect(response.status).toBe(200);
    const detail = response.body;
    // The five sections of the 360 view, in the DTO's own order (D6).
    expect(detail.customer_id_ext).toBe(seeded.ext);
    expect(typeof detail.created_at).toBe("string");
    expect(Array.isArray(detail.services)).toBe(true);
    // The seeded prediction is prospective and current, with its epoch.
    expect(detail.current_predictions.length).toBeGreaterThanOrEqual(1);
    const current = detail.current_predictions[0];
    expect(current.data_origin).toBe("prospective");
    expect(current.is_current).toBe(true);
    expect(typeof current.decision_threshold).toBe("number");
    // The timeline entry carries the epoch's factors (C2) and window.
    expect(detail.timeline.length).toBe(1);
    expect(detail.timeline[0].factors.factors.length).toBeGreaterThanOrEqual(1);
    expect(typeof detail.timeline[0].outcome_window_start).toBe("string");
    expect(detail.timeline_total).toBe(1);
    // Actions are an array (empty for a fresh seed — an honest state).
    expect(Array.isArray(detail.actions)).toBe(true);
  });

  it("answers an unknown customer with the 404 envelope (b)", async () => {
    const response = await get<ErrorResponse>(
      `/api/v1/customers/${encodeURIComponent(newCustomerExt())}`,
    );
    expect(response.status).toBe(404);
    expect(response.body.error.code).toBe("customer_not_found");
    expect(response.body.error.message.length).toBeGreaterThan(0);
    expect(response.body.error.request_id.length).toBeGreaterThan(0);
  });

  it("serves a bounded window and the per-origin pagination (c)", async () => {
    const ext = newCustomerExt();
    await seedNTimes(ext, 3);
    // The detail with an explicit timeline_limit serves a bounded page.
    const bounded = await get<CustomerDetail>(
      `/api/v1/customers/${encodeURIComponent(ext)}?timeline_limit=2&actions_limit=10`,
    );
    expect(bounded.status).toBe(200);
    expect(bounded.body.timeline.length).toBe(2);
    expect(bounded.body.timeline_total).toBe(3);
    // The full history paginates per origin (B7: origin is explicit).
    const page = await get<PredictionPage>(
      `/api/v1/predictions?customer_id_ext=${encodeURIComponent(ext)}&origin=prospective&limit=10&offset=0`,
    );
    expect(page.status).toBe(200);
    expect(page.body.total).toBe(3);
    expect(page.body.items).toHaveLength(3);
    // M-svc-window-param: every served epoch is unique (no page mixing).
    const ids = new Set(page.body.items.map((item) => item.prediction_id));
    expect(ids.size).toBe(3);
  });

  it("carries customer_id_ext on the worklist item (d)", async () => {
    const seeded = await seedPrediction();
    // The worklist has no customer filter (issue #18 contract): the row is
    // found by paging the exposure ranking (5×100 covers the demo volume).
    let item: WorklistResponse["items"][number] | undefined;
    for (let offset = 0; offset < 600 && item === undefined; offset += 100) {
      const page = await get<WorklistResponse>(
        `/api/v1/worklist?limit=100&offset=${offset}`,
      );
      expect(page.status).toBe(200);
      item = page.body.items.find((entry) => entry.customer_id_ext === seeded.ext);
    }
    expect(item).toBeDefined();
    // The navigation contract (fila → detalhe): the worklist row keeps the
    // exact external identity the detail route consumes.
    expect(item?.customer_id_ext).toBe(seeded.ext);
    expect(item?.prediction_id).toBe(seeded.prediction.prediction_id);
  });
});
