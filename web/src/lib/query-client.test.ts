import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "./api";
import { createQueryClient, retryDelay, shouldRetry } from "./query-client";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("shouldRetry", () => {
  it("retries network and 5xx errors once", () => {
    for (const status of [0, 500, 502]) {
      expect(shouldRetry(0, new ApiError(status, "web.error"))).toBe(true);
      expect(shouldRetry(1, new ApiError(status, "web.error"))).toBe(false);
    }
  });

  it("never retries 4xx client errors", () => {
    for (const status of [401, 403, 429]) {
      expect(shouldRetry(0, new ApiError(status, "web.error"))).toBe(false);
    }
  });

  it("does not retry non-ApiError failures", () => {
    expect(shouldRetry(0, new Error("boom"))).toBe(false);
  });
});

describe("retryDelay", () => {
  it("honours Retry-After in seconds", () => {
    const error = new ApiError(429, "web.rate_limited", {}, 3);
    expect(retryDelay(0, error)).toBe(3000);
  });

  it("caps Retry-After at 30 seconds", () => {
    const error = new ApiError(503, "web.unavailable", {}, 120);
    expect(retryDelay(0, error)).toBe(30_000);
  });

  it("falls back to capped exponential backoff", () => {
    expect(retryDelay(0, new Error("boom"))).toBe(1000);
    expect(retryDelay(1, new Error("boom"))).toBe(2000);
    expect(retryDelay(10, new Error("boom"))).toBe(10_000);
  });
});

describe("createQueryClient", () => {
  it("installs retry, delay, and disabled focus/reconnect/background defaults", () => {
    const queries = createQueryClient().getDefaultOptions().queries;
    expect(queries?.retry).toBe(shouldRetry);
    expect(queries?.retryDelay).toBe(retryDelay);
    expect(queries?.refetchOnWindowFocus).toBe(false);
    expect(queries?.refetchOnReconnect).toBe(false);
    expect(queries?.refetchIntervalInBackground).toBe(false);
  });
});
