import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { toast as sonner } from "sonner";
import { Audit } from "./admin";
import { ManagerProvider } from "./store";
import { setCurrentLanguage } from "@/lib/i18n";
import type { MeResponse } from "@/lib/api";
import type { ApiAuditEntry, ApiUser } from "@/lib/api-types";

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

const adminUser: ApiUser = {
  id: 1,
  email: "admin@example.com",
  name: "Admin",
  role: "admin",
  language: "en",
  active: true,
  must_change_password: false,
  created_at: "2026-12-01T12:00:00+00:00",
  last_login_at: "2026-12-02T08:00:00+00:00",
};

const viewerUser: ApiUser = {
  id: 2,
  email: "viewer@example.com",
  name: "Viewer",
  role: "viewer",
  language: "fr",
  active: true,
  must_change_password: false,
  created_at: "2026-12-01T13:00:00+00:00",
  last_login_at: null,
};

const entries: ApiAuditEntry[] = [
  {
    id: 10,
    at: "2026-12-02T08:00:00+00:00",
    user_id: 1,
    user_email: "admin@example.com",
    ip: "203.0.113.10",
    action: "settings.update",
    target: "excluded_projects",
    result: "success",
    details: { count: 1 },
  },
  {
    id: 9,
    at: "2026-12-02T07:00:00+00:00",
    user_id: null,
    user_email: null,
    ip: "198.51.100.7",
    action: "auth.login",
    target: "admin@example.com",
    result: "failure",
    details: {},
  },
];

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

type FetchPayload = {
  me?: MeResponse;
  auditError?: { status: number; body: unknown };
};

function filterEntries(url: URL): ApiAuditEntry[] {
  const user = url.searchParams.get("user");
  const action = url.searchParams.get("action");
  return entries.filter(
    (entry) =>
      (!user || entry.user_email?.toLowerCase() === user.toLowerCase()) &&
      (!action || entry.action === action),
  );
}

function installFetch(payload: FetchPayload = {}) {
  const me = payload.me ?? adminMe;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
    if (method === "GET" && url.endsWith("/api/users"))
      return jsonResponse([adminUser, viewerUser]);
    if (url.includes("/api/audit/export.csv")) {
      return new Response("at,user_id,user_email,ip,action,target,result,details\n", {
        status: 200,
        headers: { "Content-Type": "text/csv; charset=utf-8" },
      });
    }
    if (url.startsWith("/api/audit?")) {
      if (payload.auditError) {
        return jsonResponse(payload.auditError.body, payload.auditError.status);
      }
      const filtered = filterEntries(new URL(url, "http://localhost"));
      return jsonResponse({ entries: filtered, total: filtered.length });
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

function renderAudit() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Audit />
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

function callsTo(fetchMock: ReturnType<typeof vi.fn>, suffix: string) {
  return fetchMock.mock.calls.filter(([url]) => String(url).endsWith(suffix));
}

function auditCalls(fetchMock: ReturnType<typeof vi.fn>) {
  return fetchMock.mock.calls.filter(
    ([url]) => String(url).startsWith("/api/audit?") && !String(url).includes("export.csv"),
  );
}

function paramsOf(call: unknown[] | undefined): URLSearchParams {
  return new URL(String(call?.[0]), "http://localhost").searchParams;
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

describe("audit screen", () => {
  it("loads the audit API and renders the audit columns with the total", async () => {
    const fetchMock = installFetch();
    renderAudit();

    const table = await screen.findByRole("table");
    expect(within(table).getByText("Settings updated")).toBeInTheDocument();
    expect(within(table).getByText("Login")).toBeInTheDocument();
    expect(within(table).getAllByText("admin@example.com")).toHaveLength(2);
    expect(within(table).getByText("System")).toBeInTheDocument();
    expect(within(table).getByText("203.0.113.10")).toBeInTheDocument();
    expect(within(table).getByText("198.51.100.7")).toBeInTheDocument();
    expect(within(table).getByText("Success")).toBeInTheDocument();
    expect(within(table).getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("2 events")).toBeInTheDocument();
    expect(screen.getByText("2 total")).toBeInTheDocument();

    const headers = within(table)
      .getAllByRole("columnheader")
      .map((cell) => cell.textContent);
    expect(headers).toEqual([
      "Date & time (UTC)",
      "User",
      "Action",
      "Target",
      "IP address",
      "Result",
    ]);

    expect(callsTo(fetchMock, "/api/users")).toHaveLength(1);
    const calls = auditCalls(fetchMock);
    expect(calls).toHaveLength(1);
    expect(paramsOf(calls[0]).get("limit")).toBe("200");
  });

  it("sends user and action filters to the API and filters search and result locally", async () => {
    const fetchMock = installFetch();
    renderAudit();
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Settings updated")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Audit user"), {
      target: { value: "admin@example.com" },
    });

    await waitFor(() =>
      expect(paramsOf(auditCalls(fetchMock).at(-1)).get("user")).toBe("admin@example.com"),
    );
    await waitFor(() =>
      expect(within(screen.getByRole("table")).queryByText("Login")).not.toBeInTheDocument(),
    );
    expect(within(screen.getByRole("table")).getByText("Settings updated")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Audit action"), {
      target: { value: "settings.update" },
    });

    await waitFor(() =>
      expect(paramsOf(auditCalls(fetchMock).at(-1)).get("action")).toBe("settings.update"),
    );
    expect(paramsOf(auditCalls(fetchMock).at(-1)).get("limit")).toBe("200");

    fireEvent.change(screen.getByLabelText("Search audit log"), { target: { value: "login" } });
    expect(await screen.findByText("No results found")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Search audit log"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Audit result"), { target: { value: "Failed" } });
    expect(await screen.findByText("No results found")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Audit result"), { target: { value: "Success" } });
    expect(await screen.findByRole("cell", { name: "Settings updated" })).toBeInTheDocument();
  });

  it("downloads the server CSV with the active user and action filters", async () => {
    const fetchMock = installFetch();
    const createObjectURL = vi.fn(() => "blob:audit-csv");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { configurable: true, value: createObjectURL });
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revokeObjectURL });
    const clicked: HTMLAnchorElement[] = [];
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicked.push(this);
    });

    renderAudit();
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Settings updated")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Audit action"), {
      target: { value: "settings.update" },
    });
    await waitFor(() =>
      expect(paramsOf(auditCalls(fetchMock).at(-1)).get("action")).toBe("settings.update"),
    );
    fireEvent.change(screen.getByLabelText("Audit user"), {
      target: { value: "admin@example.com" },
    });
    await waitFor(() => {
      const params = paramsOf(auditCalls(fetchMock).at(-1));
      expect(params.get("user")).toBe("admin@example.com");
      expect(params.get("action")).toBe("settings.update");
    });

    fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).includes("/api/audit/export.csv")),
      ).toBe(true),
    );

    const exportCall = fetchMock.mock.calls.find(([url]) =>
      String(url).includes("/api/audit/export.csv"),
    );
    const exportParams = paramsOf(exportCall);
    expect(exportParams.get("user")).toBe("admin@example.com");
    expect(exportParams.get("action")).toBe("settings.update");
    expect(exportParams.get("limit")).toBeNull();
    expect((exportCall?.[1] as RequestInit).credentials).toBe("include");

    expect(clickSpy).toHaveBeenCalled();
    expect(clicked).toHaveLength(1);
    expect(clicked[0]?.download).toBe("ddev-hub-audit.csv");
    expect(createObjectURL).toHaveBeenCalled();
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:audit-csv");
    expect(toastMessages("success")).toContain("Audit CSV exported");
  });

  it("shows the 403 guard to a viewer without calling the audit or users APIs", async () => {
    const fetchMock = installFetch({ me: viewerMe });
    renderAudit();

    expect(await screen.findByText("Administrator privileges required")).toBeInTheDocument();
    expect(screen.getByText("403 · FORBIDDEN")).toBeInTheDocument();
    expect(screen.queryByLabelText("Search audit log")).not.toBeInTheDocument();
    expect(auditCalls(fetchMock)).toHaveLength(0);
    expect(callsTo(fetchMock, "/api/users")).toHaveLength(0);
  });

  it("renders translated audit actions in French", async () => {
    const frMe: MeResponse = {
      ...adminMe,
      user: { ...adminMe.user!, language: "fr" },
      default_language: "fr",
    };
    setCurrentLanguage("FR");
    installFetch({ me: frMe });
    renderAudit();

    const table = await screen.findByRole("table");
    expect(within(table).getByText("Paramètres mis à jour")).toBeInTheDocument();
    expect(within(table).getByText("Connexion")).toBeInTheDocument();
    expect(within(table).queryByText("settings.update")).not.toBeInTheDocument();
  });

  it("shows an empty notice when the audit API fails", async () => {
    installFetch({
      auditError: {
        status: 500,
        body: { error: { code: "web.internal_error", message: "internal", params: {} } },
      },
    });
    renderAudit();

    expect(await screen.findByText("Unable to load the audit log")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
