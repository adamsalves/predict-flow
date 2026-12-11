/**
 * Consumer contract of GET /api/v1/model/info (issue #11, PR 2,
 * ADR-0019): the identity of the active model, all required fields.
 *
 * No seed: the endpoint reads the loader state. The assert is presence
 * with substance — the contract strings are non-empty (the dump pins
 * feature_schema_version and artifact_sha256 as plain strings).
 */
import { describe, expect, it } from "vitest";
import type { components } from "../src/types/api-schema";
import { get } from "./helpers/api";

type ModelInfo = components["schemas"]["ModelInfo"];

describe("GET /api/v1/model/info", () => {
  it("serves the active model identity as non-empty strings", async () => {
    const response = await get<ModelInfo>("/api/v1/model/info");
    expect(response.status).toBe(200);
    expect(response.body.model_version.length).toBeGreaterThan(0);
    expect(response.body.feature_schema_version.length).toBeGreaterThan(0);
    expect(response.body.artifact_sha256.length).toBeGreaterThan(0);
    expect(response.body.features.length).toBeGreaterThanOrEqual(1);
  });
});
