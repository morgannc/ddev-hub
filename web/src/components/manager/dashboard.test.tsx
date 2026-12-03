import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { Dashboard } from "./dashboard";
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

const runningProject = {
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
  mailpit_url: null,
  docroot: "web",
  tags: [],
  owner: "",
  last_seen: "2026-12-02T08:00:00+00:00",
  services: [
    { name: "alpha-web", service: "web", status: "running" },
    { name: "alpha-db", service: "db", status: "running" },
    { name: "alpha-router", service: "router", status: "running" },
  ],
};

const degradedProject = {
  ...runningProject,
  name: "gamma",
  approot: "/home/morgann/projects/gamma",
  status: "degraded",
  cpu_percent: 0,
  memory_mb: 0,
  urls: [],
  services: [{ name: "gamma-web", service: "web", status: "exited" }],
};

const runningJob = {
  id: "job-1",
  type: "restart",
  project: "alpha",
  status: "running",
  user_id: 1,
  created_at: "2026-12-02T08:00:00+00:00",
  started_at: "2026-12-02T08:00:00+00:00",
  finished_at: null,
  exit_code: null,
  log_path: "job-1.log",
  error: null,
};

const hostPoint = {
  timestamp: "2026-12-02T08:00:00+00:00",
  cpu_percent: 42.5,
  memory_total_bytes: 8_000_000_000,
  memory_used_bytes: 3_000_000_000,
  memory_available_bytes: 5_000_000_000,
  memory_percent: 37.5,
  load_average: [0.7, 0.8, 0.9],
  disks: [
    {
      mount: "/",
      total_bytes: 100_000_000_000,
      used_bytes: 50_000_000_000,
      free_bytes: 50_000_000_000,
      percent: 50,
    },
  ],
};

const dashboardWithData = {
  kpis: {
    total: 2,
    running: 1,
    stopped: 0,
    degraded: 1,
    missing: 0,
    jobs_running: 1,
    jobs_queued: 1,
  },
  alerts: [
    { code: "agent.down", severity: "error", params: {} },
    { code: "project.degraded", severity: "warning", params: { project: "gamma" } },
    { code: "project.missing", severity: "error", params: { project: "delta" } },
    { code: "security.ip_filter_disabled", severity: "warning", params: {} },
  ],
  recent_activity: [],
  running_jobs: [],
  host: hostPoint,
  agent_connected: true,
};

const emptyDashboard = {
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
  agent_connected: false,
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installFetch(payload: {
  projects: unknown[];
  jobs: unknown[];
  dashboard: unknown;
  points: unknown[];
}) {
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/api/auth/me")) return jsonResponse(adminMe);
    if (url.endsWith("/api/projects")) return jsonResponse({ projects: payload.projects });
    if (url.endsWith("/api/jobs")) return jsonResponse({ jobs: payload.jobs });
    if (url.endsWith("/api/dashboard")) return jsonResponse(payload.dashboard);
    if (url.includes("/api/metrics/host")) {
      return jsonResponse({ range: "15m", seconds: 900, points: payload.points });
    }
    return jsonResponse({}, 404);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

class FakeEventSource {
  addEventListener(): void {}
  removeEventListener(): void {}
  close(): void {}
}

class FakeResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

function renderDashboard() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Dashboard />
      </ManagerProvider>
    </QueryClientProvider>,
  );
  return client;
}

function card(label: string): HTMLElement {
  const element = screen.getByText(label).closest(".stat-card");
  if (!(element instanceof HTMLElement)) throw new Error(`missing card ${label}`);
  return element;
}

beforeEach(() => {
  setCurrentLanguage("EN");
  window.localStorage.clear();
  document.cookie = "hub_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("dashboard", () => {
  it("renders the API KPIs, host metrics, alerts and running jobs", async () => {
    installFetch({
      projects: [runningProject, degradedProject],
      jobs: [runningJob],
      dashboard: dashboardWithData,
      points: [hostPoint],
    });
    renderDashboard();

    expect(await screen.findByText("Agent is unreachable")).toBeInTheDocument();
    expect(screen.getByText("Project needs attention")).toBeInTheDocument();
    expect(screen.getByText("gamma")).toHaveClass("mono");
    expect(screen.getByText("Project is missing")).toBeInTheDocument();
    expect(screen.getByText("delta")).toHaveClass("mono");
    expect(screen.getByText("IP filtering is disabled")).toBeInTheDocument();

    const projects = card("Projects");
    expect(projects).toHaveTextContent(/1\s*\/\s*2/);

    const cpu = card("Host CPU");
    expect(cpu).toHaveTextContent("42.5");
    expect(cpu).not.toHaveTextContent("—");

    const memory = card("Host memory");
    expect(memory).toHaveTextContent("3.0 / 8.0 GB");
    expect(memory).not.toHaveTextContent("—");

    const disk = card("Disk usage");
    expect(disk).toHaveTextContent("50.0%");
    expect(disk).not.toHaveTextContent("—");

    const containers = card("Containers");
    expect(containers).toHaveTextContent("3");
    expect(containers).not.toHaveTextContent("—");

    expect(screen.getByText("Running jobs")).toBeInTheDocument();
    expect(screen.getByText("1 active")).toBeInTheDocument();
    expect(screen.getByText("1 queued")).toBeInTheDocument();
    expect(screen.getByText("Restart")).toBeInTheDocument();
    expect(screen.queryByText("50%")).toBeNull();
    expect(screen.queryByText("Trend")).toBeNull();
    expect(screen.getAllByText("Live").length).toBeGreaterThan(0);
  });

  it("shows unavailable metrics instead of zeros without dashboard data", async () => {
    installFetch({ projects: [], jobs: [], dashboard: emptyDashboard, points: [] });
    renderDashboard();

    expect(await screen.findByText("Dashboard data unavailable")).toBeInTheDocument();
    expect(screen.queryByText("No alerts")).toBeNull();
    expect(card("Projects")).toHaveTextContent(/0\s*\/\s*0/);
    expect(card("Host CPU")).toHaveTextContent("—");
    expect(card("Host memory")).toHaveTextContent("—");
    expect(card("Disk usage")).toHaveTextContent("—");
    expect(card("Containers")).toHaveTextContent("—");
    await waitFor(() => expect(screen.getByText("Dashboard data unavailable")).toBeInTheDocument());
  });
});
