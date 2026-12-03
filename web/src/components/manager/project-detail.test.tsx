import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { ProjectDetail } from "./project-detail";
import { ManagerProvider } from "./store";
import { setCurrentLanguage } from "@/lib/i18n";
import type { MeResponse } from "@/lib/api";

vi.mock("@tanstack/react-router", async () => {
  const React = await import("react");
  type LinkProps = AnchorHTMLAttributes<HTMLAnchorElement> & {
    to?: string;
    params?: unknown;
    children?: ReactNode;
  };
  const Link = React.forwardRef<HTMLAnchorElement, LinkProps>(function MockLink(
    { to, params: _params, children, ...rest },
    ref,
  ) {
    return React.createElement(
      "a",
      { ...rest, ref, href: typeof to === "string" ? to : "#" },
      children,
    );
  });
  return { Link };
});

const adminMe: MeResponse = {
  user: {
    id: 1,
    email: "admin@example.com",
    name: "Admin",
    role: "admin",
    language: "en",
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

const viewerMe: MeResponse = {
  ...adminMe,
  user: {
    id: 2,
    email: "viewer@example.com",
    name: "Viewer",
    role: "viewer",
    language: "en",
    active: true,
    must_change_password: false,
  },
  role: "viewer",
  permissions: ["projects.view", "projects.logs", "projects.control", "jobs.view"],
};

const alpha = {
  name: "alpha",
  approot: "/home/morgann/projects/alpha",
  status: "running",
  self: false,
  outside_root: false,
  cpu_percent: 12.3,
  memory_mb: 256,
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
  mailpit_url: "https://alpha.ddev.site:8026",
  docroot: "web",
  tags: ["client"],
  owner: "Morgan",
  last_seen: "2026-12-02T08:00:00+00:00",
  services: [
    {
      name: "alpha-web",
      service: "web",
      status: "running",
      health: "healthy",
      url: "https://alpha.ddev.site",
      ports: ["443:80", "80:80"],
    },
    {
      name: "alpha-db",
      service: "db",
      status: "running",
      health: "healthy",
      ports: ["3306:3306"],
    },
  ],
};

const beta = {
  ...alpha,
  name: "beta",
  approot: "/srv/external/beta",
  status: "stopped",
  outside_root: true,
  urls: [],
  mailpit_url: null,
  tags: [],
  owner: "Alex",
  services: [],
};

const emptyDashboard = {
  kpis: {
    total: 2,
    running: 1,
    stopped: 1,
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

const metricPoints = [
  { cpu_percent: 12.5, memory_mb: 256 },
  { cpu_percent: 18.5, memory_mb: 512 },
];

const activityPayload = {
  audit: [
    {
      id: 12,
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
  jobs: [
    {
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
    },
  ],
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installFetch(me: MeResponse = adminMe) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
    if (url.endsWith("/api/projects") && method === "GET")
      return jsonResponse({ projects: [alpha, beta] });
    if (url.endsWith("/api/jobs")) return jsonResponse({ jobs: [] });
    if (url.endsWith("/api/dashboard")) return jsonResponse(emptyDashboard);
    if (url.endsWith("/api/projects/alpha/meta")) {
      return jsonResponse(JSON.parse(String(init?.body ?? "{}")));
    }
    if (url.includes("/api/metrics/host"))
      return jsonResponse({ range: "15m", seconds: 900, points: [] });
    if (url.includes("/api/projects/alpha/metrics"))
      return jsonResponse({ range: "15m", seconds: 900, points: metricPoints });
    if (url.includes("/api/projects/alpha/activity")) return jsonResponse(activityPayload);
    return jsonResponse({}, 404);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

class FakeResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

type Listener = (event: MessageEvent<string>) => void;

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  closed = 0;
  onerror: (() => void) | null = null;
  private readonly listeners = new Map<string, Set<Listener>>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: EventListenerOrEventListenerObject): void {
    const set = this.listeners.get(type) ?? new Set<Listener>();
    if (typeof listener === "function") set.add(listener as Listener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: string, listener: EventListenerOrEventListenerObject): void {
    if (typeof listener === "function") this.listeners.get(type)?.delete(listener as Listener);
  }

  emit(type: string, data: string): void {
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ data } as MessageEvent<string>);
    }
  }

  close(): void {
    this.closed += 1;
  }
}

function logSource() {
  return FakeEventSource.instances.find((source) => source.url.includes("/logs?"));
}

function Harness({ name, initialTab }: { name: string; initialTab: string }) {
  const [tab, setTab] = useState(initialTab);
  return <ProjectDetail name={name} tab={tab} changeTab={setTab} />;
}

function renderDetail(name: string, initialTab = "Overview") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Harness name={name} initialTab={initialTab} />
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  setCurrentLanguage("EN");
  window.localStorage.clear();
  document.cookie = "hub_csrf=csrf-test-token; path=/";
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("project detail", () => {
  it("renders real overview configuration, URLs and services without fictional blocks", async () => {
    installFetch();
    renderDetail("alpha");

    await screen.findByText("alpha-web");
    expect(screen.getByText("alpha-db")).toBeInTheDocument();
    expect(screen.getByText("alpha.ddev.site:8026")).toBeInTheDocument();
    expect(screen.getByText("Docroot")).toBeInTheDocument();
    expect(screen.getByText(/443:80 · 80:80/)).toBeInTheDocument();

    expect(screen.queryByText("Adminer")).toBeNull();
    expect(screen.queryByText("Solr")).toBeNull();
    expect(screen.queryByText("Mutagen")).toBeNull();
    expect(screen.queryByText("Node.js version")).toBeNull();
    expect(screen.queryByText("Performance mode")).toBeNull();
  });

  it("disables project actions outside the configured root", async () => {
    installFetch();
    renderDetail("beta");

    const start = await screen.findByRole("button", { name: "Start beta" });
    expect(start).toBeDisabled();
  });

  it("renders CPU and memory values from the project metrics API", async () => {
    installFetch();
    renderDetail("alpha", "Resources");

    expect(await screen.findByText("18.5%")).toBeInTheDocument();
    expect(screen.getByText("512 MB")).toBeInTheDocument();
    expect(screen.getByText("5 GB")).toBeInTheDocument();
  });

  it("streams real log lines over SSE and closes on unmount", async () => {
    installFetch();
    const view = renderDetail("alpha", "Logs");

    await waitFor(() => expect(logSource()).toBeDefined());
    const source = logSource();
    expect(source?.url).toBe("/api/projects/alpha/logs?service=web&tail=200");
    source?.emit("log", "2026-12-02 10:00:00 [web] hello from the agent");

    expect(await screen.findByText(/hello from the agent/)).toBeInTheDocument();

    view.unmount();
    await waitFor(() => expect(source?.closed).toBeGreaterThan(0));
  });

  it("closes the log stream when leaving the Logs tab", async () => {
    installFetch();
    renderDetail("alpha", "Logs");

    await waitFor(() => expect(logSource()).toBeDefined());
    const source = logSource();
    fireEvent.click(screen.getByRole("button", { name: "Overview" }));

    await waitFor(() => expect(source?.closed).toBeGreaterThan(0));
  });

  it("shows project audit entries and recent jobs", async () => {
    installFetch();
    renderDetail("alpha", "Activity");

    expect(await screen.findByText("admin@example.com")).toBeInTheDocument();
    expect(screen.getByText(/Project metadata updated/)).toBeInTheDocument();
    expect(screen.getByText(/success/)).toBeInTheDocument();
    expect(screen.getAllByText("Restart").length).toBeGreaterThan(0);
    expect(screen.getByText("Completed")).toBeInTheDocument();
    expect(screen.queryByText("Activity will appear here once the API is connected.")).toBeNull();
  });

  it("renders not found for an unknown project without querying its metrics", async () => {
    const fetchMock = installFetch();
    renderDetail("ghost");

    expect(await screen.findByText("Project not found")).toBeInTheDocument();
    const requested = fetchMock.mock.calls.map(([url]) => String(url));
    expect(requested.some((url) => url.includes("/api/projects/ghost/"))).toBe(false);
  });

  it("updates project tags and owner through the meta endpoint for an admin", async () => {
    const fetchMock = installFetch();
    renderDetail("alpha");

    fireEvent.click(await screen.findByRole("button", { name: "Edit tags" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Tags (comma separated)"), {
      target: { value: "client, prod" },
    });
    fireEvent.change(within(dialog).getByLabelText("Owner"), {
      target: { value: "Morgan" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) =>
        String(url).endsWith("/api/projects/alpha/meta"),
      );
      expect(call).toBeDefined();
      expect(call?.[1]?.method).toBe("PUT");
      expect(call?.[1]?.body).toBe(JSON.stringify({ tags: ["client", "prod"], owner: "Morgan" }));
    });
  });

  it("hides metadata editing from a viewer", async () => {
    installFetch(viewerMe);
    renderDetail("alpha");

    expect(await screen.findByText("alpha-web")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit tags" })).toBeNull();
  });
});
