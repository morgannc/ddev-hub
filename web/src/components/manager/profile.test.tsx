import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { toast as sonner } from "sonner";
import { Profile } from "./settings";
import { ManagerProvider, useManager } from "./store";
import { setCurrentLanguage } from "@/lib/i18n";
import type { MeResponse } from "@/lib/api";

vi.mock("sonner", () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));

const adminMe: MeResponse = {
  user: {
    id: 1,
    email: "morgan@example.com",
    name: "Morgan Admin",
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

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

type FetchPayload = {
  me?: MeResponse;
  profileError?: { status: number; body: unknown };
  passwordError?: { status: number; body: unknown };
  passwordGate?: Promise<void>;
};

function installFetch(payload: FetchPayload = {}) {
  const me = payload.me ?? adminMe;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
    if (url.endsWith("/api/profile") && method === "PUT") {
      if (payload.profileError) {
        return jsonResponse(payload.profileError.body, payload.profileError.status);
      }
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        name: string;
        language: string;
      };
      return jsonResponse({
        user: { ...me.user, name: body.name, language: body.language },
        permissions: me.permissions,
      });
    }
    if (url.endsWith("/api/profile/password") && method === "POST") {
      if (payload.passwordGate) await payload.passwordGate;
      if (payload.passwordError) {
        return jsonResponse(payload.passwordError.body, payload.passwordError.status);
      }
      return jsonResponse({ status: "ok" });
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

function Ready({ children }: { children: ReactNode }) {
  const { authLoading } = useManager();
  if (authLoading) return null;
  return <>{children}</>;
}

function renderProfile() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Ready>
          <Profile />
        </Ready>
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

function callsTo(fetchMock: ReturnType<typeof vi.fn>, suffix: string, method?: string) {
  return fetchMock.mock.calls.filter(
    ([url, init]) =>
      String(url).endsWith(suffix) &&
      (!method || ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase() === method),
  );
}

function toastMessages(level: "success" | "error" | "info") {
  return vi.mocked(sonner[level]).mock.calls.map(([message]) => message);
}

function submitPassword() {
  fireEvent.click(screen.getByRole("button", { name: "Change password" }));
}

beforeEach(() => {
  setCurrentLanguage("EN");
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.cookie = "hub_csrf=csrf-test-token; path=/";
  vi.clearAllMocks();
  vi.stubGlobal("EventSource", NoopEventSource);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("profile screen", () => {
  it("renders the signed-in name, email and avatar initials from the store", async () => {
    installFetch();
    renderProfile();

    expect(await screen.findByRole("heading", { name: "Morgan Admin" })).toBeInTheDocument();
    expect(screen.getByText("morgan@example.com")).toBeInTheDocument();
    expect(screen.getByText("MA")).toBeInTheDocument();
    expect(screen.getByText("Admin")).toBeInTheDocument();
    expect(screen.getByLabelText("Email address")).toHaveValue("morgan@example.com");
    expect(screen.getByLabelText("Email address")).toHaveAttribute("readonly");
    expect(screen.queryByText("—")).not.toBeInTheDocument();
  });

  it("saves the profile with a lowercase language and keeps the local theme", async () => {
    const fetchMock = installFetch();
    renderProfile();
    await screen.findByRole("heading", { name: "Morgan Admin" });

    fireEvent.change(screen.getByLabelText("Theme preference"), { target: { value: "light" } });
    expect(document.documentElement).toHaveClass("light");

    fireEvent.change(screen.getByLabelText("Full name"), {
      target: { value: "  Morgan Collet  " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));

    await waitFor(() => expect(callsTo(fetchMock, "/api/profile", "PUT")).toHaveLength(1));
    const put = callsTo(fetchMock, "/api/profile", "PUT")[0];
    expect(JSON.parse(String((put?.[1] as RequestInit).body))).toEqual({
      name: "Morgan Collet",
      language: "en",
    });
    await waitFor(() => expect(toastMessages("success")).toContain("Profile saved"));
    expect(document.documentElement).toHaveClass("light");
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("theme"))).toBe(false);
  });

  it("persists a language change with a single PUT and no duplicate save", async () => {
    const fetchMock = installFetch();
    renderProfile();
    await screen.findByRole("heading", { name: "Morgan Admin" });

    fireEvent.change(screen.getByLabelText("Language preference"), { target: { value: "FR" } });

    await waitFor(() => expect(callsTo(fetchMock, "/api/profile", "PUT")).toHaveLength(1));
    const put = callsTo(fetchMock, "/api/profile", "PUT")[0];
    expect(JSON.parse(String((put?.[1] as RequestInit).body))).toEqual({
      name: "Morgan Admin",
      language: "fr",
    });
    expect(window.localStorage.getItem("ddev-language")).toBe("FR");
    expect(document.documentElement.lang).toBe("fr");

    fireEvent.click(screen.getByRole("button", { name: "Enregistrer le profil" }));
    await waitFor(() => expect(callsTo(fetchMock, "/api/profile", "PUT")).toHaveLength(2));
    const second = callsTo(fetchMock, "/api/profile", "PUT")[1];
    expect(JSON.parse(String((second?.[1] as RequestInit).body))).toEqual({
      name: "Morgan Admin",
      language: "fr",
    });
  });

  it("rejects a short, mismatched or unchanged password before calling the API", async () => {
    const fetchMock = installFetch();
    renderProfile();
    await screen.findByRole("heading", { name: "Morgan Admin" });

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "current-password-123" },
    });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "short" } });
    fireEvent.change(screen.getByLabelText("Confirm password"), { target: { value: "short" } });
    submitPassword();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Password must be at least 12 characters.",
    );

    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "new-password-1234" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "different-password" },
    });
    submitPassword();
    expect(await screen.findByRole("alert")).toHaveTextContent("Passwords do not match.");

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "same-password-123" },
    });
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "same-password-123" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "same-password-123" },
    });
    submitPassword();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "New password must be different from the current password.",
    );

    expect(callsTo(fetchMock, "/api/profile/password", "POST")).toHaveLength(0);
  });

  it("posts the password with CSRF, shows a toast, and persists no secret", async () => {
    const fetchMock = installFetch();
    renderProfile();
    await screen.findByRole("heading", { name: "Morgan Admin" });

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "current-password-123" },
    });
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "new-password-1234" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "new-password-1234" },
    });
    submitPassword();

    await waitFor(() =>
      expect(callsTo(fetchMock, "/api/profile/password", "POST")).toHaveLength(1),
    );
    const call = callsTo(fetchMock, "/api/profile/password", "POST")[0];
    expect(call?.[0]).toBe("/api/profile/password");
    expect((call?.[1] as RequestInit).credentials).toBe("include");
    expect(new Headers((call?.[1] as RequestInit).headers).get("X-CSRF-Token")).toBe(
      "csrf-test-token",
    );
    expect(JSON.parse(String((call?.[1] as RequestInit).body))).toEqual({
      current_password: "current-password-123",
      new_password: "new-password-1234",
    });

    await waitFor(() => expect(toastMessages("success")).toContain("Password changed"));
    expect(screen.getByLabelText("Current password")).toHaveValue("");
    expect(screen.getByLabelText("New password")).toHaveValue("");
    expect(screen.getByLabelText("Confirm password")).toHaveValue("");
    expect(JSON.stringify(window.localStorage)).not.toContain("new-password-1234");
    expect(JSON.stringify(window.sessionStorage)).not.toContain("new-password-1234");
    expect(window.location.href).not.toContain("new-password-1234");
  });

  it("shows the server error for a wrong current password", async () => {
    installFetch({
      passwordError: {
        status: 422,
        body: {
          error: {
            code: "web.validation_error",
            message: "current password is incorrect",
            params: { field: "current_password" },
          },
        },
      },
    });
    renderProfile();
    await screen.findByRole("heading", { name: "Morgan Admin" });

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "wrong-password" },
    });
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "new-password-1234" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "new-password-1234" },
    });
    submitPassword();

    expect(await screen.findByRole("alert")).toHaveTextContent("Current password is incorrect.");
    expect(toastMessages("success")).not.toContain("Password changed");
  });

  it("shows a generic password error, keeps the button disabled while loading and reports save failures", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const fetchMock = installFetch({
      passwordGate: gate,
      passwordError: {
        status: 500,
        body: {
          error: {
            code: "web.internal_error",
            message: "internal",
            params: {},
          },
        },
      },
    });
    renderProfile();
    await screen.findByRole("heading", { name: "Morgan Admin" });

    fireEvent.change(screen.getByLabelText("Full name"), { target: { value: "Morgan Collet" } });
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() => expect(callsTo(fetchMock, "/api/profile", "PUT")).toHaveLength(1));
    await waitFor(() => expect(toastMessages("success")).toContain("Profile saved"));

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "current-password-123" },
    });
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "new-password-1234" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "new-password-1234" },
    });
    submitPassword();

    const button = screen.getByRole("button", { name: /updating password/i });
    expect(button).toBeDisabled();
    release();

    expect(await screen.findByRole("alert")).toHaveTextContent("Password change failed.");
    await waitFor(() => expect(button).not.toBeDisabled());
  });

  it("reports profile save failures with an error toast", async () => {
    installFetch({
      profileError: {
        status: 422,
        body: {
          error: {
            code: "web.validation_error",
            message: "invalid",
            params: {},
          },
        },
      },
    });
    renderProfile();
    await screen.findByRole("heading", { name: "Morgan Admin" });

    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));

    await waitFor(() => expect(toastMessages("error")).toContain("Unable to save profile"));
  });
});
