import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page } from "@playwright/test";

export const THEMES = [
  { id: "github-light", scheme: "light" },
  { id: "catppuccin-mocha", scheme: "dark" },
] as const;

/** Shared controls and assertions for the built site. */
export class SitePage {
  readonly root: Locator;
  readonly themeToggle: Locator;
  readonly headerSearch: Locator;

  constructor(readonly page: Page) {
    this.root = page.locator("html");
    this.themeToggle = page.getByRole("button", { name: "Dark theme" });
    this.headerSearch = page
      .getByRole("search", { name: "Site" })
      .getByRole("searchbox", { name: "Search the documentation" });
  }

  async open(path = ""): Promise<void> {
    await this.page.goto(path);
    await this.page.evaluate(() => document.fonts.ready);
    await expect(this.page.getByRole("main")).toBeVisible();
  }

  /** Follow the system colour scheme, as a first-time visitor does. */
  async useScheme(scheme: "light" | "dark"): Promise<void> {
    await this.page.emulateMedia({ colorScheme: scheme });
  }

  async assertAccessible(): Promise<void> {
    const result = await new AxeBuilder({ page: this.page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"])
      .analyze();
    expect(result.violations).toEqual([]);
    const overflow = await this.page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    );
    expect(overflow, "page content fits the viewport").toBe(false);
  }
}
