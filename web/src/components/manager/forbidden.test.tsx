import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { AdminGuard } from "./admin";
import { Forbidden } from "./common";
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

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installFetch(me: MeResponse) {
  const mock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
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

function renderForbidden() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Forbidden />
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

function renderGuard() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <AdminGuard>
          <div>Admin content</div>
        </AdminGuard>
      </ManagerProvider>
    </QueryClientProvider>,
  );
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

describe("forbidden screen", () => {
  it("renders the 403 page with the viewer role", async () => {
    installFetch(viewerMe);
    renderForbidden();

    expect(screen.getByText("403 · FORBIDDEN")).toBeInTheDocument();
    expect(screen.getByText("Administrator privileges required")).toBeInTheDocument();
    expect(await screen.findByText("Your Viewer role cannot view this page.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to overview" })).toHaveAttribute("href", "/");
  });

  it("hides admin content behind the 403 guard for a viewer", async () => {
    installFetch(viewerMe);
    renderGuard();

    expect(await screen.findByText("403 · FORBIDDEN")).toBeInTheDocument();
    expect(screen.getByText("Your Viewer role cannot view this page.")).toBeInTheDocument();
    expect(screen.queryByText("Admin content")).not.toBeInTheDocument();
  });

  it("lets an admin through the guard", async () => {
    installFetch(adminMe);
    renderGuard();

    expect(await screen.findByText("Admin content")).toBeInTheDocument();
    expect(screen.queryByText("403 · FORBIDDEN")).not.toBeInTheDocument();
  });
});
