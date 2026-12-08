import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { toast as sonner } from "sonner";
import { Settings } from "./settings";
import { ManagerProvider } from "./store";
import { setCurrentLanguage } from "@/lib/i18n";
import type { MeResponse } from "@/lib/api";
import type { ApiSettings, ApiSystemInfo } from "@/lib/api-types";

vi.mock("sonner", () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));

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

const settingsPayload: ApiSettings = { excluded_projects: ["legacy"] };

const systemPayload: ApiSystemInfo = {
  hub_version: "0.1.0",
  agent: "ok",
  ddev_version: "v1.25.5",
  docker_version: "29.1.2",
  os: "Docker Desktop",
  hostname: "ddev-hub-hub-agent",
  cpu_count: 8,
  memory_total_bytes: 8_217_731_072,
  memory_available_bytes: 6_527_377_408,
  load_average: [0.74, 0.96, 1.0],
  ip_filter_enabled: true,
  public_url: "https://ddev-hub.ddev.site",
  exposure_warning: false,
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

type FetchPayload = {
  me?: MeResponse;
  settings?: ApiSettings;
  settingsError?: { status: number; body: unknown };
  system?: ApiSystemInfo;
  systemError?: { status: number; body: unknown };
  saveError?: { status: number; body: unknown };
  rescanGate?: Promise<void>;
  rescanError?: { status: number; body: unknown };
};

function installFetch(payload: FetchPayload = {}) {
  const me = payload.me ?? adminMe;
  const settings = payload.settings ?? settingsPayload;
  const system = payload.system ?? systemPayload;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
    if (url.endsWith("/api/settings")) {
      if (method === "GET") {
        if (payload.settingsError) {
          return jsonResponse(payload.settingsError.body, payload.settingsError.status);
        }
        return jsonResponse(settings);
      }
      if (method === "PUT") {
        if (payload.saveError) {
          return jsonResponse(payload.saveError.body, payload.saveError.status);
        }
        const body = JSON.parse(String(init?.body ?? "{}")) as ApiSettings;
        return jsonResponse({
          excluded_projects: [...body.excluded_projects].sort(),
        });
      }
    }
    if (url.endsWith("/api/system/info")) {
      if (payload.systemError) {
        return jsonResponse(payload.systemError.body, payload.systemError.status);
      }
      return jsonResponse(system);
    }
    if (method === "POST" && url.endsWith("/api/discovery/rescan")) {
      if (payload.rescanGate) await payload.rescanGate;
      if (payload.rescanError) {
        return jsonResponse(payload.rescanError.body, payload.rescanError.status);
      }
      return jsonResponse({ status: "ok" });
    }
    if (url.endsWith("/api/projects")) return jsonResponse({ projects: [] });
    if (method === "GET" && url.endsWith("/api/jobs")) return jsonResponse({ jobs: [] });
    if (url.endsWith("/api/dashboard")) {
      return jsonResponse({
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
      });
    }
    if (url.includes("/api/metrics/host")) {
      return jsonResponse({ range: "15m", seconds: 900, points: [] });
    }
    return jsonResponse({}, 404);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

class NoopEventSource {
  close(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
}

function renderSettings() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Settings />
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

function callsTo(fetchMock: ReturnType<typeof vi.fn>, suffix: string) {
  return fetchMock.mock.calls.filter(([url]) => String(url).endsWith(suffix));
}

function settingsCalls(fetchMock: ReturnType<typeof vi.fn>, method: "GET" | "PUT") {
  return callsTo(fetchMock, "/api/settings").filter(
    ([, init]) => ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === method,
  );
}

function rowFor(label: string): HTMLElement {
  const title = screen.getByText(label);
  const row = title.closest(".setting-row");
  if (!row) throw new Error(`Missing setting row for ${label}`);
  return row as HTMLElement;
}

function toastMessages(level: "success" | "error" | "info") {
  return vi.mocked(sonner[level]).mock.calls.map(([message]) => message);
}

beforeEach(() => {
  setCurrentLanguage("EN");
  window.localStorage.clear();
  document.cookie = "hub_csrf=csrf-test-token; path=/";
  vi.clearAllMocks();
  vi.stubGlobal("EventSource", NoopEventSource);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("settings screen", () => {
  it("loads exclusions and the real system information from the API", async () => {
    const fetchMock = installFetch();
    renderSettings();

    expect(await screen.findByText("legacy")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Project name")).toBeInTheDocument();
    expect(settingsCalls(fetchMock, "GET")).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "System" }));

    expect(await screen.findByText("System information")).toBeInTheDocument();
    expect(rowFor("DDEV Hub")).toHaveTextContent("0.1.0");
    expect(rowFor("Agent")).toHaveTextContent("ok");
    expect(rowFor("DDEV version")).toHaveTextContent("v1.25.5");
    expect(rowFor("Docker version")).toHaveTextContent("29.1.2");
    expect(rowFor("Installation")).toHaveTextContent("Docker Desktop");
    expect(rowFor("CPU cores")).toHaveTextContent("8");
    const expectedMemory = new Intl.NumberFormat(undefined, {
      style: "unit",
      unit: "gigabyte",
      unitDisplay: "short",
      maximumFractionDigits: 1,
    }).format(8_217_731_072 / 1e9);
    expect(rowFor("Memory")).toHaveTextContent(expectedMemory);
    expect(rowFor("IP filtering")).toHaveTextContent("Enabled");
    expect(screen.queryByTestId("exposure-warning")).not.toBeInTheDocument();
    expect(rowFor("Listen address")).toHaveTextContent("https://ddev-hub.ddev.site");
    expect(callsTo(fetchMock, "/api/system/info")).toHaveLength(1);
  });

  it("shows the public exposure warning when the allowlist is empty", async () => {
    installFetch({
      system: {
        ...systemPayload,
        ip_filter_enabled: false,
        public_url: "https://hub.example.com",
        exposure_warning: true,
      },
    });
    renderSettings();

    fireEvent.click(await screen.findByRole("button", { name: "System" }));

    const warning = await screen.findByTestId("exposure-warning");
    expect(warning).toHaveTextContent("HUB_ALLOWED_IPS");
    expect(warning).toHaveTextContent("VPN");
  });

  it("adds and removes exclusions locally, then saves them with PUT", async () => {
    const fetchMock = installFetch();
    renderSettings();
    expect(await screen.findByText("legacy")).toBeInTheDocument();

    const input = screen.getByPlaceholderText("Project name");
    fireEvent.change(input, { target: { value: "alpha" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(screen.getByText("alpha")).toBeInTheDocument();

    fireEvent.change(input, { target: { value: "alpha" } });
    expect(screen.getByRole("button", { name: "Add" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Remove exclusion legacy" }));
    expect(screen.queryByText("legacy")).not.toBeInTheDocument();

    const projectsBefore = callsTo(fetchMock, "/api/projects").length;
    const dashboardsBefore = callsTo(fetchMock, "/api/dashboard").length;

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(settingsCalls(fetchMock, "PUT")).toHaveLength(1));
    const put = settingsCalls(fetchMock, "PUT")[0];
    expect(put?.[1]).toMatchObject({ method: "PUT" });
    expect(JSON.parse(String((put?.[1] as RequestInit).body))).toEqual({
      excluded_projects: ["alpha"],
    });

    await waitFor(() => expect(toastMessages("success")).toContain("Settings saved"));
    await waitFor(() =>
      expect(callsTo(fetchMock, "/api/projects").length).toBeGreaterThan(projectsBefore),
    );
    await waitFor(() =>
      expect(callsTo(fetchMock, "/api/dashboard").length).toBeGreaterThan(dashboardsBefore),
    );
    expect(screen.getByText("alpha")).toBeInTheDocument();
    expect(screen.queryByText("legacy")).not.toBeInTheDocument();
  });

  it("requests a rescan, disables the button while waiting, and refreshes projects", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const fetchMock = installFetch({ rescanGate: gate });
    renderSettings();
    expect(await screen.findByText("legacy")).toBeInTheDocument();

    const projectsBefore = callsTo(fetchMock, "/api/projects").length;
    const button = screen.getByRole("button", { name: "Rescan now" });
    fireEvent.click(button);

    await waitFor(() => expect(callsTo(fetchMock, "/api/discovery/rescan")).toHaveLength(1));
    expect(button).toBeDisabled();
    expect(toastMessages("success")).not.toContain("Rescan started");

    release();

    await waitFor(() => expect(toastMessages("success")).toContain("Rescan started"));
    await waitFor(() => expect(button).not.toBeDisabled());
    const rescan = callsTo(fetchMock, "/api/discovery/rescan")[0];
    expect(rescan?.[1]).toMatchObject({ method: "POST" });
    await waitFor(() =>
      expect(callsTo(fetchMock, "/api/projects").length).toBeGreaterThan(projectsBefore),
    );
  });

  it("shows the 403 guard to a viewer without calling settings or system APIs", async () => {
    const fetchMock = installFetch({ me: viewerMe });
    renderSettings();

    expect(await screen.findByText("Administrator privileges required")).toBeInTheDocument();
    expect(screen.getByText("403 · FORBIDDEN")).toBeInTheDocument();
    expect(callsTo(fetchMock, "/api/settings")).toHaveLength(0);
    expect(callsTo(fetchMock, "/api/system/info")).toHaveLength(0);
  });

  it("shows sober error states when settings or system information fail", async () => {
    installFetch({
      settingsError: {
        status: 500,
        body: { error: { code: "web.internal_error", message: "internal", params: {} } },
      },
      systemError: {
        status: 500,
        body: { error: { code: "web.internal_error", message: "internal", params: {} } },
      },
    });
    renderSettings();

    expect(await screen.findByText("Unable to load settings.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "System" }));
    expect(await screen.findByText("Unable to load system information.")).toBeInTheDocument();
  });
});
