import { expect, test } from "@playwright/test";
import { SitePage, THEMES } from "./site-page";

const ROUTES = [
  "",
  "skills/",
  "skills/commit/",
  // GFM task lists (named checkboxes) and wide Markdown tables (scroll regions).
  "skills/test-ui/",
  "skills/lintro-verify/",
  "docs/parity/",
  "parity/",
  "security/",
  "docs/",
  "docs/glossary/",
  "docs/adr/",
  "docs/artifacts/",
  "search/?q=commit",
  "404.html",
];

for (const theme of THEMES) {
  for (const route of ROUTES) {
    test(`${theme.id}: /${route} has no WCAG AA violations`, async ({ page }) => {
      const site = new SitePage(page);
      await site.useScheme(theme.scheme);
      await site.open(route);
      await expect(site.root).not.toHaveAttribute("data-theme", /./);
      await site.assertAccessible();
    });
  }
}

test("the theme toggle overrides the system scheme and persists", async ({ page }) => {
  const site = new SitePage(page);
  await site.useScheme("light");
  await site.open();
  await expect(site.themeToggle).toHaveAttribute("aria-pressed", "false");
  await site.themeToggle.click();
  await expect(site.root).toHaveAttribute("data-theme", "catppuccin-mocha");
  await expect(site.themeToggle).toHaveAttribute("aria-pressed", "true");
  await site.assertAccessible();
  await site.open("docs/");
  await expect(site.root).toHaveAttribute("data-theme", "catppuccin-mocha");
});

test("install tabs follow the WAI-ARIA keyboard pattern", async ({ page }) => {
  const site = new SitePage(page);
  await site.open();
  const tabs = page.getByRole("tablist", { name: "Install for" });
  const first = tabs.getByRole("tab").first();
  await first.focus();
  await page.keyboard.press("ArrowRight");
  const second = tabs.getByRole("tab").nth(1);
  await expect(second).toBeFocused();
  await expect(second).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("tabpanel")).toHaveCount(1);
  await page.keyboard.press("End");
  await expect(tabs.getByRole("tab").last()).toHaveAttribute("aria-selected", "true");
});

test("the skills filter narrows cards and announces the count", async ({ page }) => {
  const site = new SitePage(page);
  await site.open("skills/");
  const status = page.getByRole("status");
  const total = Number(await status.getAttribute("data-skill-count"));
  await page.getByRole("searchbox", { name: "Filter skills" }).fill("rebase");
  await expect(status).toHaveText(`Showing 1 of ${total} skills.`);
  await expect(page.getByRole("link", { name: "rebase", exact: true })).toBeVisible();
  await page.getByRole("combobox", { name: "Package" }).selectOption("review");
  await expect(status).toHaveText("No skills match. Clear the filter to see all skills.");
  await site.assertAccessible();
});

test("doc pages offer the Markdown mirror", async ({ page, request }) => {
  const site = new SitePage(page);
  await site.open("docs/glossary/");
  const view = page.getByRole("link", { name: "View .md" });
  const href = await view.getAttribute("href");
  expect(href).toMatch(/docs\/glossary\.md$/);
  const alternate = page.locator('link[rel="alternate"][type="text/markdown"]');
  await expect(alternate).toHaveAttribute("href", href ?? "");
  const response = await request.get(href ?? "");
  expect(response.ok()).toBe(true);
  expect(await response.text()).toMatch(/^# Engine glossary/);
  await expect(page.getByRole("button", { name: "Copy for AI" })).toBeVisible();
});
