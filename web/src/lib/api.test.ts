import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiFetch, parseRetryAfter } from "./api";

function fakeResponse(
  status: number,
  body: unknown = null,
  headers: Record<string, string> = {},
): Response {
  return {
    status,
    ok: status >= 200 && status < 300,
    headers: { get: (name: string) => headers[name.toLowerCase()] ?? null },
    json: async () => body,
  } as unknown as Response;
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("parseRetryAfter", () => {
  it("parses integer seconds, including zero", () => {
    expect(parseRetryAfter("3")).toBe(3);
    expect(parseRetryAfter("0")).toBe(0);
  });

  it("parses an HTTP-date relative to now", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    const future = new Date("2026-01-01T00:00:10Z").toUTCString();
    expect(parseRetryAfter(future)).toBe(10);
  });

  it("clamps a past HTTP-date to zero", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
    const past = new Date("2025-12-31T23:59:50Z").toUTCString();
    expect(parseRetryAfter(past)).toBe(0);
  });

  it("returns null for invalid or absent values", () => {
    expect(parseRetryAfter("not-a-date")).toBeNull();
    expect(parseRetryAfter("")).toBeNull();
    expect(parseRetryAfter(null)).toBeNull();
  });
});

describe("apiFetch", () => {
  it("throws an ApiError exposing Retry-After on 429", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          fakeResponse(429, { error: { code: "web.rate_limited" } }, { "retry-after": "3" }),
        ),
    );

    const error = await apiFetch("/api/x").catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(429);
    expect(apiError.code).toBe("web.rate_limited");
    expect(apiError.retryAfterSeconds).toBe(3);
  });

  it("reports a null Retry-After on 500 without the header", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(fakeResponse(500, { error: { code: "web.server_error" } })),
    );

    const error = (await apiFetch("/api/x").catch((caught: unknown) => caught)) as ApiError;

    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(500);
    expect(error.retryAfterSeconds).toBeNull();
  });

  it("returns parsed JSON on success", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(fakeResponse(200, { user: null })));

    await expect(apiFetch("/api/me")).resolves.toEqual({ user: null });
  });

  it("maps a network rejection to ApiError(0, web.network_error)", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("failed to fetch")));

    const error = (await apiFetch("/api/x").catch((caught: unknown) => caught)) as ApiError;

    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(0);
    expect(error.code).toBe("web.network_error");
    expect(error.retryAfterSeconds).toBeNull();
  });
});
