import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { ManagerShell } from "./shell";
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
  return {
    Link,
    useRouterState: (options?: {
      select?: (state: { location: { pathname: string } }) => unknown;
    }) => {
      const state = { location: { pathname: "/" } };
      return options?.select ? options.select(state) : state;
    },
    useNavigate: () => () => {},
  };
});

const adminMe: MeResponse = {
  user: {
    id: 1,
    email: "ada@example.com",
    name: "Ada Lovelace",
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
  user: {
    id: 2,
    email: "vic@example.com",
    name: "Vic Viewer",
    role: "viewer",
    language: "en",
    active: true,
    must_change_password: false,
  },
  role: "viewer",
  permissions: ["projects.view", "projects.logs", "projects.control", "jobs.view"],
  must_change_password: false,
  has_admin: true,
  default_language: "en",
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installFetch(me: MeResponse, options: { ipFilterEnabled?: boolean } = {}) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
    if (url.endsWith("/api/system/info")) {
      return jsonResponse({
        hub_version: "0.1.0",
        agent: "ok",
        ddev_version: "1.24.0",
        docker_version: "27.0.0",
        os: "Linux",
        hostname: "hub",
        cpu_count: 4,
        memory_total_bytes: 8_000_000_000,
        memory_available_bytes: 6_000_000_000,
        load_average: [0.2, 0.3, 0.4],
        ip_filter_enabled: options.ipFilterEnabled ?? true,
        public_url: "https://ddev-hub.ddev.site",
        exposure_warning: false,
      });
    }
    if (url.endsWith("/api/projects")) return jsonResponse({ projects: [] });
    if (url.endsWith("/api/jobs")) return jsonResponse({ jobs: [] });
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
        agent_connected: true,
      });
    }
    if (url.includes("/api/metrics/host")) return jsonResponse({ points: [] });
    return jsonResponse({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  readonly options: EventSourceInit | undefined;
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  close = vi.fn();
  constructor(url: string, options?: EventSourceInit) {
    this.url = url;
    this.options = options;
    FakeEventSource.instances.push(this);
  }
  addEventListener(): void {}
  removeEventListener(): void {}
  open(): void {
    this.onopen?.(new Event("open"));
  }
  fail(): void {
    this.onerror?.(new Event("error"));
  }
}

function renderShell() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <ManagerShell>
          <div>Workspace content</div>
        </ManagerShell>
      </ManagerProvider>
    </QueryClientProvider>,
  );
  return client;
}

beforeEach(() => {
  setCurrentLanguage("EN");
  window.localStorage.clear();
  document.cookie = "hub_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("manager shell", () => {
  it("shows the administration navigation and the real identity for an admin", async () => {
    installFetch(adminMe);
    renderShell();

    await waitFor(() => expect(screen.getByText("AL")).toBeInTheDocument());
    expect(screen.getByRole("link", { name: "Users" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Roles & permissions" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Audit log" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings" })).toBeInTheDocument();

    const trigger = screen.getByRole("button", { name: "User menu" });
    fireEvent.keyDown(trigger, { key: "Enter" });

    expect(await screen.findByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.getByText("ada@example.com")).toBeInTheDocument();
  });

  it("hides the administration navigation for a viewer", async () => {
    installFetch(viewerMe);
    renderShell();

    await waitFor(() => expect(screen.getByText("VV")).toBeInTheDocument());
    expect(screen.queryByRole("link", { name: "Users" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Roles & permissions" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Audit log" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Settings" })).not.toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("shows the IP filtering banner to an admin when filtering is disabled", async () => {
    installFetch(adminMe, { ipFilterEnabled: false });
    renderShell();

    await waitFor(() => expect(screen.getByText("AL")).toBeInTheDocument());
    expect(
      await screen.findByText(
        "IP filtering is disabled. Restrict access before exposing DDEV Hub publicly.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Configure settings" })).toHaveAttribute(
      "href",
      "/admin/settings",
    );
  });

  it("hides the IP filtering banner when filtering is enabled", async () => {
    const fetchMock = installFetch(adminMe, { ipFilterEnabled: true });
    renderShell();

    await waitFor(() => expect(screen.getByText("AL")).toBeInTheDocument());
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/api/system/info"))).toBe(
        true,
      ),
    );
    expect(
      screen.queryByText(
        "IP filtering is disabled. Restrict access before exposing DDEV Hub publicly.",
      ),
    ).not.toBeInTheDocument();
  });

  it("does not request or show the IP filtering banner for a viewer", async () => {
    const fetchMock = installFetch(viewerMe, { ipFilterEnabled: false });
    renderShell();

    await waitFor(() => expect(screen.getByText("VV")).toBeInTheDocument());
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/api/system/info"))).toBe(
      false,
    );
    expect(
      screen.queryByText(
        "IP filtering is disabled. Restrict access before exposing DDEV Hub publicly.",
      ),
    ).not.toBeInTheDocument();
  });

  it("shows offline when the event stream is unavailable", async () => {
    installFetch(adminMe);
    renderShell();

    await waitFor(() => expect(screen.getByText("AL")).toBeInTheDocument());
    expect(screen.getByText("Offline")).toBeInTheDocument();
  });

  it("reflects the live event stream connection state", async () => {
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    installFetch(adminMe);
    renderShell();

    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1));
    act(() => FakeEventSource.instances[0]!.open());
    expect(await screen.findByText("Live")).toBeInTheDocument();

    act(() => FakeEventSource.instances[0]!.fail());
    expect(await screen.findByText("Offline")).toBeInTheDocument();
  });
});
