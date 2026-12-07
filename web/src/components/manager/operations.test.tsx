import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Jobs } from "./operations";
import { ManagerProvider, useManager } from "./store";
import { downloadFile } from "@/lib/api";
import { setCurrentLanguage } from "@/lib/i18n";
import type { MeResponse } from "@/lib/api";

vi.mock("sonner", () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, downloadFile: vi.fn() };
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

const runningJob = {
  id: "job-1",
  type: "restart",
  project: "alpha",
  status: "running",
  user_id: 1,
  created_at: "2026-12-02T08:00:00+00:00",
  started_at: "2026-12-02T08:00:05+00:00",
  finished_at: null,
  exit_code: null,
  log_path: "job-1.log",
  error: null,
};

const completedJob = {
  id: "job-2",
  type: "start",
  project: "beta",
  status: "success",
  user_id: 1,
  created_at: "2026-12-02T07:00:00+00:00",
  started_at: "2026-12-02T07:00:05+00:00",
  finished_at: "2026-12-02T07:00:35+00:00",
  exit_code: 0,
  log_path: "job-2.log",
  error: null,
};

const failedJob = {
  ...runningJob,
  id: "job-3",
  status: "failed",
  finished_at: "2026-12-02T08:01:05+00:00",
  exit_code: 1,
  error: "interrupted",
};

const cancelledJob = {
  ...runningJob,
  id: "job-4",
  type: "stop",
  status: "cancelled",
  project: "gamma",
  finished_at: "2026-12-02T08:02:05+00:00",
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

type FetchPayload = {
  jobs?: unknown[];
  me?: MeResponse;
};

function installFetch(payload: FetchPayload = {}) {
  const jobs = payload.jobs ?? [runningJob, completedJob];
  const me = payload.me ?? adminMe;
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (url.endsWith("/api/auth/me")) return jsonResponse(me);
    if (method === "GET" && url.endsWith("/api/jobs")) return jsonResponse({ jobs });
    if (method === "POST" && /\/api\/jobs\/[^/]+\/cancel$/.test(url)) {
      return jsonResponse({ ...runningJob, status: "cancelled" });
    }
    if (method === "POST" && /\/api\/projects\/[^/]+\/actions$/.test(url)) {
      return jsonResponse({ jobs: [] });
    }
    if (url.endsWith("/api/projects")) return jsonResponse({ projects: [] });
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

type Listener = (event: MessageEvent<string>) => void;

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  readonly options: EventSourceInit | undefined;
  closed = 0;
  onerror: (() => void) | null = null;
  private readonly listeners = new Map<string, Set<Listener>>();

  constructor(url: string, options?: EventSourceInit) {
    this.url = url;
    this.options = options;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: EventListenerOrEventListenerObject): void {
    const set = this.listeners.get(type) ?? new Set<Listener>();
    if (typeof listener === "function") set.add(listener as Listener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: string, listener: EventListenerOrEventListenerObject): void {
    if (typeof listener === "function") this.listeners.get(type)?.delete(listener as Listener);
  }

  emit(type: string, data: string): void {
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ data } as MessageEvent<string>);
    }
  }

  close(): void {
    this.closed += 1;
  }
}

function jobSource() {
  return FakeEventSource.instances.find(
    (source) => source.url.startsWith("/api/jobs/") && source.url.endsWith("/logs"),
  );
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

function renderJobs() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ManagerProvider>
        <Jobs />
        <ConfirmHost />
      </ManagerProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  setCurrentLanguage("EN");
  window.localStorage.clear();
  document.cookie = "hub_csrf=csrf-test-token; path=/";
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.mocked(downloadFile).mockClear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("jobs operations", () => {
  it("renders an empty queue with live status, search and filters", async () => {
    installFetch({ jobs: [] });
    renderJobs();

    expect(await screen.findByText("No results found")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Jobs" })).toBeInTheDocument();
    expect(screen.getByLabelText("Search jobs")).toBeInTheDocument();
    expect(screen.getByText("Offline")).toBeInTheDocument();
    expect(screen.queryByText("Queue connected")).not.toBeInTheDocument();
  });

  it("renders the jobs returned by the API and applies search and status filters", async () => {
    installFetch();
    renderJobs();

    expect(await screen.findByText("Restart")).toBeInTheDocument();
    expect(screen.getByText("Start")).toBeInTheDocument();
    expect(screen.getByText("alpha")).toBeInTheDocument();
    expect(screen.getByText("beta")).toBeInTheDocument();
    expect(screen.getByText("100%")).toBeInTheDocument();
    expect(screen.queryByText("50%")).toBeNull();

    fireEvent.change(screen.getByLabelText("Search jobs"), { target: { value: "beta" } });
    expect(screen.queryByText("Restart")).not.toBeInTheDocument();
    expect(screen.getByText("Start")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Search jobs"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Job status"), { target: { value: "Completed" } });
    expect(screen.queryByText("Restart")).not.toBeInTheDocument();
    expect(screen.getByText("Start")).toBeInTheDocument();
  });

  it("renders cancelled jobs with their own status and no invented percentage", async () => {
    installFetch({ jobs: [cancelledJob] });
    renderJobs();

    expect(await screen.findByText("Stop")).toBeInTheDocument();
    const row = screen.getByText("Stop").closest("tr");
    if (!(row instanceof HTMLElement)) throw new Error("missing cancelled job row");
    expect(within(row).getByText("Cancelled")).toBeInTheDocument();
    expect(within(row).getByText("0%")).toBeInTheDocument();
  });

  it("opens the job log EventSource on expansion and appends real log lines until end", async () => {
    installFetch();
    renderJobs();

    await screen.findByText("Restart");
    fireEvent.click(screen.getByRole("button", { name: "Expand job Restart alpha" }));

    await waitFor(() => expect(jobSource()).toBeDefined());
    const source = jobSource();
    expect(source?.url).toBe("/api/jobs/job-1/logs");
    expect(source?.options).toEqual({ withCredentials: true });

    act(() => source?.emit("log", "2026-12-02 10:00:00 [web] hello from the worker"));
    expect(
      await screen.findByText("2026-12-02 10:00:00 [web] hello from the worker"),
    ).toBeInTheDocument();

    act(() => source?.emit("start", "second line"));
    expect(screen.queryByText("second line")).not.toBeInTheDocument();
    act(() => source?.emit("log", "second line"));
    expect(await screen.findByText("second line")).toBeInTheDocument();

    act(() => source?.emit("end", '{"status":"success","exit_code":0}'));
    expect(source?.closed).toBeGreaterThan(0);
  });

  it("closes the job log stream when the row is collapsed", async () => {
    installFetch();
    renderJobs();

    await screen.findByText("Restart");
    fireEvent.click(screen.getByRole("button", { name: "Expand job Restart alpha" }));
    await waitFor(() => expect(jobSource()).toBeDefined());
    const source = jobSource();

    fireEvent.click(screen.getByRole("button", { name: "Expand job Restart alpha" }));
    await waitFor(() => expect(source?.closed).toBeGreaterThan(0));
  });

  it("lets an admin cancel a running job with CSRF and then invalidates the queue", async () => {
    const fetchMock = installFetch();
    renderJobs();

    await screen.findByText("Restart");
    fireEvent.click(screen.getByRole("button", { name: "Cancel job" }));
    expect(await screen.findByText("Cancel job?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) =>
        String(url).endsWith("/api/jobs/job-1/cancel"),
      );
      expect(call).toBeDefined();
    });
    const call = fetchMock.mock.calls.find(([url]) =>
      String(url).endsWith("/api/jobs/job-1/cancel"),
    );
    const init = call?.[1] as RequestInit;
    expect(init.method).toBe("POST");
    expect((init.headers as Headers).get("X-CSRF-Token")).toBe("csrf-test-token");

    await waitFor(() => {
      const jobsCalls = fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/api/jobs"));
      expect(jobsCalls.length).toBeGreaterThan(1);
    });
  });

  it("does not render the cancel action for a viewer", async () => {
    installFetch({ me: viewerMe });
    renderJobs();

    await screen.findByText("Restart");
    expect(screen.queryByRole("button", { name: "Cancel job" })).not.toBeInTheDocument();
    const row = screen.getByText("Restart").closest("tr");
    if (!(row instanceof HTMLElement)) throw new Error("missing job row");
    expect(within(row).getByRole("button", { name: "Download job logs" })).toBeInTheDocument();
  });

  it("retries a failed job with its own action", async () => {
    const fetchMock = installFetch({ jobs: [failedJob] });
    renderJobs();

    await screen.findByText("Restart");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) =>
        String(url).endsWith("/api/projects/alpha/actions"),
      );
      expect(call).toBeDefined();
    });
    const call = fetchMock.mock.calls.find(([url]) =>
      String(url).endsWith("/api/projects/alpha/actions"),
    );
    const init = call?.[1] as RequestInit;
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ action: "restart" }));
  });

  it("renders translated job actions and aria labels in French", async () => {
    const frMe: MeResponse = {
      ...adminMe,
      user: { ...adminMe.user!, language: "fr" },
      default_language: "fr",
    };
    setCurrentLanguage("FR");
    installFetch({ me: frMe });
    renderJobs();

    expect(await screen.findByText("Redémarrer")).toBeInTheDocument();
    expect(screen.getByText("Démarrer")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Développer la tâche Redémarrer alpha" }),
    ).toBeInTheDocument();
  });

  it("downloads the persisted job log file from the API", async () => {
    installFetch();
    renderJobs();

    await screen.findByText("Restart");
    const row = screen.getByText("Restart").closest("tr");
    if (!(row instanceof HTMLElement)) throw new Error("missing job row");
    fireEvent.click(within(row).getByRole("button", { name: "Download job logs" }));
    expect(downloadFile).toHaveBeenCalledWith("/api/jobs/job-1/logs.txt", "job-1.log");
  });
});
