import { useEffect, useRef, useState } from "react";
import type { QueryClient } from "@tanstack/react-query";
import type {
  ApiDashboard,
  ApiHostPoint,
  ApiJob,
  ApiProject,
  ApiProjectPoint,
  HostMetricsResponse,
  JobsResponse,
  ProjectMetricsResponse,
  ProjectsResponse,
} from "./api-types";

const HOST_POINT_CAP = 450;
const PROJECT_POINT_CAP = 360;

const LIVE_TYPES = [
  "project.added",
  "project.updated",
  "project.removed",
  "metrics.host",
  "metrics.projects",
  "job.updated",
] as const;

type NotificationParams = Record<string, unknown>;
type NotificationHandler = (key: string, params: NotificationParams) => void;

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/** Parse an SSE `data` field as a JSON object, returning null for anything else. */
export function parseEventData(data: unknown): Record<string, unknown> | null {
  if (typeof data !== "string") return null;
  let payload: unknown;
  try {
    payload = JSON.parse(data);
  } catch {
    return null;
  }
  if (!isRecord(payload)) return null;
  return payload;
}

function parseNotification(data: unknown): { key: string; params: NotificationParams } | null {
  const payload = parseEventData(data);
  if (!payload) return null;
  const key = payload["key"];
  if (typeof key !== "string" || !key) return null;
  const rawParams = payload["params"];
  const params = isRecord(rawParams) ? (rawParams as NotificationParams) : {};
  return { key, params };
}

function isHostPoint(value: unknown): value is ApiHostPoint {
  return (
    isRecord(value) &&
    typeof value["timestamp"] === "string" &&
    typeof value["cpu_percent"] === "number" &&
    typeof value["memory_percent"] === "number"
  );
}

/**
 * Read the cached query data and replace it with the updater result. The
 * update is skipped when the query has never been fetched so a single event
 * can never seed a partial list.
 */
function updateCached<T>(
  queryClient: QueryClient,
  queryKey: readonly unknown[],
  updater: (current: T) => T,
): void {
  const current = queryClient.getQueryData<T>(queryKey);
  if (current === undefined) return;
  queryClient.setQueryData<T>(queryKey, updater(current));
}

function applyProjectUpsert(queryClient: QueryClient, raw: unknown): void {
  if (!isRecord(raw) || typeof raw["name"] !== "string") return;
  const project = raw as unknown as ApiProject;
  updateCached<ProjectsResponse>(queryClient, ["projects"], (current) => {
    const projects = current.projects ?? [];
    const index = projects.findIndex((item) => item.name === project.name);
    const next = projects.slice();
    if (index >= 0) next[index] = project;
    else next.push(project);
    return { ...current, projects: next };
  });
}

function applyProjectRemoved(queryClient: QueryClient, raw: unknown): void {
  if (typeof raw !== "string") return;
  const name = raw;
  updateCached<ProjectsResponse>(queryClient, ["projects"], (current) => ({
    ...current,
    projects: (current.projects ?? []).filter((item) => item.name !== name),
  }));
}

function applyHostMetrics(queryClient: QueryClient, raw: unknown): void {
  if (!isHostPoint(raw)) return;
  const point = raw;
  updateCached<HostMetricsResponse>(queryClient, ["metrics", "host"], (current) => ({
    ...current,
    points: [...(current.points ?? []), point].slice(-HOST_POINT_CAP),
  }));
  updateCached<ApiDashboard>(queryClient, ["dashboard"], (current) => ({
    ...current,
    host: point,
  }));
}

type ProjectMetricPatch = {
  cpu_percent: number;
  memory_mb: number;
  container_count?: number;
};

function readProjectMetrics(raw: unknown): Map<string, ProjectMetricPatch> {
  const patches = new Map<string, ProjectMetricPatch>();
  if (!isRecord(raw)) return patches;
  for (const [name, value] of Object.entries(raw)) {
    if (!isRecord(value)) continue;
    const cpu = value["cpu_percent"];
    const memory = value["memory_mb"];
    if (typeof cpu !== "number" || typeof memory !== "number") continue;
    const container = value["container_count"];
    patches.set(name, {
      cpu_percent: cpu,
      memory_mb: memory,
      ...(typeof container === "number" ? { container_count: container } : {}),
    });
  }
  return patches;
}

function applyProjectMetrics(queryClient: QueryClient, raw: unknown): void {
  const patches = readProjectMetrics(raw);
  if (patches.size === 0) return;

  updateCached<ProjectsResponse>(queryClient, ["projects"], (current) => ({
    ...current,
    projects: (current.projects ?? []).map((project) => {
      const patch = patches.get(project.name);
      if (!patch) return project;
      return {
        ...project,
        cpu_percent: patch.cpu_percent,
        memory_mb: patch.memory_mb,
        ...(patch.container_count === undefined ? {} : { container_count: patch.container_count }),
      };
    }),
  }));

  const timestamp = new Date().toISOString();
  for (const [name, patch] of patches) {
    const point: ApiProjectPoint = {
      timestamp,
      cpu_percent: patch.cpu_percent,
      memory_mb: patch.memory_mb,
      ...(patch.container_count === undefined ? {} : { container_count: patch.container_count }),
    };
    updateCached<ProjectMetricsResponse>(queryClient, ["project", name, "metrics"], (current) => ({
      ...current,
      points: [...(current.points ?? []), point].slice(-PROJECT_POINT_CAP),
    }));
  }
}

function applyJob(queryClient: QueryClient, raw: unknown): void {
  if (!isRecord(raw) || typeof raw["id"] !== "string") return;
  const job = raw as unknown as ApiJob;
  updateCached<JobsResponse>(queryClient, ["jobs"], (current) => {
    const jobs = current.jobs ?? [];
    const index = jobs.findIndex((item) => item.id === job.id);
    const next = jobs.slice();
    if (index >= 0) next[index] = job;
    else next.push(job);
    return { ...current, jobs: next };
  });
}

/**
 * Apply a single live event to the React Query cache. Updates happen locally
 * and synchronously: no HTTP refetch is triggered. Unknown types and malformed
 * payloads are ignored.
 */
export function applyLiveEvent(queryClient: QueryClient, type: string, data: unknown): void {
  const payload = parseEventData(data);
  if (!payload) return;
  switch (type) {
    case "project.added":
    case "project.updated":
      applyProjectUpsert(queryClient, payload["project"]);
      break;
    case "project.removed":
      applyProjectRemoved(queryClient, payload["name"]);
      break;
    case "metrics.host":
      applyHostMetrics(queryClient, payload["metrics"]);
      break;
    case "metrics.projects":
      applyProjectMetrics(queryClient, payload["projects"]);
      break;
    case "job.updated":
      applyJob(queryClient, payload["job"]);
      break;
    default:
      break;
  }
}

/**
 * Subscribe to the authenticated `/api/events` SSE stream and update the
 * matching React Query caches in place. Returns whether the stream is open.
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

    const listeners: [string, (event: MessageEvent<string>) => void][] = [];

    for (const type of LIVE_TYPES) {
      const listener = (event: MessageEvent<string>) => {
        applyLiveEvent(queryClient, type, event.data);
      };
      listeners.push([type, listener]);
      source.addEventListener(type, listener as EventListener);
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
      for (const [type, listener] of listeners) {
        source.removeEventListener(type, listener as EventListener);
      }
      setConnected(false);
    };
  }, [enabled, queryClient]);

  return connected;
}
