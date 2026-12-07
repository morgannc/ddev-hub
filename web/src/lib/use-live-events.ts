import { useEffect, useRef, useState } from "react";
import type { QueryClient } from "@tanstack/react-query";

const DEBOUNCE_MS = 250;

type NotificationParams = Record<string, unknown>;
type NotificationHandler = (key: string, params: NotificationParams) => void;

type LiveEvent = {
  readonly types: readonly string[];
  readonly queries: readonly (readonly unknown[])[];
};

const LIVE_EVENTS: readonly LiveEvent[] = [
  {
    types: ["project.added", "project.updated", "project.removed"],
    queries: [["projects"], ["project"], ["dashboard"]],
  },
  {
    types: ["metrics.host"],
    queries: [["metrics", "host"], ["dashboard"]],
  },
  {
    types: ["metrics.projects"],
    queries: [["projects"], ["project"], ["dashboard"]],
  },
  {
    types: ["job.updated"],
    queries: [["jobs"], ["job"], ["dashboard"]],
  },
];

function parseNotification(data: unknown): { key: string; params: NotificationParams } | null {
  if (typeof data !== "string") return null;
  let payload: unknown;
  try {
    payload = JSON.parse(data);
  } catch {
    return null;
  }
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return null;
  const record = payload as Record<string, unknown>;
  const key = record["key"];
  if (typeof key !== "string" || !key) return null;
  const rawParams = record["params"];
  const params =
    rawParams && typeof rawParams === "object" && !Array.isArray(rawParams)
      ? (rawParams as NotificationParams)
      : {};
  return { key, params };
}

/**
 * Subscribe to the authenticated `/api/events` SSE stream and invalidate the
 * matching React Query caches. Returns whether the stream is currently open.
 */
export function useLiveEvents(
  queryClient: QueryClient,
  enabled: boolean,
  onNotification?: NotificationHandler,
): boolean {
  const [connected, setConnected] = useState(false);
  const notificationRef = useRef<NotificationHandler | undefined>(onNotification);

  useEffect(() => {
    notificationRef.current = onNotification;
  }, [onNotification]);

  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") {
      setConnected(false);
      return;
    }

    let source: EventSource;
    try {
      source = new EventSource("/api/events", { withCredentials: true });
    } catch {
      setConnected(false);
      return;
    }

    let timer: ReturnType<typeof setTimeout> | null = null;
    const pending = new Map<string, readonly unknown[]>();

    const flush = () => {
      timer = null;
      for (const queryKey of pending.values()) {
        void queryClient.invalidateQueries({ queryKey });
      }
      pending.clear();
    };

    const schedule = (queryKey: readonly unknown[]) => {
      pending.set(JSON.stringify(queryKey), queryKey);
      if (timer !== null) clearTimeout(timer);
      timer = setTimeout(flush, DEBOUNCE_MS);
    };

    const listeners: [string, (event: MessageEvent<string>) => void][] = [];

    for (const entry of LIVE_EVENTS) {
      for (const type of entry.types) {
        const listener = () => {
          for (const queryKey of entry.queries) schedule(queryKey);
        };
        listeners.push([type, listener]);
        source.addEventListener(type, listener as EventListener);
      }
    }

    const heartbeat = () => {};
    listeners.push(["heartbeat", heartbeat]);
    source.addEventListener("heartbeat", heartbeat as EventListener);

    const notification = (event: MessageEvent<string>) => {
      const parsed = parseNotification(event.data);
      if (!parsed) return;
      notificationRef.current?.(parsed.key, parsed.params);
    };
    listeners.push(["notification", notification]);
    source.addEventListener("notification", notification as EventListener);

    source.onopen = () => setConnected(true);
    source.onerror = () => setConnected(false);

    return () => {
      source.close();
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
      for (const [type, listener] of listeners) {
        source.removeEventListener(type, listener as EventListener);
      }
      setConnected(false);
    };
  }, [enabled, queryClient]);

  return connected;
}
