import process from "node:process";

import { expect, request as playwrightRequest, test, type Page } from "@playwright/test";

const adminEmail = process.env.HUB_E2E_ADMIN_EMAIL ?? "";
const adminPassword = process.env.HUB_E2E_ADMIN_PASSWORD ?? "";
const baseURL = process.env.HUB_E2E_BASE_URL ?? "https://ddev-hub.ddev.site";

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
type UserJson = { id: number; email: string; role: string };
type UserCreated = UserJson & { temporary_password: string };

const adminScreens = ["/admin/users", "/admin/roles", "/admin/audit", "/admin/settings"];

let viewerEmail = "";

function absolute(page: Page, path: string): string {
  return new URL(path, page.url()).toString();
}

async function csrfToken(page: Page): Promise<string> {
  const token = await page.evaluate(() => {
    const prefix = "hub_csrf=";
    const entry = document.cookie
      .split(";")
      .map((part) => part.trim())
      .find((part) => part.startsWith(prefix));
    return entry ? decodeURIComponent(entry.slice(prefix.length)) : "";
  });
  expect(token, "hub_csrf cookie must be readable").not.toBe("");
  return token;
}

async function getJson<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(absolute(page, path));
  expect(response.ok(), `${path} returned HTTP ${response.status()}`).toBeTruthy();
  return (await response.json()) as T;
}

async function expectStatus(page: Page, path: string, status: number): Promise<void> {
  const response = await page.request.get(absolute(page, path));
  expect(response.status(), `${path} should return HTTP ${status}`).toBe(status);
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

async function login(page: Page, email: string, password: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email address").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: "User menu", exact: true }).click();
  const item = page.getByRole("menuitem", { name: "Sign out", exact: true });
  await expect(item).toBeVisible();
  await item.click();
  await expect(page).toHaveURL(/\/login$/);
}

async function purgeViewer(): Promise<boolean> {
  if (!viewerEmail || !adminEmail || !adminPassword) return true;
  const context = await playwrightRequest.newContext({ baseURL, ignoreHTTPSErrors: true });
  try {
    const loginResponse = await context.post("/api/auth/login", {
      data: { email: adminEmail, password: adminPassword },
    });
    if (!loginResponse.ok()) return false;
    const cookies = (await context.storageState()).cookies;
    const token = cookies.find((cookie) => cookie.name === "hub_csrf")?.value ?? "";
    if (!token) return false;
    const listing = await context.get("/api/users");
    if (!listing.ok()) return false;
    const users = (await listing.json()) as UserJson[];
    const target = users.find((user) => user.email === viewerEmail);
    if (!target) return true;
    const deleted = await context.delete(`/api/users/${target.id}`, {
      headers: { "X-CSRF-Token": token },
    });
    return deleted.status() === 204;
  } finally {
    await context.dispose();
  }
}

test("creates a Viewer, enforces the password change and Viewer rights, then cleans up", async ({
  page,
}) => {
  test.setTimeout(300_000);

  viewerEmail = `viewer-e2e-${Date.now()}@example.com`;
  const temporaryEmail = viewerEmail;
  let viewerId: number | null = null;
  let failed = false;
  let failure: unknown;

  try {
    // Admin login and Viewer creation through the API.
    await login(page, adminEmail, adminPassword);
    await expect(page).toHaveURL(/\/$/);
    await ensureEnglish(page);

    const createToken = await csrfToken(page);
    const createdResponse = await page.request.post(absolute(page, "/api/users"), {
      headers: { "X-CSRF-Token": createToken },
      data: {
        email: viewerEmail,
        name: "E2E Viewer",
        role: "viewer",
        language: "en",
      },
    });
    expect(createdResponse.status()).toBe(201);
    const created = (await createdResponse.json()) as UserCreated;
    expect(created.email).toBe(viewerEmail);
    expect(created.role).toBe("viewer");
    viewerId = created.id;
    const temporaryPassword = created.temporary_password;
    expect(temporaryPassword.length).toBeGreaterThanOrEqual(12);

    // The admin signs out, the Viewer signs in and is forced to change the
    // temporary password before anything else.
    await signOut(page);
    await login(page, viewerEmail, temporaryPassword);
    await expect(page).toHaveURL(/\/change-password$/, { timeout: 30_000 });
    await expect(
      page.getByRole("heading", { name: "Change your password", exact: true }),
    ).toBeVisible();

    const newPassword = `Viewer-E2E-${Date.now()}-Pass!`;
    await page.getByLabel("Current password").fill(temporaryPassword);
    await page.getByLabel("New password").fill(newPassword);
    await page.getByLabel("Confirm password").fill(newPassword);
    await Promise.all([
      page.waitForResponse(
        (response) =>
          response.url().includes("/api/profile/password") &&
          response.request().method() === "POST" &&
          response.ok(),
      ),
      page.getByRole("button", { name: "Update password", exact: true }).click(),
    ]);
    await expect(page).toHaveURL(/\/$/, { timeout: 30_000 });
    await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();

    // FR/EN switch works for the Viewer on the dashboard.
    const fr = page.locator(".lang-switch").getByRole("button", { name: "FR", exact: true });
    const en = page.locator(".lang-switch").getByRole("button", { name: "EN", exact: true });
    await fr.click();
    await expect(page.getByRole("heading", { name: "Vue d'ensemble", exact: true })).toBeVisible();
    await en.click();
    await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();

    // Viewer backend rights: users, audit and settings are Admin-only.
    await expectStatus(page, "/api/users", 403);
    await expectStatus(page, "/api/audit", 403);
    await expectStatus(page, "/api/settings", 403);

    // Viewer cannot change project meta nor cancel a job.
    const viewerToken = await csrfToken(page);
    const metaResponse = await page.request.put(absolute(page, "/api/projects/hub-e2e/meta"), {
      headers: { "X-CSRF-Token": viewerToken },
      data: { tags: ["e2e"], owner: "e2e" },
    });
    expect(metaResponse.status()).toBe(403);
    const existingJobs = await getJson<JobsJson>(page, "/api/jobs");
    const existingJob = existingJobs.jobs[0];
    expect(existingJob).toBeDefined();
    if (existingJob) {
      const cancelResponse = await page.request.post(
        absolute(page, `/api/jobs/${encodeURIComponent(existingJob.id)}/cancel`),
        { headers: { "X-CSRF-Token": viewerToken } },
      );
      expect(cancelResponse.status()).toBe(403);
    }

    // Admin screens render the 403 component for a Viewer.
    for (const path of adminScreens) {
      await page.goto(path);
      await expect(
        page.getByRole("heading", { name: "Administrator privileges required", exact: true }),
      ).toBeVisible();
    }

    // FR/EN switch works for the Viewer on the 403 page.
    await page.goto("/admin/settings");
    await expect(
      page.getByRole("heading", { name: "Administrator privileges required" }),
    ).toBeVisible();
    await fr.click();
    await expect(
      page.getByRole("heading", { name: "Privilèges administrateur requis", exact: true }),
    ).toBeVisible();
    await en.click();
    await expect(
      page.getByRole("heading", { name: "Administrator privileges required", exact: true }),
    ).toBeVisible();

    // Viewer may control hub-e2e: the action buttons are enabled and Restart
    // queues a real job while the project stays running.
    await page.goto("/projects/hub-e2e");
    await expect(page.getByRole("heading", { name: "hub-e2e", exact: true })).toBeVisible();
    const badge = page.locator(".page-title .status");
    await expect(badge).toContainText("Running", { timeout: 120_000 });
    const toggle = page.getByRole("button", { name: /^(Start|Stop) hub-e2e$/ });
    await expect(toggle).toBeEnabled();
    const restart = page.getByRole("button", { name: "Restart", exact: true });
    await expect(restart).toBeEnabled();

    const baseline = await getJson<JobsJson>(page, "/api/jobs?project=hub-e2e");
    const previousRestart = baseline.jobs.find((job) => job.type === "restart")?.id ?? "";
    await restart.click();

    let restartJob: JobJson | undefined;
    await expect
      .poll(
        async () => {
          const jobs = await getJson<JobsJson>(page, "/api/jobs?project=hub-e2e");
          restartJob = jobs.jobs.find(
            (job) => job.type === "restart" && job.id !== previousRestart,
          );
          return restartJob?.status ?? "pending";
        },
        { timeout: 120_000, intervals: [500, 1000, 2000] },
      )
      .toBe("success");
    expect(restartJob?.project).toBe("hub-e2e");
    await expect.poll(() => projectStatus(page, "hub-e2e"), { timeout: 120_000 }).toBe("running");

    // Viewer cannot manage tags: Add tag is disabled on the projects screen.
    await page.goto("/projects");
    await expect(page.getByRole("heading", { name: "Projects", exact: true })).toBeVisible();
    await page.getByRole("checkbox", { name: "Select project hub-e2e", exact: true }).check();
    const addTag = page.getByRole("button", { name: "Add tag", exact: true });
    await expect(addTag).toBeVisible();
    await expect(addTag).toBeDisabled();

    // Viewer cannot cancel jobs: no Cancel job control is rendered, and the
    // existing jobs (including the restart above) are visible.
    await page.goto("/jobs");
    await expect(page.getByRole("heading", { name: "Jobs", exact: true })).toBeVisible();
    await expect(page.locator("tbody tr").first()).toBeVisible({ timeout: 30_000 });
    expect(await page.locator("tbody tr").count()).toBeGreaterThan(0);
    await expect(page.getByRole("button", { name: "Cancel job", exact: true })).toHaveCount(0);

    // Cleanup: sign the Viewer out, sign the Admin in and delete the account
    // through the API with the CSRF double-submit.
    await signOut(page);
    await login(page, adminEmail, adminPassword);
    await expect(page).toHaveURL(/\/$/);
    await ensureEnglish(page);
    const deleteToken = await csrfToken(page);
    expect(viewerId).not.toBeNull();
    const deleted = await page.request.delete(absolute(page, `/api/users/${viewerId ?? 0}`), {
      headers: { "X-CSRF-Token": deleteToken },
    });
    expect(deleted.status()).toBe(204);
    const remaining = await getJson<UserJson[]>(page, "/api/users");
    expect(remaining.some((user) => user.email === temporaryEmail)).toBe(false);
    viewerEmail = "";

    // hub-e2e is left running for the following tasks.
    await expect.poll(() => projectStatus(page, "hub-e2e"), { timeout: 120_000 }).toBe("running");
  } catch (error) {
    failed = true;
    failure = error;
  }

  if (viewerEmail && !(await purgeViewer())) {
    if (!failed) {
      failed = true;
      failure = new Error(`failed to delete the test Viewer ${viewerEmail}`);
    }
  }

  if (failed) throw failure;
});
