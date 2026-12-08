import { QueryClient } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";

import { useVisibilityRefresh } from "./use-visibility-refresh";

let visibilityState: DocumentVisibilityState = "visible";

function setVisibility(state: DocumentVisibilityState) {
  visibilityState = state;
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  visibilityState = "visible";
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => visibilityState,
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function setup() {
  const client = new QueryClient();
  const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
  const { unmount } = renderHook(() => useVisibilityRefresh(client));
  return { client, invalidate, unmount };
}

describe("useVisibilityRefresh", () => {
  it("does nothing when the tab was hidden for less than 15s", () => {
    vi.useFakeTimers();
    const { invalidate } = setup();

    act(() => setVisibility("hidden"));
    act(() => {
      vi.advanceTimersByTime(14_999);
    });
    act(() => setVisibility("visible"));

    expect(invalidate).not.toHaveBeenCalled();
  });

  it("refreshes each core key once after a long hidden period", () => {
    vi.useFakeTimers();
    const { invalidate } = setup();

    act(() => setVisibility("hidden"));
    act(() => {
      vi.advanceTimersByTime(15_000);
    });
    act(() => setVisibility("visible"));

    expect(invalidate).toHaveBeenCalledTimes(5);
    for (const key of ["me", "projects", "jobs", "dashboard", "metrics"]) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key] });
    }
  });

  it("applies a cooldown so immediate events do not stack bursts", () => {
    vi.useFakeTimers();
    const { invalidate } = setup();

    act(() => setVisibility("hidden"));
    act(() => {
      vi.advanceTimersByTime(15_000);
    });
    act(() => setVisibility("visible"));
    expect(invalidate).toHaveBeenCalledTimes(5);

    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    expect(invalidate).toHaveBeenCalledTimes(5);

    act(() => {
      vi.advanceTimersByTime(5_000);
    });
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    expect(invalidate).toHaveBeenCalledTimes(10);
  });

  it("refreshes once on online", () => {
    vi.useFakeTimers();
    const { invalidate } = setup();

    act(() => {
      window.dispatchEvent(new Event("online"));
    });

    expect(invalidate).toHaveBeenCalledTimes(5);
  });

  it("removes listeners on unmount", () => {
    vi.useFakeTimers();
    const { invalidate, unmount } = setup();

    unmount();

    act(() => setVisibility("hidden"));
    act(() => {
      vi.advanceTimersByTime(15_000);
    });
    act(() => setVisibility("visible"));
    act(() => {
      window.dispatchEvent(new Event("online"));
    });

    expect(invalidate).not.toHaveBeenCalled();
  });
});
