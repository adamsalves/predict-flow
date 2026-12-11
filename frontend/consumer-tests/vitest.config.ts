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
  },
});
