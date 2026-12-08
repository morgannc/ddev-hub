import { QueryClient } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useLiveEvents } from "./use-live-events";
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

function apiProject(overrides: Partial<ApiProject> & { name: string }): ApiProject {
  return {
    approot: `/projects/${overrides.name}`,
    status: "running",
    self: false,
    outside_root: false,
    cpu_percent: 0,
    memory_mb: 0,
    disk_bytes: 0,
    disk_label: "",
    type: "php",
    cms: "none",
    cms_version: "",
    php_version: "8.3",
    webserver: "nginx",
    database: "mariadb",
    branch: "main",
    urls: [],
    mailpit_url: null,
    docroot: "",
    tags: [],
    owner: "",
    last_seen: null,
    ...overrides,
    name: overrides.name,
  };
}

function apiJob(overrides: Partial<ApiJob> & { id: string }): ApiJob {
  return {
    type: "start",
    project: "alpha",
    status: "running",
    user_id: null,
    created_at: null,
    started_at: null,
    finished_at: null,
    exit_code: null,
    log_path: null,
    error: null,
    ...overrides,
    id: overrides.id,
  };
}

function hostPoint(timestamp: string, cpu = 10): ApiHostPoint {
  return {
    timestamp,
    cpu_percent: cpu,
    memory_total_bytes: 16_000_000_000,
    memory_used_bytes: 8_000_000_000,
    memory_available_bytes: 8_000_000_000,
    memory_percent: 50,
    load_average: [0.5],
    disks: [],
  };
}

function projectPoint(timestamp: string, cpu = 5): ApiProjectPoint {
  return { timestamp, cpu_percent: cpu, memory_mb: 100 };
}

function emptyDashboard(): ApiDashboard {
  return {
    kpis: {
      total: 0,
      running: 0,
      stopped: 0,
      degraded: 0,
      missing: 0,
      jobs_running: 0,
      jobs_queued: 0,
    },
    alerts: [],
    recent_activity: [],
    running_jobs: [],
    host: null,
    agent_connected: true,
  };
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

  it("applies project, job, host and project-metric events to the caches locally", () => {
    const client = newClient();
    client.setQueryData<ProjectsResponse>(["projects"], {
      projects: [apiProject({ name: "alpha", cpu_percent: 1 }), apiProject({ name: "beta" })],
    });
    client.setQueryData<JobsResponse>(["jobs"], {
      jobs: [apiJob({ id: "job-1", status: "running" })],
    });
    client.setQueryData<HostMetricsResponse>(["metrics", "host"], {
      points: [hostPoint("2026-01-01T00:00:00Z", 1)],
    });
    client.setQueryData<ApiDashboard>(["dashboard"], {
      ...emptyDashboard(),
      host: hostPoint("2026-01-01T00:00:00Z", 1),
    });
    client.setQueryData<ProjectMetricsResponse>(["project", "alpha", "metrics"], {
      points: [projectPoint("2026-01-01T00:00:00Z", 1)],
    });

    const invalidate = vi.spyOn(client, "invalidateQueries");
    renderHook(() => useLiveEvents(client, true));
    const source = FakeEventSource.instances[0]!;

    const updatedAlpha = apiProject({ name: "alpha", cpu_percent: 42 });
    const gamma = apiProject({ name: "gamma", cpu_percent: 7 });
    const hostUpdate = hostPoint("2026-01-01T00:00:03Z", 33);
    const jobUpdate = apiJob({ id: "job-1", status: "success" });
    const newJob = apiJob({ id: "job-2", status: "queued", project: "beta" });

    act(() => {
      source.emit("project.updated", { type: "project.updated", project: updatedAlpha });
      source.emit("project.added", { type: "project.added", project: gamma });
      source.emit("project.removed", { type: "project.removed", name: "beta" });
      source.emit("metrics.host", { type: "metrics.host", metrics: hostUpdate });
      source.emit("metrics.projects", {
        type: "metrics.projects",
        projects: { alpha: { cpu_percent: 12.5, memory_mb: 256, container_count: 3 } },
      });
      source.emit("job.updated", { type: "job.updated", job: jobUpdate });
      source.emit("job.updated", { type: "job.updated", job: newJob });
    });

    const projects = client.getQueryData<ProjectsResponse>(["projects"])!;
    expect(projects.projects.map((project) => project.name)).toEqual(["alpha", "gamma"]);
    expect(projects.projects.find((project) => project.name === "alpha")).toMatchObject({
      cpu_percent: 12.5,
      memory_mb: 256,
      container_count: 3,
    });

    const jobs = client.getQueryData<JobsResponse>(["jobs"])!;
    expect(jobs.jobs.map((job) => [job.id, job.status])).toEqual([
      ["job-1", "success"],
      ["job-2", "queued"],
    ]);

    const host = client.getQueryData<HostMetricsResponse>(["metrics", "host"])!;
    expect(host.points).toHaveLength(2);
    expect(host.points[1]).toEqual(hostUpdate);

    const dashboard = client.getQueryData<ApiDashboard>(["dashboard"])!;
    expect(dashboard.host).toEqual(hostUpdate);

    const alphaMetrics = client.getQueryData<ProjectMetricsResponse>([
      "project",
      "alpha",
      "metrics",
    ])!;
    expect(alphaMetrics.points).toHaveLength(2);
    expect(alphaMetrics.points[1]).toMatchObject({
      cpu_percent: 12.5,
      memory_mb: 256,
      container_count: 3,
    });
    expect(typeof alphaMetrics.points[1]!.timestamp).toBe("string");

    expect(client.getQueryData(["project", "beta", "metrics"])).toBeUndefined();
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("caps retained host and project metric points", () => {
    const client = newClient();
    client.setQueryData<HostMetricsResponse>(["metrics", "host"], {
      points: Array.from({ length: 450 }, (_, index) => hostPoint(`t${index}`, index)),
    });
    client.setQueryData<ProjectMetricsResponse>(["project", "alpha", "metrics"], {
      points: Array.from({ length: 360 }, (_, index) => projectPoint(`p${index}`, index)),
    });

    renderHook(() => useLiveEvents(client, true));
    const source = FakeEventSource.instances[0]!;
    const newHost = hostPoint("new-host", 999);

    act(() => {
      source.emit("metrics.host", { type: "metrics.host", metrics: newHost });
      source.emit("metrics.projects", {
        type: "metrics.projects",
        projects: { alpha: { cpu_percent: 1, memory_mb: 2 } },
      });
    });

    const host = client.getQueryData<HostMetricsResponse>(["metrics", "host"])!;
    expect(host.points).toHaveLength(450);
    expect(host.points[0]!.timestamp).toBe("t1");
    expect(host.points[449]).toEqual(newHost);

    const project = client.getQueryData<ProjectMetricsResponse>(["project", "alpha", "metrics"])!;
    expect(project.points).toHaveLength(360);
    expect(project.points[0]!.timestamp).toBe("p1");
    expect(project.points[359]).toMatchObject({ cpu_percent: 1, memory_mb: 2 });
  });

  it("does not create caches from single events when they are absent", () => {
    const client = newClient();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    renderHook(() => useLiveEvents(client, true));
    const source = FakeEventSource.instances[0]!;

    act(() => {
      source.emit("project.added", {
        type: "project.added",
        project: apiProject({ name: "alpha" }),
      });
      source.emit("metrics.host", { type: "metrics.host", metrics: hostPoint("t", 1) });
      source.emit("job.updated", { type: "job.updated", job: apiJob({ id: "job-1" }) });
    });

    expect(client.getQueryData(["projects"])).toBeUndefined();
    expect(client.getQueryData(["metrics", "host"])).toBeUndefined();
    expect(client.getQueryData(["dashboard"])).toBeUndefined();
    expect(client.getQueryData(["jobs"])).toBeUndefined();
    expect(invalidate).not.toHaveBeenCalled();
  });

  it("ignores malformed and unknown event payloads", () => {
    const client = newClient();
    client.setQueryData<ProjectsResponse>(["projects"], {
      projects: [apiProject({ name: "alpha" })],
    });
    client.setQueryData<HostMetricsResponse>(["metrics", "host"], { points: [] });
    client.setQueryData<JobsResponse>(["jobs"], { jobs: [] });
    const invalidate = vi.spyOn(client, "invalidateQueries");

    renderHook(() => useLiveEvents(client, true));
    const source = FakeEventSource.instances[0]!;

    act(() => {
      source.emit("project.updated", "{not json");
      source.emit("project.updated", { type: "project.updated" });
      source.emit("project.updated", { type: "project.updated", project: { nope: true } });
      source.emit("project.removed", { type: "project.removed", name: 123 });
      source.emit("metrics.host", { type: "metrics.host", metrics: {} });
      source.emit("metrics.projects", { type: "metrics.projects", projects: { alpha: null } });
      source.emit("job.updated", { type: "job.updated", job: {} });
      source.emit("unknown.event", { type: "unknown.event" });
    });

    expect(client.getQueryData<ProjectsResponse>(["projects"])!.projects).toHaveLength(1);
    expect(client.getQueryData<HostMetricsResponse>(["metrics", "host"])!.points).toHaveLength(0);
    expect(client.getQueryData<JobsResponse>(["jobs"])!.jobs).toHaveLength(0);
    expect(invalidate).not.toHaveBeenCalled();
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
