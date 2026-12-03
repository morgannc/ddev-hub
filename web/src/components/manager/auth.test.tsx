import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { Login, PasswordChange } from "./auth";
import { ManagerProvider, useManager } from "./store";
import { setCurrentLanguage } from "@/lib/i18n";
import type { MeResponse } from "@/lib/api";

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

const anonymousMe: MeResponse = {
  user: null,
  role: null,
  permissions: [],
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

function installFetch(
  handler: (url: string, init: RequestInit | undefined) => Response | Promise<Response>,
) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
    handler(String(input), init),
  );
  vi.stubGlobal("fetch", mock);
  return mock;
}

function Ready({ children }: { children: ReactNode }) {
  const { authLoading } = useManager();
  if (authLoading) return null;
  return <>{children}</>;
}

function renderWithProvider(children: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Ready>{children}</Ready>
      </ManagerProvider>
    </QueryClientProvider>,
  );
  return client;
}

function fillLogin(email: string, password: string) {
  fireEvent.change(screen.getByLabelText("Email address"), { target: { value: email } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
}

function submit() {
  fireEvent.click(screen.getByRole("button", { name: /sign in|update password/i }));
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

describe("login", () => {
  it("renders the form and posts credentials to the login endpoint", async () => {
    const fetchMock = installFetch((url) => {
      if (url.endsWith("/api/auth/me")) return jsonResponse(adminMe);
      if (url.endsWith("/api/auth/login")) return jsonResponse(adminMe);
      return jsonResponse({}, 404);
    });
    renderWithProvider(<Login />);
    await screen.findByRole("heading", { name: "Welcome back" });

    expect(screen.getByLabelText("Email address")).toBeInTheDocument();
    expect(screen.getByLabelText("Password")).toBeInTheDocument();

    fillLogin("admin@example.com", "correct horse battery");
    submit();

    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/api/auth/login"))).toBe(
        true,
      );
    });
    const call = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/api/auth/login"));
    expect(call).toBeDefined();
    const [url, init] = call!;
    expect(String(url)).toBe("/api/auth/login");
    expect(init?.method).toBe("POST");
    expect(init?.credentials).toBe("include");
    expect(init?.body).toBe(
      JSON.stringify({ email: "admin@example.com", password: "correct horse battery" }),
    );
    expect(new Headers(init?.headers).get("Content-Type")).toBe("application/json");
  });

  it("shows the invalid credentials error on 401", async () => {
    installFetch((url) => {
      if (url.endsWith("/api/auth/me")) return jsonResponse(adminMe);
      if (url.endsWith("/api/auth/login")) {
        return jsonResponse(
          {
            error: {
              code: "web.invalid_credentials",
              message: "invalid credentials",
              params: {},
            },
          },
          401,
        );
      }
      return jsonResponse(anonymousMe);
    });
    renderWithProvider(<Login />);
    await screen.findByRole("heading", { name: "Welcome back" });

    fillLogin("admin@example.com", "wrong password");
    submit();

    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
  });

  it("shows the rate limit error on 429", async () => {
    installFetch((url) => {
      if (url.endsWith("/api/auth/me")) return jsonResponse(adminMe);
      if (url.endsWith("/api/auth/login")) {
        return jsonResponse(
          { error: { code: "web.rate_limited", message: "too many", params: {} } },
          429,
        );
      }
      return jsonResponse(anonymousMe);
    });
    renderWithProvider(<Login />);
    await screen.findByRole("heading", { name: "Welcome back" });

    fillLogin("admin@example.com", "wrong password");
    submit();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Too many attempts. Try again later.",
    );
  });

  it("shows the first-admin command when no administrator exists", async () => {
    installFetch(() => jsonResponse({ ...anonymousMe, has_admin: false }));
    renderWithProvider(<Login />);
    await screen.findByRole("heading", { name: "Welcome back" });

    expect(
      await screen.findByText("No administrator exists yet. Create one with"),
    ).toBeInTheDocument();
    expect(screen.getByText("ddev hub-adduser you@example.com --admin")).toBeInTheDocument();
  });
});

describe("password change", () => {
  it("rejects a short new password before calling the API", async () => {
    const fetchMock = installFetch((url) => {
      if (url.endsWith("/api/auth/me")) return jsonResponse(adminMe);
      return jsonResponse({ status: "ok" });
    });
    renderWithProvider(<PasswordChange />);
    await screen.findByRole("heading", { name: "Change your password" });

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "temporary-password" },
    });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "short" } });
    fireEvent.change(screen.getByLabelText("Confirm password"), { target: { value: "short" } });
    submit();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Password must be at least 12 characters.",
    );
    expect(
      fetchMock.mock.calls.some(([url]) => String(url).endsWith("/api/profile/password")),
    ).toBe(false);
  });

  it("rejects a confirmation that does not match", async () => {
    const fetchMock = installFetch((url) => {
      if (url.endsWith("/api/auth/me")) return jsonResponse(adminMe);
      return jsonResponse({ status: "ok" });
    });
    renderWithProvider(<PasswordChange />);
    await screen.findByRole("heading", { name: "Change your password" });

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "temporary-password" },
    });
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "new-password-123" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "different-password-123" },
    });
    submit();

    expect(await screen.findByRole("alert")).toHaveTextContent("Passwords do not match.");
    expect(
      fetchMock.mock.calls.some(([url]) => String(url).endsWith("/api/profile/password")),
    ).toBe(false);
  });

  it("posts the new password with CSRF and refreshes the current user", async () => {
    document.cookie = "hub_csrf=csrf-test-token; path=/";
    let meCalls = 0;
    const fetchMock = installFetch((url) => {
      if (url.endsWith("/api/auth/me")) {
        meCalls += 1;
        return jsonResponse(adminMe);
      }
      if (url.endsWith("/api/profile/password")) return jsonResponse({ status: "ok" });
      return jsonResponse({}, 404);
    });
    renderWithProvider(<PasswordChange />);
    await screen.findByRole("heading", { name: "Change your password" });

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "temporary-password" },
    });
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "new-password-123" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "new-password-123" },
    });
    submit();

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([url]) => String(url).endsWith("/api/profile/password")),
      ).toBe(true);
    });
    const call = fetchMock.mock.calls.find(([url]) =>
      String(url).endsWith("/api/profile/password"),
    );
    expect(call).toBeDefined();
    const [url, init] = call!;
    expect(String(url)).toBe("/api/profile/password");
    expect(init?.method).toBe("POST");
    expect(init?.credentials).toBe("include");
    expect(init?.body).toBe(
      JSON.stringify({
        current_password: "temporary-password",
        new_password: "new-password-123",
      }),
    );
    expect(new Headers(init?.headers).get("X-CSRF-Token")).toBe("csrf-test-token");
    await waitFor(() => expect(meCalls).toBeGreaterThanOrEqual(2));

    expect(JSON.stringify(window.localStorage)).not.toContain("new-password-123");
    expect(window.location.href).not.toContain("new-password-123");
  });

  it("shows the wrong current password error", async () => {
    document.cookie = "hub_csrf=csrf-test-token; path=/";
    installFetch((url) => {
      if (url.endsWith("/api/auth/me")) return jsonResponse(adminMe);
      if (url.endsWith("/api/profile/password")) {
        return jsonResponse(
          {
            error: {
              code: "web.validation_error",
              message: "current password is incorrect",
              params: { field: "current_password" },
            },
          },
          422,
        );
      }
      return jsonResponse({}, 404);
    });
    renderWithProvider(<PasswordChange />);
    await screen.findByRole("heading", { name: "Change your password" });

    fireEvent.change(screen.getByLabelText("Current password"), {
      target: { value: "wrong-password" },
    });
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "new-password-123" },
    });
    fireEvent.change(screen.getByLabelText("Confirm password"), {
      target: { value: "new-password-123" },
    });
    submit();

    expect(await screen.findByRole("alert")).toHaveTextContent("Current password is incorrect.");
  });
});
