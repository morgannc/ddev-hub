import process from "node:process";

import { expect, test, type Page } from "@playwright/test";

const adminEmail = process.env.HUB_E2E_ADMIN_EMAIL ?? "";
const adminPassword = process.env.HUB_E2E_ADMIN_PASSWORD ?? "";

test.skip(
  !adminEmail || !adminPassword,
  "HUB_E2E_ADMIN_EMAIL and HUB_E2E_ADMIN_PASSWORD must be set (run ddev hub-e2e)",
);

type ProjectJson = { name: string; status: string };
type JobJson = {
  id: string;
  type: string;
  project: string;
  status: string;
  error: string | null;
};
type JobsJson = { jobs: JobJson[] };

type Screen = { path: string; english: string; french: string; tab?: boolean };

const screens: Screen[] = [
  { path: "/", english: "Overview", french: "Vue d'ensemble" },
  { path: "/projects", english: "Projects", french: "Projets" },
  { path: "/projects/hub-e2e", english: "Overview", french: "Vue d'ensemble", tab: true },
  { path: "/jobs", english: "Jobs", french: "Tâches" },
  { path: "/admin/users", english: "Users", french: "Utilisateurs" },
  { path: "/admin/roles", english: "Roles & permissions", french: "Rôles et permissions" },
  { path: "/admin/audit", english: "Audit log", french: "Journal d'audit" },
  { path: "/admin/settings", english: "Settings", french: "Paramètres" },
  { path: "/profile", english: "My profile", french: "Mon profil" },
];

function absolute(page: Page, path: string): string {
  return new URL(path, page.url()).toString();
}

async function getJson<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(absolute(page, path));
  expect(response.ok(), `${path} returned HTTP ${response.status()}`).toBeTruthy();
  return (await response.json()) as T;
}

async function projectStatus(page: Page, name: string): Promise<string> {
  const project = await getJson<ProjectJson>(page, `/api/projects/${encodeURIComponent(name)}`);
  return project.status;
}

async function ensureEnglish(page: Page): Promise<void> {
  const en = page.locator(".lang-switch").getByRole("button", { name: "EN", exact: true });
  await expect(en).toBeVisible();
  await page.waitForTimeout(300);
  if ((await en.getAttribute("aria-pressed")) !== "true") {
    await en.click();
  }
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
}

async function login(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email address").fill(adminEmail);
  await page.getByLabel("Password").fill(adminPassword);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
  await ensureEnglish(page);
}

async function saveSettings(page: Page): Promise<void> {
  await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes("/api/settings") &&
        response.request().method() === "PUT" &&
        response.ok(),
    ),
    page.getByRole("button", { name: "Save changes", exact: true }).click(),
  ]);
}

test.beforeEach(async ({ page }) => {
  test.setTimeout(360_000);
  await login(page);
});

test("admin dashboard is live and detects hub-e2e", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();
  await expect(page.locator(".topbar .live")).toContainText("Live");

  await page.goto("/projects");
  await expect(page.getByRole("heading", { name: "Projects", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "hub-e2e", exact: true })).toBeVisible();

  const project = await getJson<ProjectJson>(page, "/api/projects/hub-e2e");
  expect(project.name).toBe("hub-e2e");
  expect(["running", "starting", "stopped", "degraded"]).toContain(project.status);
});

test("controls hub-e2e with job logs, web logs and audit entries", async ({ page }) => {
  await page.goto("/projects");
  await page.getByRole("link", { name: "hub-e2e", exact: true }).click();
  await expect(page).toHaveURL(/\/projects\/hub-e2e$/);
  await expect(page.getByRole("heading", { name: "hub-e2e", exact: true })).toBeVisible();

  const badge = page.locator(".page-title .status");
  await expect(badge).toContainText("Running", { timeout: 90_000 });

  await page.getByRole("button", { name: "Stop hub-e2e", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(badge).toContainText("Stopped", { timeout: 90_000 });
  await expect.poll(() => projectStatus(page, "hub-e2e"), { timeout: 90_000 }).toBe("stopped");

  await page.getByRole("button", { name: "Start hub-e2e", exact: true }).click();
  await expect(badge).toContainText("Running", { timeout: 120_000 });
  await expect.poll(() => projectStatus(page, "hub-e2e"), { timeout: 120_000 }).toBe("running");

  const baseline = await getJson<JobsJson>(page, "/api/jobs?project=hub-e2e");
  const previousRestart = baseline.jobs.find((job) => job.type === "restart")?.id ?? "";

  await page.getByRole("button", { name: "Restart", exact: true }).click();

  let restartJob: JobJson | undefined;
  await expect
    .poll(
      async () => {
        const jobs = await getJson<JobsJson>(page, "/api/jobs?project=hub-e2e");
        restartJob = jobs.jobs.find((job) => job.type === "restart");
        return restartJob && restartJob.id !== previousRestart ? restartJob.status : "pending";
      },
      { timeout: 120_000, intervals: [500, 1000, 2000] },
    )
    .toBe("success");

  if (!restartJob) throw new Error("restart job was not created");
  const restartJobId = restartJob.id;

  await expect(badge).toContainText("Running", { timeout: 120_000 });
  await expect.poll(() => projectStatus(page, "hub-e2e"), { timeout: 120_000 }).toBe("running");

  await page.goto("/jobs");
  await expect(page.getByRole("heading", { name: "Jobs", exact: true })).toBeVisible();
  const jobRow = page
    .locator("tbody tr")
    .filter({ hasText: restartJobId.slice(0, 16) })
    .first();
  await expect(jobRow).toBeVisible({ timeout: 30_000 });
  await expect(jobRow).toContainText("Completed");
  await jobRow.getByRole("button", { name: "Expand job Restart hub-e2e", exact: true }).click();
  const inlineLog = page.locator(".inline-job-log");
  await expect(inlineLog).toContainText(/\S/, { timeout: 30_000 });

  await page.goto("/projects/hub-e2e?tab=Logs");
  await expect(page.getByRole("button", { name: "Logs", exact: true })).toBeVisible();
  const siteResponse = await page.request.get("https://hub-e2e.ddev.site");
  expect(siteResponse.ok()).toBeTruthy();
  const terminal = page.getByRole("log", { name: "Project logs", exact: true });
  await expect(terminal.locator(".log-info").first()).toBeVisible({ timeout: 30_000 });
  await page.locator(".tabs-bar").getByRole("button", { name: "Overview", exact: true }).click();
  await expect(
    page.locator(".tabs-bar").getByRole("button", { name: "Overview", exact: true }),
  ).toHaveClass(/active/);

  await page.goto("/admin/audit");
  await expect(page.getByRole("heading", { name: "Audit log", exact: true })).toBeVisible();
  const auditTable = page.locator("table");
  await expect(auditTable.getByText("Job created", { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  });
  await expect(auditTable.getByText("Login", { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  });
});

test("excludes then reintegrates hub-e2e through settings", async ({ page }) => {
  await page.goto("/admin/settings");
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
  await expect(page.getByPlaceholder("Project name", { exact: true })).toBeVisible();

  const remove = page.getByRole("button", { name: "Remove exclusion hub-e2e", exact: true });
  if ((await remove.count()) > 0) {
    await remove.click();
    await saveSettings(page);
  }

  await page.getByPlaceholder("Project name", { exact: true }).fill("hub-e2e");
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await expect(remove).toBeVisible();
  await saveSettings(page);

  await page.goto("/projects");
  await expect(page.getByRole("heading", { name: "Projects", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "hub-e2e", exact: true })).toHaveCount(0, {
    timeout: 30_000,
  });

  await page.goto("/admin/settings");
  await expect(remove).toBeVisible();
  await remove.click();
  await saveSettings(page);

  await page.goto("/projects");
  await expect(page.getByRole("link", { name: "hub-e2e", exact: true })).toBeVisible({
    timeout: 30_000,
  });
});

test("switches every screen between FR and EN", async ({ page }) => {
  const fr = page.locator(".lang-switch").getByRole("button", { name: "FR", exact: true });
  const en = page.locator(".lang-switch").getByRole("button", { name: "EN", exact: true });

  for (const screen of screens) {
    await page.goto(screen.path);
    const title = (name: string) =>
      screen.tab
        ? page.locator(".tabs-bar").getByRole("button", { name, exact: true })
        : page.getByRole("heading", { name, exact: true });

    await expect(title(screen.english)).toBeVisible();
    await fr.click();
    await expect(title(screen.french)).toBeVisible();
    await en.click();
    await expect(title(screen.english)).toBeVisible();
  }

  await page.goto("/");
  await expect(en).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
});

test("refuses an action on a project outside the allowlist", async ({ page }) => {
  const audit = await getJson<ProjectJson>(page, "/api/projects/audit");
  expect(audit.name).toBe("audit");

  const created = await page.evaluate(async () => {
    const prefix = "hub_csrf=";
    const entry = document.cookie
      .split(";")
      .map((part) => part.trim())
      .find((part) => part.startsWith(prefix));
    const token = entry ? decodeURIComponent(entry.slice(prefix.length)) : "";
    const response = await fetch("/api/projects/audit/actions", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
      body: JSON.stringify({ action: "start" }),
    });
    return { status: response.status, body: await response.text() };
  });

  expect(created.status).toBe(201);
  const job = JSON.parse(created.body) as JobJson;
  expect(job.project).toBe("audit");

  let jobError: string | null = null;
  await expect
    .poll(
      async () => {
        const current = await getJson<JobJson>(page, `/api/jobs/${encodeURIComponent(job.id)}`);
        jobError = current.error;
        return current.status;
      },
      { timeout: 60_000, intervals: [500, 1000, 2000] },
    )
    .toBe("failed");

  expect((jobError ?? "").toLowerCase()).toContain("forbidden");
});

test("leaves hub-e2e running", async ({ page }) => {
  await page.goto("/projects/hub-e2e");
  const badge = page.locator(".page-title .status");
  await expect(badge).toBeVisible();

  if ((await badge.textContent())?.trim() === "Stopped") {
    await page.getByRole("button", { name: "Start hub-e2e", exact: true }).click();
  }

  await expect(badge).toContainText("Running", { timeout: 120_000 });
  await expect.poll(() => projectStatus(page, "hub-e2e"), { timeout: 120_000 }).toBe("running");
});
