import { expect, test } from "@playwright/test";

test("login page is served by the real stack", async ({ page }) => {
  const response = await page.goto("/login");

  expect(response?.status()).toBe(200);
  await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
  await expect(page).toHaveTitle(/DDEV Hub/);
});
