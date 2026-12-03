import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { Projects } from "./projects";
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
  mailpit_url: null,
  docroot: "web",
  tags: ["client"],
  owner: "Morgan",
  last_seen: "2026-12-02T08:00:00+00:00",
  services: [
    { name: "alpha-web", service: "web", status: "running" },
    { name: "alpha-db", service: "db", status: "running" },
  ],
};

const beta = {
  ...alpha,
  name: "beta",
  approot: "/srv/external/beta",
  status: "stopped",
  outside_root: true,
  cpu_percent: 0,
  memory_mb: 0,
  type: "wordpress",
  cms: "wordpress",
  cms_version: "6.7",
  php_version: "8.2",
  database: "mysql 8.0",
  urls: [],
  tags: ["archive"],
  owner: "Alex",
  services: [],
};

const gamma = {
  ...alpha,
  name: "gamma",
  approot: "/home/morgann/projects/gamma",
  status: "degraded",
  cpu_percent: 0,
  memory_mb: 0,
  type: "laravel",
  cms: "laravel",
  cms_version: "11",
  php_version: "8.4",
  database: "postgres 16",
  tags: [],
  owner: "Morgan",
  services: [{ name: "gamma-web", service: "web", status: "exited" }],
};

const emptyDashboard = {
  kpis: {
    total: 3,
    running: 1,
    stopped: 1,
    degraded: 1,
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

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installFetch(me: MeResponse) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
    if (url.endsWith("/api/projects") && method === "GET")
      return jsonResponse({ projects: [alpha, beta, gamma] });
    if (url.endsWith("/api/jobs")) return jsonResponse({ jobs: [] });
    if (url.endsWith("/api/dashboard")) return jsonResponse(emptyDashboard);
    if (url.includes("/api/metrics/host"))
      return jsonResponse({ range: "15m", seconds: 900, points: [] });
    if (url.endsWith("/api/projects/bulk")) return jsonResponse({ jobs: [], errors: [] }, 202);
    if (url.endsWith("/api/discovery/rescan")) return jsonResponse({ status: "ok" });
    if (url.endsWith("/meta")) return jsonResponse({ tags: [], owner: "" });
    if (url.endsWith("/actions")) return jsonResponse({ id: "job-1" }, 201);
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

function renderProjects(me: MeResponse = adminMe) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Projects />
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

function projectLink(name: string) {
  return screen.findByRole("link", { name });
}

beforeEach(() => {
  setCurrentLanguage("EN");
  window.localStorage.clear();
  document.cookie = "hub_csrf=csrf-test-token; path=/";
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("projects", () => {
  it("renders API projects, the outside root badge and real-data filters", async () => {
    installFetch(adminMe);
    renderProjects();

    await projectLink("alpha");
    expect(screen.getByRole("link", { name: "beta" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "gamma" })).toBeInTheDocument();
    expect(screen.getByText("Outside root")).toBeInTheDocument();
    expect(screen.getByText("3 of 3 projects")).toBeInTheDocument();
    expect(screen.getAllByText("alpha.ddev.site").length).toBeGreaterThan(0);

    fireEvent.change(screen.getByLabelText("Status filter"), { target: { value: "Degraded" } });
    await waitFor(() => expect(screen.queryByRole("link", { name: "alpha" })).toBeNull());
    expect(screen.getByRole("link", { name: "gamma" })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Status filter"), {
      target: { value: "All statuses" },
    });
    fireEvent.change(screen.getByLabelText("Type filter"), { target: { value: "wordpress" } });
    await waitFor(() => expect(screen.queryByRole("link", { name: "alpha" })).toBeNull());
    expect(screen.getByRole("link", { name: "beta" })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Type filter"), { target: { value: "All types" } });
    fireEvent.change(screen.getByLabelText("Search projects"), { target: { value: "gamma" } });
    await waitFor(() => expect(screen.queryByRole("link", { name: "beta" })).toBeNull());
    expect(screen.getByRole("link", { name: "gamma" })).toBeInTheDocument();
  });

  it("sorts rows when a column header is clicked and toggles direction", async () => {
    installFetch(adminMe);
    renderProjects();

    await projectLink("alpha");

    const rowNames = () =>
      screen
        .getAllByRole("row")
        .slice(1)
        .map((row) => within(row).getAllByRole("link")[0]?.textContent);

    expect(rowNames()).toEqual(["alpha", "beta", "gamma"]);

    fireEvent.click(screen.getByRole("button", { name: "Project" }));
    await waitFor(() => expect(rowNames()).toEqual(["alpha", "beta", "gamma"]));

    fireEvent.click(screen.getByRole("button", { name: "Project" }));
    await waitFor(() => expect(rowNames()).toEqual(["gamma", "beta", "alpha"]));

    fireEvent.click(screen.getByRole("button", { name: "Memory" }));
    await waitFor(() => expect(rowNames()).toEqual(["beta", "gamma", "alpha"]));

    fireEvent.click(screen.getByRole("button", { name: "Memory" }));
    await waitFor(() => expect(rowNames()).toEqual(["alpha", "gamma", "beta"]));
  });

  it("sends selected projects to the bulk API with the chosen action", async () => {
    const fetchMock = installFetch(adminMe);
    renderProjects();

    await projectLink("alpha");
    fireEvent.click(screen.getByLabelText("Select project alpha"));
    fireEvent.click(screen.getByLabelText("Select project beta"));
    fireEvent.click(screen.getByRole("button", { name: "Start" }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/api/projects/bulk"));
      expect(call).toBeDefined();
      expect(call?.[1]?.method).toBe("POST");
      expect(call?.[1]?.body).toBe(
        JSON.stringify({ action: "start", projects: ["alpha", "beta"] }),
      );
    });
  });

  it("calls the single-project action endpoint from a row", async () => {
    const fetchMock = installFetch(adminMe);
    renderProjects();

    await projectLink("gamma");
    fireEvent.click(screen.getByRole("button", { name: "Start gamma" }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) =>
        String(url).endsWith("/api/projects/gamma/actions"),
      );
      expect(call).toBeDefined();
      expect(call?.[1]?.method).toBe("POST");
      expect(call?.[1]?.body).toBe(JSON.stringify({ action: "start" }));
    });
  });

  it("updates tags through the meta endpoint for an admin", async () => {
    const fetchMock = installFetch(adminMe);
    renderProjects();

    await projectLink("alpha");
    fireEvent.click(screen.getByLabelText("Select project alpha"));
    fireEvent.click(screen.getByRole("button", { name: "Add tag" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Tag"), { target: { value: "internal" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) =>
        String(url).endsWith("/api/projects/alpha/meta"),
      );
      expect(call).toBeDefined();
      expect(call?.[1]?.method).toBe("PUT");
      expect(call?.[1]?.body).toBe(
        JSON.stringify({ tags: ["client", "internal"], owner: "Morgan" }),
      );
    });
  });

  it("rescans the discovery registry for an admin", async () => {
    const fetchMock = installFetch(adminMe);
    renderProjects();

    await projectLink("alpha");
    fireEvent.click(screen.getByRole("button", { name: "Rescan projects" }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) =>
        String(url).endsWith("/api/discovery/rescan"),
      );
      expect(call).toBeDefined();
      expect(call?.[1]?.method).toBe("POST");
    });
  });

  it("keeps control actions active and disables tags for a viewer", async () => {
    installFetch(viewerMe);
    renderProjects(viewerMe);

    await projectLink("alpha");
    fireEvent.click(screen.getByLabelText("Select project alpha"));

    expect(screen.getByRole("button", { name: "Add tag" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Rescan projects" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Start" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Restart" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Stop alpha" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Start beta" })).toBeDisabled();
  });
});
