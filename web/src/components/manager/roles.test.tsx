import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { Roles } from "./admin";
import { ManagerProvider } from "./store";
import { setCurrentLanguage } from "@/lib/i18n";
import { permissions } from "@/lib/domain";
import type { MeResponse } from "@/lib/api";
import type { ApiRolesResponse } from "@/lib/api-types";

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

const permissionKeys = [
  "projects.view",
  "projects.logs",
  "projects.control",
  "projects.meta",
  "jobs.view",
  "jobs.cancel",
  "users.manage",
  "settings.manage",
  "audit.view",
] as const;

const viewerAllowed = new Set([0, 1, 2, 4]);

const roles: ApiRolesResponse = {
  permissions: permissionKeys.map((key, index) => ({
    key,
    admin: true,
    viewer: viewerAllowed.has(index),
  })),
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
    if (method === "GET" && url.endsWith("/api/roles")) return jsonResponse(roles);
    if (method === "GET" && url.endsWith("/api/projects")) return jsonResponse({ projects: [] });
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

function renderRoles() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Roles />
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

function callsTo(fetchMock: ReturnType<typeof vi.fn>, suffix: string) {
  return fetchMock.mock.calls.filter(([url]) => String(url).endsWith(suffix));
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
  vi.unstubAllGlobals();
});

describe("roles screen", () => {
  it("renders the nine API permissions with the Admin and Viewer checks", async () => {
    const fetchMock = installFetch();
    renderRoles();

    expect(await screen.findByText(permissions[0])).toBeInTheDocument();
    expect(callsTo(fetchMock, "/api/roles")).toHaveLength(1);

    const table = screen.getByRole("table");
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(permissions.length);

    expect(
      within(table)
        .getAllByRole("columnheader")
        .map((cell) => cell.textContent),
    ).toEqual(["Permission", "Admin", "Viewer"]);

    permissions.forEach((label, index) => {
      const row = rows[index];
      if (!row) throw new Error(`missing row ${label}`);
      const cells = row.querySelectorAll("td");
      expect(cells[0]?.textContent).toBe(label);
      expect(cells[1]?.querySelector("svg")).not.toBeNull();
      if (viewerAllowed.has(index)) {
        expect(cells[2]?.querySelector("svg")).not.toBeNull();
      } else {
        expect(cells[2]?.querySelector("svg")).toBeNull();
        expect(cells[2]?.textContent).toBe("—");
      }
    });

    expect(
      screen.getByText("Full control over projects, team management, and system configuration."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Projects, metrics, and logs, with the ability to start and stop them."),
    ).toBeInTheDocument();
    expect(screen.getByText("Built-in roles apply to all projects.")).toBeInTheDocument();
  });

  it("shows the 403 guard to a viewer without loading the role matrix", async () => {
    const fetchMock = installFetch(viewerMe);
    renderRoles();

    expect(await screen.findByText("Administrator privileges required")).toBeInTheDocument();
    expect(screen.getByText("403 · FORBIDDEN")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(callsTo(fetchMock, "/api/roles")).toHaveLength(0);
  });
});
