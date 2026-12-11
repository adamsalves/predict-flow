import { defineConfig } from "vitest/config";

// Consumer suite (issue #11, PR 2, ADR-0019): node environment over the
// native fetch, explicit `*.consumer.ts` naming so the Angular unit-test
// builder (default include is spec/test) never discovers these files, and
// no globals — every spec imports from "vitest" explicitly.
export default defineConfig({
  test: {
    environment: "node",
    include: ["**/*.consumer.ts"],
    testTimeout: 15000,
    // Journey specs seed through POST /predict, which the API throttles
    // with its own concurrency gate (PREDICT_MAX_CONCURRENCY, ADR-0012):
    // parallel FILES would legitimately receive 429s and flake the suite.
    // The suite is sequential by design (anti-flake, issue #11 plan).
    fileParallelism: false,
  },
});
