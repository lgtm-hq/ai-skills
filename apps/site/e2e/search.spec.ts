import { expect, test } from "@playwright/test";
import { SitePage } from "./site-page";

test("header search finds a skill through the Pagefind index", async ({ page }) => {
  const site = new SitePage(page);
  await site.open("docs/");
  await site.headerSearch.fill("rebase");
  await site.headerSearch.press("Enter");
  await expect(page).toHaveURL(/\/search\/\?q=rebase$/);
  const results = page.getByRole("list", { name: "Search results" });
  await expect(results.getByRole("link").first()).toBeVisible();
  await expect(page.getByRole("status")).toContainText("for “rebase”");
  await expect(results.getByRole("link", { name: /rebase/i }).first()).toBeVisible();
});

test("an empty search asks for a word", async ({ page }) => {
  const site = new SitePage(page);
  await site.open("search/");
  await expect(page.getByRole("status")).toHaveText("Enter a word to search.");
  await site.assertAccessible();
});
