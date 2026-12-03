import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ManagerProvider, useManager } from "./store";
import { setCurrentLanguage, translate } from "@/lib/i18n";
import type { MeResponse } from "@/lib/api";

vi.mock("sonner", () => ({
  toast: { info: vi.fn(), error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}));

const adminMe: MeResponse = {
  user: {
    id: 1,
    email: "admin@example.com",
    name: "Admin",
    role: "admin",
    language: "fr",
    active: true,
    must_change_password: false,
  },
  role: "admin",
  permissions: [
    "projects.view",
    "projects.logs",
    "projects.control",
    "projects.meta",
    "jobs.view",
    "jobs.cancel",
    "users.manage",
    "settings.manage",
    "audit.view",
  ],
  must_change_password: false,
  has_admin: true,
  default_language: "en",
};

const anonymousMe: MeResponse = {
  user: null,
  role: null,
  permissions: [],
  must_change_password: false,
  has_admin: true,
  default_language: "en",
};

const englishAdminMe: MeResponse = {
  ...adminMe,
  user: { ...adminMe.user!, language: "en" },
  default_language: "en",
};

const apiProject = {
  name: "alpha",
  approot: "/home/morgann/projects/alpha",
  status: "running",
  self: false,
  outside_root: false,
  cpu_percent: 12.34,
  memory_mb: 256.6,
  disk_bytes: 5_000_000_000,
  disk_label: "5 GB",
  type: "drupal11",
  cms: "drupal",
  cms_version: "11.0",
  php_version: "8.3",
  webserver: "nginx-fpm",
  database: "mariadb 11.4",
  branch: "main",
  urls: ["https://alpha.ddev.site"],
  mailpit_url: null,
  docroot: "web",
  tags: ["client", "prod"],
  owner: "Morgan",
  last_seen: "2026-12-02T08:00:00+00:00",
};

const apiJob = {
  id: "job-1",
  type: "restart",
  project: "alpha",
  status: "success",
  user_id: 1,
  created_at: "2026-12-02T08:00:00+00:00",
  started_at: "2026-12-02T08:00:00+00:00",
  finished_at: "2026-12-02T08:00:30+00:00",
  exit_code: 0,
  log_path: "job-1.log",
  error: null,
};

const apiDashboard = {
  kpis: {
    total: 1,
    running: 1,
    stopped: 0,
    degraded: 0,
    missing: 0,
    jobs_running: 0,
    jobs_queued: 0,
  },
  alerts: [],
  recent_activity: [
    {
      id: 9,
      at: "2026-12-02T08:00:00+00:00",
      user_id: 1,
      user_email: "admin@example.com",
      ip: "203.0.113.10",
      action: "project.meta",
      target: "alpha",
      result: "success",
      details: {},
    },
  ],
  running_jobs: [],
  host: null,
  agent_connected: true,
};

const apiHostMetrics = {
  range: "15m",
  seconds: 900,
  points: [
    {
      timestamp: "2026-12-02T08:00:00+00:00",
      cpu_percent: 12.5,
      memory_total_bytes: 8_217_731_072,
      memory_used_bytes: 3_000_000_000,
      memory_available_bytes: 5_217_731_072,
      memory_percent: 36.5,
      load_average: [0.7, 0.8, 0.9],
      disks: [],
    },
  ],
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installFetch(handler: (url: string, init?: RequestInit) => unknown | Response) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const result = handler(String(input), init);
    return result instanceof Response ? result : jsonResponse(result);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function sessionHandler(url: string, init?: RequestInit) {
  if (url.endsWith("/api/auth/me")) return adminMe;
  if (url.endsWith("/api/projects") && (init?.method ?? "GET") === "GET") {
    return { projects: [apiProject] };
  }
  if (url.endsWith("/api/jobs")) return { jobs: [apiJob] };
  if (url.endsWith("/api/dashboard")) return apiDashboard;
  if (url.includes("/api/metrics/host")) return apiHostMetrics;
  if (url.endsWith("/api/profile")) return {};
  return jsonResponse({}, 404);
}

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
}

function renderStore() {
  let current: ReturnType<typeof useManager> | undefined;
  function Probe() {
    current = useManager();
    return null;
  }
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Probe />
      </ManagerProvider>
    </QueryClientProvider>,
  );
  return { client, get: () => current };
}

function setBrowserLanguage(value: string) {
  Object.defineProperty(window.navigator, "language", { configurable: true, value });
}

beforeEach(() => {
  setCurrentLanguage("EN");
  setBrowserLanguage("en-US");
  window.localStorage.clear();
  document.cookie = "hub_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
  vi.clearAllMocks();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("manager store", () => {
  it("exposes an anonymous session with the shared preferences and empty domain lists", async () => {
    installFetch(() => anonymousMe);
    const store = renderStore();

    await waitFor(() => expect(store.get()?.authLoading).toBe(false));
    const current = store.get();
    expect(current?.user).toBeNull();
    expect(current?.role).toBe("Viewer");
    expect(current?.permissions).toEqual([]);
    expect(current?.mustChangePassword).toBe(false);
    expect(current?.hasAdmin).toBe(true);
    expect(current?.projects).toEqual([]);
    expect(current?.jobs).toEqual([]);
    expect(current?.activity).toEqual([]);
    expect(current?.history).toEqual([]);
    expect(current?.theme).toBe("dark");

    act(() => current?.setLanguage("FR"));
    act(() => current?.setTheme("light"));

    expect(store.get()?.language).toBe("FR");
    expect(store.get()?.theme).toBe("light");
    expect(window.localStorage.getItem("ddev-theme")).toBe("light");
  });

  it("restores a previously selected theme from localStorage", async () => {
    window.localStorage.setItem("ddev-theme", "light");
    installFetch(() => anonymousMe);
    const store = renderStore();

    await waitFor(() => expect(store.get()?.authLoading).toBe(false));
    expect(store.get()?.theme).toBe("light");
    await waitFor(() => expect(document.documentElement).toHaveClass("light"));
    expect(document.documentElement).not.toHaveClass("dark");
  });

  it("maps an admin session, permissions and the API collections", async () => {
    const fetchMock = installFetch(sessionHandler);
    const store = renderStore();

    await waitFor(() => expect(store.get()?.user?.email).toBe("admin@example.com"));
    await waitFor(() => expect(store.get()?.projects).toHaveLength(1));
    const current = store.get();
    expect(current?.role).toBe("Admin");
    expect(current?.permissions).toEqual(adminMe.permissions);
    expect(current?.mustChangePassword).toBe(false);
    expect(current?.hasAdmin).toBe(true);
    await waitFor(() => expect(store.get()?.language).toBe("FR"));
    expect(current?.authLoading).toBe(false);

    const project = current?.projects[0];
    expect(project).toMatchObject({
      name: "alpha",
      path: "/home/morgann/projects/alpha",
      cms: "drupal 11.0",
      php: "8.3",
      db: "mariadb 11.4",
      webserver: "nginx-fpm",
      status: "running",
      cpu: 12.3,
      ram: 257,
      disk: 5,
      branch: "main",
      activity: "—",
      tags: ["client", "prod"],
      owner: "Morgan",
      url: "https://alpha.ddev.site",
    });

    const job = current?.jobs[0];
    expect(job).toMatchObject({
      id: "job-1",
      action: "restart",
      project: "alpha",
      status: "completed",
      progress: 100,
      user: "—",
      duration: "30s",
      logs: [],
    });

    const activity = current?.activity[0];
    expect(activity).toMatchObject({
      id: 9,
      user: "admin@example.com",
      action: "project.meta",
      project: "alpha",
      kind: "success",
    });
    expect(activity?.time).toBeTruthy();

    const point = current?.history[0];
    expect(point?.time).toMatch(/^\d{2}:\d{2}:\d{2}$/);
    expect(point?.cpu).toBe(12.5);
    expect(point?.ram).toBe(3);

    const requested = fetchMock.mock.calls.map(([url]) => String(url));
    expect(requested).toContain("/api/projects");
    expect(requested).toContain("/api/jobs");
    expect(requested).toContain("/api/dashboard");
    expect(requested).toContain("/api/metrics/host?range=15m");

    act(() => store.get()?.setLanguage("EN"));
    await waitFor(() => expect(store.get()?.language).toBe("EN"));
    const profileCall = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/api/profile"));
    expect(profileCall?.[1]?.method).toBe("PUT");
    expect(profileCall?.[1]?.body).toBe(JSON.stringify({ name: "Admin", language: "en" }));
  });

  it("queues an action and invalidates the project queries", async () => {
    document.cookie = "hub_csrf=csrf-test-token; path=/";
    let projectCalls = 0;
    const fetchMock = installFetch((url, init) => {
      if (url.endsWith("/api/projects") && (init?.method ?? "GET") === "GET") {
        projectCalls += 1;
        return { projects: [apiProject] };
      }
      if (url.endsWith("/api/projects/alpha/actions")) return jsonResponse(apiJob, 201);
      return sessionHandler(url, init);
    });
    const store = renderStore();

    await waitFor(() => expect(store.get()?.projects).toHaveLength(1));
    const before = projectCalls;
    await act(async () => {
      await store.get()?.operate("alpha", "Restart");
    });

    const actionCall = fetchMock.mock.calls.find(([url]) =>
      String(url).endsWith("/api/projects/alpha/actions"),
    );
    expect(actionCall).toBeDefined();
    expect(actionCall?.[1]?.method).toBe("POST");
    expect(actionCall?.[1]?.body).toBe(JSON.stringify({ action: "restart" }));
    expect(new Headers(actionCall?.[1]?.headers).get("X-CSRF-Token")).toBe("csrf-test-token");
    expect(toast.success).toHaveBeenCalledWith(translate("Action queued", "FR"), undefined);
    await waitFor(() => expect(projectCalls).toBeGreaterThan(before));
  });

  it("updates project metadata with deduplicated tags and the existing owner", async () => {
    document.cookie = "hub_csrf=csrf-test-token; path=/";
    const fetchMock = installFetch((url, init) => {
      if (url.endsWith("/api/projects/alpha/meta")) {
        return jsonResponse({ tags: ["client", "prod"], owner: "Morgan" });
      }
      return sessionHandler(url, init);
    });
    const store = renderStore();

    await waitFor(() => expect(store.get()?.projects).toHaveLength(1));
    await act(async () => {
      await store.get()?.addTag(["alpha"], "prod");
    });

    const metaCall = fetchMock.mock.calls.find(([url]) =>
      String(url).endsWith("/api/projects/alpha/meta"),
    );
    expect(metaCall).toBeDefined();
    expect(metaCall?.[1]?.method).toBe("PUT");
    expect(metaCall?.[1]?.body).toBe(JSON.stringify({ tags: ["client", "prod"], owner: "Morgan" }));
    expect(toast.success).toHaveBeenCalledWith(translate("Metadata updated", "FR"), undefined);
  });

  it("logs in and logs out through the API and clears cached queries", async () => {
    document.cookie = "hub_csrf=csrf-test-token; path=/";
    let loggedOut = false;
    let meCalls = 0;
    const fetchMock = installFetch((url, init) => {
      if (url.endsWith("/api/auth/me")) {
        meCalls += 1;
        return loggedOut ? anonymousMe : adminMe;
      }
      if (url.endsWith("/api/auth/login")) {
        loggedOut = false;
        return jsonResponse(adminMe);
      }
      if (url.endsWith("/api/auth/logout")) {
        loggedOut = true;
        return new Response(null, { status: 204 });
      }
      return sessionHandler(url, init);
    });
    const store = renderStore();

    await waitFor(() => expect(store.get()?.authLoading).toBe(false));
    await act(async () => {
      await store.get()?.login("admin@example.com", "correct horse battery");
    });

    const loginCall = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/api/auth/login"));
    expect(loginCall).toBeDefined();
    expect(loginCall?.[1]?.method).toBe("POST");
    expect(loginCall?.[1]?.credentials).toBe("include");
    expect(loginCall?.[1]?.body).toBe(
      JSON.stringify({ email: "admin@example.com", password: "correct horse battery" }),
    );
    await waitFor(() => expect(store.get()?.user?.email).toBe("admin@example.com"));

    await act(async () => {
      await store.get()?.logout();
    });

    const logoutCall = fetchMock.mock.calls.find(([url]) =>
      String(url).endsWith("/api/auth/logout"),
    );
    expect(logoutCall).toBeDefined();
    expect(logoutCall?.[1]?.method).toBe("POST");
    expect(new Headers(logoutCall?.[1]?.headers).get("X-CSRF-Token")).toBe("csrf-test-token");
    await waitFor(() => expect(store.get()?.user).toBeNull());
    await waitFor(() => expect(store.get()?.authLoading).toBe(false));
    await waitFor(() => expect(store.get()?.hasAdmin).toBe(true));

    const callsBeforeLogin = meCalls;
    await act(async () => {
      await store.get()?.login("admin@example.com", "correct horse battery");
    });
    expect(meCalls).toBeGreaterThan(callsBeforeLogin);
    await waitFor(() => expect(store.get()?.user?.email).toBe("admin@example.com"));
  });

  it("exposes the live state and translates job notifications", async () => {
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    installFetch(sessionHandler);
    const store = renderStore();

    await waitFor(() => expect(store.get()?.user?.email).toBe("admin@example.com"));
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    await waitFor(() => expect(store.get()?.language).toBe("FR"));
    const source = FakeEventSource.instances[0]!;
    act(() => source.open());
    expect(store.get()?.liveConnected).toBe(true);

    act(() => {
      source.emit("notification", { key: "job.success", params: { project: "alpha" } });
      source.emit("notification", { key: "job.cancelled", params: {} });
      source.emit("notification", { key: "unknown.key", params: { project: "alpha" } });
    });

    expect(toast.success).toHaveBeenCalledWith(
      `${translate("Job completed", "FR")} · alpha`,
      undefined,
    );
    expect(toast.info).toHaveBeenCalledWith(translate("Job cancelled", "FR"), undefined);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("falls back to the server default language when the browser is unsupported", async () => {
    setBrowserLanguage("de-DE");
    installFetch(() => ({ ...anonymousMe, default_language: "fr" }));
    const store = renderStore();

    await waitFor(() => expect(store.get()?.language).toBe("FR"));
  });

  it("prefers a stored language over the browser and server defaults", async () => {
    window.localStorage.setItem("ddev-language", "en");
    setBrowserLanguage("fr-FR");
    installFetch(() => ({ ...anonymousMe, default_language: "fr" }));
    const store = renderStore();

    await waitFor(() => expect(store.get()?.authLoading).toBe(false));
    expect(store.get()?.language).toBe("EN");
  });

  it("prefers the account language over the stored language", async () => {
    window.localStorage.setItem("ddev-language", "en");
    setBrowserLanguage("de-DE");
    installFetch(sessionHandler);
    const store = renderStore();

    await waitFor(() => expect(store.get()?.user?.email).toBe("admin@example.com"));
    await waitFor(() => expect(store.get()?.language).toBe("FR"));
  });

  it("keeps a manual language change when an English profile loads", async () => {
    let currentMe: MeResponse = { ...anonymousMe, default_language: "en" };
    installFetch((url, init) => {
      if (url.endsWith("/api/auth/me")) return currentMe;
      return sessionHandler(url, init);
    });
    const store = renderStore();

    await waitFor(() => expect(store.get()?.authLoading).toBe(false));
    act(() => store.get()?.setLanguage("FR"));
    expect(store.get()?.language).toBe("FR");
    expect(window.localStorage.getItem("ddev-language")).toBe("FR");

    currentMe = englishAdminMe;
    await act(async () => {
      await store.get()?.refreshMe();
    });

    await waitFor(() => expect(store.get()?.user?.email).toBe("admin@example.com"));
    expect(store.get()?.language).toBe("FR");
  });

  it("resets the manual language guard on logout so the next profile applies", async () => {
    let currentMe: MeResponse = englishAdminMe;
    const fetchMock = installFetch((url, init) => {
      if (url.endsWith("/api/auth/me")) return currentMe;
      if (url.endsWith("/api/auth/login")) return jsonResponse(englishAdminMe);
      if (url.endsWith("/api/auth/logout")) return new Response(null, { status: 204 });
      return sessionHandler(url, init);
    });
    const store = renderStore();

    await waitFor(() => expect(store.get()?.user?.email).toBe("admin@example.com"));
    act(() => store.get()?.setLanguage("FR"));
    expect(store.get()?.language).toBe("FR");

    currentMe = anonymousMe;
    await act(async () => {
      await store.get()?.logout();
    });
    expect(store.get()?.user).toBeNull();

    currentMe = englishAdminMe;
    await act(async () => {
      await store.get()?.login("admin@example.com", "correct horse battery");
    });

    await waitFor(() => expect(store.get()?.user?.email).toBe("admin@example.com"));
    await waitFor(() => expect(store.get()?.language).toBe("EN"));
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/api/profile"))).toBe(true);
  });
});
