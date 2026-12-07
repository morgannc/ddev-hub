import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { toast as sonner } from "sonner";
import { Users } from "./admin";
import { ManagerProvider, useManager } from "./store";
import { setCurrentLanguage } from "@/lib/i18n";
import type { MeResponse } from "@/lib/api";
import type { ApiUser } from "@/lib/api-types";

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

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function emptyResponse(status = 204): Response {
  return new Response(null, { status });
}

type FetchPayload = {
  me?: MeResponse;
  users?: ApiUser[];
  createError?: { status: number; body: unknown };
};

function installFetch(payload: FetchPayload = {}) {
  const me = payload.me ?? adminMe;
  const users = payload.users ?? [adminUser, viewerUser];
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
    if (method === "GET" && url.endsWith("/api/users")) return jsonResponse(users);
    if (method === "POST" && url.endsWith("/api/users")) {
      if (payload.createError) {
        return jsonResponse(payload.createError.body, payload.createError.status);
      }
      return jsonResponse(
        {
          ...viewerUser,
          id: 3,
          email: "new@example.com",
          name: "New User",
          active: true,
          must_change_password: true,
          temporary_password: "Tmp-123456",
        },
        201,
      );
    }
    if (method === "PUT" && /\/api\/users\/\d+$/.test(url)) {
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      return jsonResponse({ ...viewerUser, ...body });
    }
    if (method === "POST" && url.endsWith("/reset-password")) {
      return jsonResponse({ ...viewerUser, temporary_password: "Reset-123456" });
    }
    if (method === "POST" && url.endsWith("/revoke-sessions")) return emptyResponse();
    if (method === "DELETE" && /\/api\/users\/\d+$/.test(url)) return emptyResponse();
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

function ConfirmHost() {
  const { confirmation, clearConfirmation } = useManager();
  if (!confirmation) return null;
  return (
    <div>
      <p>{confirmation.title}</p>
      <button
        type="button"
        onClick={() => {
          confirmation.action();
          clearConfirmation();
        }}
      >
        Confirm
      </button>
    </div>
  );
}

function renderUsers() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Users />
        <ConfirmHost />
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

function callsTo(fetchMock: ReturnType<typeof vi.fn>, suffix: string) {
  return fetchMock.mock.calls.filter(([url]) => String(url).endsWith(suffix));
}

function bodyOf(call: unknown[] | undefined) {
  return JSON.parse(String((call?.[1] as RequestInit | undefined)?.body ?? "{}")) as Record<
    string,
    unknown
  >;
}

function toastMessages(level: "success" | "error" | "info") {
  return vi.mocked(sonner[level]).mock.calls.map(([message]) => message);
}

function closeTempDialog() {
  const buttons = within(screen.getByRole("dialog")).getAllByRole("button", { name: "Close" });
  const button = buttons[0];
  if (!button) throw new Error("missing close button");
  fireEvent.click(button);
}

async function openMenu(name: string) {
  fireEvent.keyDown(screen.getByRole("button", { name: `Manage user ${name}` }), { key: "Enter" });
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

describe("users admin screen", () => {
  it("renders the API users and applies search and role filters", async () => {
    installFetch();
    renderUsers();

    expect(await screen.findByText("admin@example.com")).toBeInTheDocument();
    expect(screen.getByText("viewer@example.com")).toBeInTheDocument();
    expect(screen.getByText("2 team members")).toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Search users"), { target: { value: "viewer" } });
    expect(screen.queryByText("admin@example.com")).not.toBeInTheDocument();
    expect(screen.getByText("viewer@example.com")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Search users"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Filter user roles"), { target: { value: "Admin" } });
    expect(screen.getByText("admin@example.com")).toBeInTheDocument();
    expect(screen.queryByText("viewer@example.com")).not.toBeInTheDocument();
  });

  it("creates a user with the API payload and shows the temporary password once", async () => {
    const fetchMock = installFetch();
    renderUsers();
    await screen.findByText("viewer@example.com");

    fireEvent.click(screen.getByRole("button", { name: "Create user" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Full name"), {
      target: { value: "New User" },
    });
    fireEvent.change(within(dialog).getByLabelText("Email address"), {
      target: { value: "new@example.com" },
    });
    fireEvent.change(within(dialog).getByLabelText("User role"), { target: { value: "Admin" } });
    fireEvent.change(within(dialog).getByLabelText("Language"), { target: { value: "French" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create user" }));

    const passwordInput = await screen.findByRole("textbox", { name: "Temporary password" });
    expect((passwordInput as HTMLInputElement).value).toBe("Tmp-123456");
    expect(toastMessages("success")).toContain("User created");

    const call = callsTo(fetchMock, "/api/users").find(
      ([, init]) => ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === "POST",
    );
    expect(bodyOf(call)).toEqual({
      email: "new@example.com",
      name: "New User",
      role: "admin",
      language: "fr",
    });

    closeTempDialog();
    await waitFor(() =>
      expect(screen.queryByRole("textbox", { name: "Temporary password" })).not.toBeInTheDocument(),
    );
  });

  it("edits a user with PUT and keeps the email read-only", async () => {
    const fetchMock = installFetch();
    renderUsers();
    await screen.findByText("viewer@example.com");

    await openMenu("Viewer");
    fireEvent.click(await screen.findByRole("menuitem", { name: "Edit user" }));
    const dialog = await screen.findByRole("dialog");
    const emailInput = within(dialog).getByLabelText("Email address") as HTMLInputElement;
    expect(emailInput.value).toBe("viewer@example.com");
    expect(emailInput.readOnly).toBe(true);

    fireEvent.change(within(dialog).getByLabelText("Full name"), {
      target: { value: "Renamed Viewer" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(callsTo(fetchMock, "/api/users/2")).toHaveLength(1));
    const call = callsTo(fetchMock, "/api/users/2")[0];
    expect((call?.[1] as RequestInit).method).toBe("PUT");
    expect((call?.[1] as RequestInit).headers).toBeInstanceOf(Headers);
    expect(((call?.[1] as RequestInit).headers as Headers).get("X-CSRF-Token")).toBe(
      "csrf-test-token",
    );
    expect(bodyOf(call)).toEqual({
      name: "Renamed Viewer",
      role: "viewer",
      language: "fr",
      active: true,
    });
    expect(toastMessages("success")).toContain("User updated");
  });

  it("resets a password, shows the temporary password once and revokes sessions", async () => {
    const fetchMock = installFetch();
    renderUsers();
    await screen.findByText("viewer@example.com");

    await openMenu("Viewer");
    fireEvent.click(await screen.findByRole("menuitem", { name: "Reset password" }));
    const passwordInput = await screen.findByRole("textbox", { name: "Temporary password" });
    expect((passwordInput as HTMLInputElement).value).toBe("Reset-123456");
    expect(callsTo(fetchMock, "/api/users/2/reset-password")).toHaveLength(1);
    expect(toastMessages("success")).toContain("Password reset");
    closeTempDialog();

    await openMenu("Viewer");
    fireEvent.click(await screen.findByRole("menuitem", { name: "Revoke sessions" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));

    await waitFor(() => expect(callsTo(fetchMock, "/api/users/2/revoke-sessions")).toHaveLength(1));
    expect(toastMessages("success")).toContain("Sessions revoked");
  });

  it("disables a user with PUT active false", async () => {
    const fetchMock = installFetch();
    renderUsers();
    await screen.findByText("viewer@example.com");

    await openMenu("Viewer");
    fireEvent.click(await screen.findByRole("menuitem", { name: "Disable user" }));

    await waitFor(() => expect(callsTo(fetchMock, "/api/users/2")).toHaveLength(1));
    expect(bodyOf(callsTo(fetchMock, "/api/users/2")[0])).toEqual({
      name: "Viewer",
      role: "viewer",
      language: "fr",
      active: false,
    });
    expect(toastMessages("success")).toContain("User disabled");
  });

  it("deletes a user after confirmation", async () => {
    const fetchMock = installFetch();
    renderUsers();
    await screen.findByText("viewer@example.com");

    await openMenu("Viewer");
    fireEvent.click(await screen.findByRole("menuitem", { name: "Delete user" }));
    expect(await screen.findByText("Delete user?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await waitFor(() => expect(callsTo(fetchMock, "/api/users/2")).toHaveLength(1));
    const call = callsTo(fetchMock, "/api/users/2")[0];
    expect((call?.[1] as RequestInit).method).toBe("DELETE");
    expect(toastMessages("success")).toContain("User deleted");
  });

  it("surfaces a duplicate email conflict from the API", async () => {
    installFetch({
      createError: {
        status: 409,
        body: { error: { code: "web.conflict", message: "conflict", params: {} } },
      },
    });
    renderUsers();
    await screen.findByText("viewer@example.com");

    fireEvent.click(screen.getByRole("button", { name: "Create user" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Full name"), {
      target: { value: "New User" },
    });
    fireEvent.change(within(dialog).getByLabelText("Email address"), {
      target: { value: "admin@example.com" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create user" }));

    await waitFor(() =>
      expect(toastMessages("error")).toContain("A user with this email already exists."),
    );
    expect(screen.queryByRole("textbox", { name: "Temporary password" })).not.toBeInTheDocument();
  });

  it("shows the 403 guard to a viewer without loading users", async () => {
    const fetchMock = installFetch({ me: viewerMe });
    renderUsers();

    expect(await screen.findByText("Administrator privileges required")).toBeInTheDocument();
    expect(screen.getByText("403 · FORBIDDEN")).toBeInTheDocument();
    expect(screen.queryByLabelText("Search users")).not.toBeInTheDocument();
    expect(callsTo(fetchMock, "/api/users")).toHaveLength(0);
  });
});
