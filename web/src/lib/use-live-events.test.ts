import { QueryClient } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useLiveEvents } from "./use-live-events";

type StreamListener = (event: MessageEvent<string>) => void;

class FakeEventSource {
  static instances: FakeEventSource[] = [];

  readonly url: string;
  readonly options: EventSourceInit | undefined;
  readonly listeners = new Map<string, Set<StreamListener>>();
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  close = vi.fn();

  constructor(url: string, options?: EventSourceInit) {
    this.url = url;
    this.options = options;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: EventListenerOrEventListenerObject): void {
    if (typeof listener !== "function") return;
    const set = this.listeners.get(type) ?? new Set<StreamListener>();
    set.add(listener as StreamListener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: string, listener: EventListenerOrEventListenerObject): void {
    if (typeof listener !== "function") return;
    this.listeners.get(type)?.delete(listener as StreamListener);
  }

  emit(type: string, data: unknown): void {
    const event = { data: typeof data === "string" ? data : JSON.stringify(data) };
    for (const listener of this.listeners.get(type) ?? []) {
      listener(event as MessageEvent<string>);
    }
  }

  open(): void {
    this.onopen?.(new Event("open"));
  }

  fail(): void {
    this.onerror?.(new Event("error"));
  }
}

function newClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("useLiveEvents", () => {
  it("opens the authenticated event stream and reports the connection state", () => {
    const client = newClient();
    const { result } = renderHook(() => useLiveEvents(client, true));

    expect(FakeEventSource.instances).toHaveLength(1);
    const source = FakeEventSource.instances[0]!;
    expect(source.url).toBe("/api/events");
    expect(source.options).toEqual({ withCredentials: true });
    expect(result.current).toBe(false);

    act(() => source.open());
    expect(result.current).toBe(true);

    act(() => source.fail());
    expect(result.current).toBe(false);
  });

  it("debounces cache invalidation for project events", () => {
    vi.useFakeTimers();
    const client = newClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    renderHook(() => useLiveEvents(client, true));

    const source = FakeEventSource.instances[0]!;
    act(() => {
      source.emit("project.updated", { type: "project.updated" });
      source.emit("project.added", { type: "project.added" });
    });

    expect(invalidate).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(249);
    });
    expect(invalidate).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(invalidate).toHaveBeenCalledTimes(3);
    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey);
    expect(keys).toEqual([["projects"], ["project"], ["dashboard"]]);
  });

  it("invalidates the matching caches for metrics and job events", () => {
    vi.useFakeTimers();
    const client = newClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    renderHook(() => useLiveEvents(client, true));

    const source = FakeEventSource.instances[0]!;
    act(() => {
      source.emit("metrics.host", {});
      source.emit("metrics.projects", {});
      source.emit("job.updated", {});
      source.emit("heartbeat", {});
    });
    act(() => {
      vi.advanceTimersByTime(250);
    });

    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey);
    expect(keys).toEqual([
      ["metrics", "host"],
      ["dashboard"],
      ["projects"],
      ["project"],
      ["jobs"],
      ["job"],
    ]);
  });

  it("forwards notification keys and params and ignores invalid payloads", () => {
    const client = newClient();
    const onNotification = vi.fn();
    renderHook(() => useLiveEvents(client, true, onNotification));

    const source = FakeEventSource.instances[0]!;
    act(() => {
      source.emit("notification", { key: "job.success", params: { project: "alpha" } });
      source.emit("notification", "{not json");
      source.emit("notification", { key: "job.failed" });
    });

    expect(onNotification).toHaveBeenCalledTimes(2);
    expect(onNotification).toHaveBeenNthCalledWith(1, "job.success", { project: "alpha" });
    expect(onNotification).toHaveBeenNthCalledWith(2, "job.failed", {});
  });

  it("closes the stream and resets the state when disabled", () => {
    const client = newClient();
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) => useLiveEvents(client, enabled),
      { initialProps: { enabled: true } },
    );

    const source = FakeEventSource.instances[0]!;
    act(() => source.open());
    expect(result.current).toBe(true);

    rerender({ enabled: false });
    expect(source.close).toHaveBeenCalledTimes(1);
    expect(result.current).toBe(false);
    expect(FakeEventSource.instances).toHaveLength(1);
  });

  it("does not open a stream while disabled or without EventSource", () => {
    const client = newClient();
    const disabled = renderHook(
      ({ enabled }: { enabled: boolean }) => useLiveEvents(client, enabled),
      { initialProps: { enabled: false } },
    );
    expect(disabled.result.current).toBe(false);
    expect(FakeEventSource.instances).toHaveLength(0);

    vi.stubGlobal("EventSource", undefined);
    const missing = renderHook(() => useLiveEvents(client, true));
    expect(missing.result.current).toBe(false);
    expect(FakeEventSource.instances).toHaveLength(0);
  });
});
