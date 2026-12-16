import { fileURLToPath } from "node:url";
import { unified } from "@astrojs/markdown-remark";
import sitemap from "@astrojs/sitemap";
import { defineConfig } from "astro/config";
import { rehypeAccessibleMarkdown } from "./src/lib/rehype-accessible-markdown";
import { rehypeRepoLinks } from "./src/lib/rehype-repo-links";
import { PRODUCTION_BASE, SITE_ORIGIN } from "./src/lib/routes";

/** Site path prefix: `/ai-skills/` on GitHub Pages, `/` for offline link checks. */
const base = process.env.ASTRO_BASE?.trim() || PRODUCTION_BASE;
const repoRoot = fileURLToPath(new URL("../../", import.meta.url));

export default defineConfig({
  site: SITE_ORIGIN,
  base,
  trailingSlash: "always",
  output: "static",
  integrations: [sitemap()],
  markdown: {
    processor: unified({
      rehypePlugins: [[rehypeRepoLinks, { base, repoRoot }], rehypeAccessibleMarkdown],
    }),
    shikiConfig: { theme: "css-variables", wrap: true },
  },
  build: { format: "directory" },
  vite: {
    build: { assetsInlineLimit: 0 },
  },
});
