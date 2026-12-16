import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext } from "@playwright/test";

/** Every Markdown-sourced route, from the published catalog and sitemap. */
async function markdownRoutes(request: APIRequestContext): Promise<string[]> {
  const catalog = (await (await request.get("catalog.json")).json()) as {
    skills: { id: string }[];
  };
  const sitemap = await (await request.get("sitemap-0.xml")).text();
  const docs = [...sitemap.matchAll(/<loc>[^<]*?\/(docs\/[^<]*)<\/loc>/g)].map(
    (match) => match[1] ?? "",
  );
  return [...docs, ...catalog.skills.map((skill) => `skills/${skill.id}/`)];
}

test("every Markdown page names its form controls and fits the viewport", async ({
  page,
  request,
}) => {
  test.setTimeout(240_000);
  const routes = await markdownRoutes(request);
  expect(routes.length).toBeGreaterThan(40);
  const failures: string[] = [];
  for (const route of routes) {
    await page.goto(route);
    const result = await new AxeBuilder({ page })
      .withRules(["label", "aria-input-field-name", "scrollable-region-focusable", "region"])
      .analyze();
    for (const violation of result.violations) {
      failures.push(`/${route}: ${violation.id} (${violation.nodes.length})`);
    }
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    );
    if (overflow) failures.push(`/${route}: page wider than the viewport`);
  }
  expect(failures).toEqual([]);
});

test("task-list checkboxes carry their task as the name", async ({ page }) => {
  await page.goto("skills/test-ui/");
  const boxes = page.getByRole("checkbox");
  expect(await boxes.count()).toBeGreaterThan(0);
  for (const box of await boxes.all()) {
    await expect(box).toHaveAccessibleName(/\S/);
  }
});

test("wide tables scroll inside a labelled, focusable region", async ({ page }) => {
  await page.goto("docs/parity/");
  const region = page.getByRole("region", { name: /^Table 1:/ });
  await expect(region).toHaveAttribute("tabindex", "0");
  await region.focus();
  await expect(region).toBeFocused();
  const fits = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  expect(fits).toBe(true);
});

test("links in the Markdown mirrors resolve from the mirror URLs", async ({ request, baseURL }) => {
  const base = new URL(baseURL ?? "").pathname;
  for (const mirror of ["docs.md", "docs/adr.md", "docs/parity.md", "skills/rebase.md"]) {
    const response = await request.get(mirror);
    expect(response.ok(), mirror).toBe(true);
    const text = await response.text();
    const mirrorUrl = new URL(mirror, baseURL);
    const targets = [...text.matchAll(/\]\(\s*<?([^\s)>]+)>?/g)]
      .map((match) => match[1] ?? "")
      .filter((href) => href && !href.startsWith("#") && !/^[a-z][a-z\d+.-]*:/i.test(href));
    for (const href of targets) {
      const target = new URL(href, mirrorUrl);
      expect(target.pathname.startsWith(base), `${mirror} -> ${href}`).toBe(true);
      const followed = await request.get(target.pathname);
      expect(followed.status(), `${mirror} -> ${href}`).toBe(200);
    }
  }
});
